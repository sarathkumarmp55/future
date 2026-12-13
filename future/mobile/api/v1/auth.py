"""Mobile sign-in: username and password in, an OAuth Bearer Token out.

Frappe 15.125 removed the OAuth2 password grant (`validate_user` always refuses), so the app can
no longer get a token from `frappe.integrations.oauth2.get_token` with grant_type=password. This
endpoint checks the password the way Frappe's website login does (frappe.auth.LoginManager:
login identifiers, enabled flag, failed-attempt lockout, password expiry, two-factor, IP and hour
restrictions), without creating a web session, and issues the same kind of OAuth Bearer Token the
password grant did, for the mobile OAuth Client. The token is refreshed and revoked with Frappe's
standard endpoints, and every hr_api hook on OAuth Bearer Token (refresh rotation, push device
binding, idle expiry, purge) applies to it unchanged.
"""

from types import SimpleNamespace

import frappe
from frappe import _
from frappe.auth import MAX_PASSWORD_SIZE, get_login_attempt_tracker, validate_ip_address
from frappe.core.doctype.activity_log.activity_log import add_authentication_log
from frappe.core.doctype.user.user import User
from frappe.rate_limiter import rate_limit
from frappe.twofactor import should_run_2fa
from frappe.utils import add_to_date, cint, date_diff, get_fullname, now_datetime, today

from future.mobile.api.v1.public import ACCOUNT_PROBE_KEY_FIELD, MAX_LOGIN_LENGTH, normalised_login_key
from future.mobile.auth import get_oauth_client_id
from future.mobile.exceptions import MobileSignInNotConfigured

# Lifetime of an access token, as Frappe's OAuth server issues them (oauthlib's BearerToken
# default; frappe.integrations.oauth2 does not change it).
ACCESS_TOKEN_EXPIRES_IN = 3600
TOKEN_SCOPES = "all"

# Sign-in budgets, like account_exists: per (IP, login) against guessing one password, and a
# coarser per-IP cap against spraying many logins. Frappe's own lockout (System Settings, "Allow
# Consecutive Login Attempts") still applies within them.
LOGIN_ATTEMPT_LOGIN_LIMIT = 10
LOGIN_ATTEMPT_IP_LIMIT = 300
LOGIN_ATTEMPT_WINDOW = 60

# Message for every credential failure, so the answer never says whether the account exists.
INVALID_CREDENTIALS = "Invalid login credentials"


class SignInRefused(Exception):
	"""Ends a sign-in with an OAuth-style error body (see `_respond_error`)."""

	def __init__(self, status: int, error: str, description: str):
		super().__init__(description)
		self.status = status
		self.error = error
		self.description = description


# Guest by design: this is the sign-in itself; rate-limited per IP and per login.
@frappe.whitelist(allow_guest=True, methods=["POST"])  # nosemgrep
@normalised_login_key("usr")
@rate_limit(limit=LOGIN_ATTEMPT_IP_LIMIT, seconds=LOGIN_ATTEMPT_WINDOW)
@rate_limit(key=ACCOUNT_PROBE_KEY_FIELD, limit=LOGIN_ATTEMPT_LOGIN_LIMIT, seconds=LOGIN_ATTEMPT_WINDOW)
def login(usr: str | None = None, pwd: str | None = None) -> None:
	"""Signs [usr] in with [pwd] and answers like Frappe's OAuth token endpoint.

	200: `{access_token, refresh_token, expires_in, token_type: "Bearer", scope}`, a new Active
	OAuth Bearer Token of the mobile OAuth Client (refresh it with get_token
	grant_type=refresh_token, revoke it with revoke_token). No web session or cookie is made.

	Refusals have the body `{error, error_description}`:
	- 401 invalid_grant: wrong or incomplete credentials, unknown or disabled user (one generic
	  message), or an account or address locked after too many failures (Frappe's lockout
	  message, as its website login shows). Each counts as a failed attempt as on the website.
	- 403 access_denied: the password is right but the site's policy refuses this sign-in
	  (password login disabled, two-factor authentication required, password expired, IP or
	  hour restrictions); the description says why.
	- 417 MobileSignInNotConfigured: no mobile OAuth Client (as site_info).
	- 429: over a rate limit.
	"""
	client_id = get_oauth_client_id()
	if not client_id:
		frappe.throw(_("Mobile sign-in is not configured on this site."), exc=MobileSignInNotConfigured)

	# Never echo or keep the password; never let a POSTed grant_type/refresh_token reach the
	# token's after_insert hooks (revoke_superseded_token reads them from form_dict).
	for field in ("pwd", "grant_type", "refresh_token"):
		frappe.form_dict.pop(field, None)

	try:
		user = _authenticate(usr, pwd)
		_check_policies(user)
	except SignInRefused as refusal:
		_respond_error(refusal)
		return

	_respond_token(_issue_token(user, client_id))


def _authenticate(usr, pwd) -> str:
	"""frappe.auth.LoginManager.authenticate without its exceptions: returns the user's name or
	raises SignInRefused (after logging and counting the failure as LoginManager.fail does)."""
	if frappe.get_system_settings("disable_user_pass_login"):
		raise SignInRefused(403, "access_denied", _("Login with username and password is not allowed."))

	usr = usr.strip() if isinstance(usr, str) else None
	pwd = pwd if isinstance(pwd, str) else None
	if not (usr and pwd):
		_fail("Incomplete login details", usr)
	if len(pwd) > MAX_PASSWORD_SIZE:
		_fail("Password size exceeded the maximum allowed size", usr)
	if len(usr) > MAX_LOGIN_LENGTH:
		_fail(INVALID_CREDENTIALS, usr[:MAX_LOGIN_LENGTH])

	found = User.find_by_credentials(usr, pwd)
	if found and found["name"] == "Guest":
		found = None

	ip_tracker = _tracker(frappe.local.request_ip)
	if not found:
		ip_tracker.add_failure_attempt()
		_fail(INVALID_CREDENTIALS, usr)

	user = found["name"]
	user_tracker = _tracker(user)
	if not found["is_authenticated"]:
		user_tracker.add_failure_attempt()
		ip_tracker.add_failure_attempt()
		_fail(INVALID_CREDENTIALS, user)
	if not (user == "Administrator" or found["enabled"]):
		user_tracker.add_failure_attempt()
		ip_tracker.add_failure_attempt()
		_fail("User disabled or missing", user)

	# As Frappe 15.125: a password check that still needs a second factor is not a success.
	if not should_run_2fa(user):
		user_tracker.add_success_attempt()
	ip_tracker.add_success_attempt()
	return user


def _tracker(key: str):
	"""Frappe's LoginAttemptTracker for [key]; a locked account or address is refused."""
	try:
		return get_login_attempt_tracker(key)
	except frappe.SecurityException as e:
		frappe.clear_messages()
		raise SignInRefused(401, "invalid_grant", str(e)) from None


def _fail(log_message: str, user: str | None):
	"""As LoginManager.fail: an Activity Log entry, then a generic refusal (the log keeps the
	reason; the response never says it). The request is answered, not raised, so it commits."""
	add_authentication_log(log_message, user or _("Unknown User"), status="Failed")
	raise SignInRefused(401, "invalid_grant", _("Invalid login credentials"))


def _check_policies(user: str) -> None:
	"""What LoginManager.login and post_login check after the password, in their order:
	password expiry, two-factor, IP allowlist, login hours, then other apps' on_login hooks.
	Administrator never signs in to the employee app. Raises SignInRefused (403)."""
	check_sign_in_policies(user)
	_run_on_login_hooks(user)


def check_sign_in_policies(user: str) -> None:
	"""The site's sign-in policies for the mobile app, without the on_login hooks: Administrator
	refused, password expiry, two-factor, IP allowlist, login hours. Raises SignInRefused (403) after
	a Failed Authentication Log row.

	The password sign-in runs it from _check_policies; the social sign-in (future.mobile.oauth.approve)
	runs it alone, since Frappe's web login there has already run the on_login hooks."""
	if user == "Administrator":
		_deny(user, _("Administrator cannot sign in to the mobile app."))
	if _password_expired(user):
		_deny(user, _("Your password has expired. Reset it on the website, then sign in again."))
	if should_run_2fa(user):
		_deny(
			user,
			_(
				"Your account uses two-factor authentication, which the mobile app does not support."
				" Please ask HR for help."
			),
		)
	try:
		validate_ip_address(user)
	except frappe.AuthenticationError:
		frappe.clear_messages()
		_deny(user, _("Access not allowed from this IP Address"))
	if _outside_login_hours(user):
		_deny(user, _("Login not allowed at this time"))


def _run_on_login_hooks(user: str) -> None:
	"""Other apps' on_login hooks, as post_login runs them, so an app that refuses a user on the
	website (e.g. a device user) refuses them here too. They get a stand-in login manager with
	`user`; a refusal they raise becomes a 403 with its message."""
	login_manager = SimpleNamespace(user=user)
	for method in frappe.get_hooks("on_login"):
		try:
			# Paths from installed apps' hooks.py, as frappe's run_trigger resolves them; no user input.
			frappe.call(frappe.get_attr(method), login_manager=login_manager)  # nosemgrep
		except (frappe.AuthenticationError, frappe.PermissionError, frappe.ValidationError) as e:
			frappe.clear_messages()
			_deny(user, str(e) or _("Sign-in refused"))


def _deny(user: str, message: str):
	add_authentication_log(message, user, status="Failed")
	raise SignInRefused(403, "access_denied", message)


def _password_expired(user: str) -> bool:
	"""LoginManager.force_user_to_reset_password."""
	if user in frappe.STANDARD_USERS:
		return False
	days = cint(frappe.db.get_single_value("System Settings", "force_user_to_reset_password"))
	if not days:
		return False
	last_reset = frappe.db.get_value("User", user, "last_password_reset_date") or today()
	return date_diff(today(), last_reset) > days


def _outside_login_hours(user: str) -> bool:
	"""LoginManager.validate_hour."""
	login_before = cint(frappe.db.get_value("User", user, "login_before", ignore=True))
	login_after = cint(frappe.db.get_value("User", user, "login_after", ignore=True))
	if not (login_before or login_after):
		return False
	hour = int(now_datetime().strftime("%H"))
	return bool((login_before and hour >= login_before) or (login_after and hour < login_after))


def _issue_token(user: str, client_id: str):
	"""An OAuth Bearer Token as frappe.oauth.OAuthWebRequestValidator.save_bearer_token saves one."""
	token = frappe.new_doc("OAuth Bearer Token")
	token.client = client_id
	token.user = user
	token.scopes = TOKEN_SCOPES
	token.access_token = frappe.generate_hash(length=30)
	token.refresh_token = frappe.generate_hash(length=30)
	token.expires_in = ACCESS_TOKEN_EXPIRES_IN
	token.expiration_time = add_to_date(now_datetime(), seconds=ACCESS_TOKEN_EXPIRES_IN)
	token.status = "Active"
	token.insert(ignore_permissions=True)
	log_mobile_sign_in(user)
	return token


def log_mobile_sign_in(user: str) -> None:
	"""The Authentication Log row of a successful mobile sign-in (password or social)."""
	add_authentication_log(_("{0} signed in to the mobile app").format(get_fullname(user)), user)


def _respond_token(token) -> None:
	# The body is the token itself, as get_token answers (no "message" wrapper).
	frappe.local.response = frappe._dict(
		{
			"access_token": token.access_token,
			"expires_in": token.expires_in,
			"token_type": "Bearer",
			"scope": token.scopes,
			"refresh_token": token.refresh_token,
		}
	)


def _respond_error(refusal: SignInRefused) -> None:
	frappe.local.response = frappe._dict(
		{
			"error": refusal.error,
			"error_description": refusal.description,
			"http_status_code": refusal.status,
		}
	)
