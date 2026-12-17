import re
from functools import wraps
from urllib.parse import parse_qs, urlsplit

import frappe
from frappe import _
from frappe.core.doctype.user.user import User
from frappe.rate_limiter import rate_limit
from frappe.utils import get_url
from frappe.utils.oauth import get_oauth2_authorize_url

import future.mobile
from future.mobile.connect.context import client_app
from future.mobile.auth import MOBILE_REDIRECT_URIS, get_oauth_client_id
from future.mobile.exceptions import MobileSignInNotConfigured, SocialLoginNotAllowed

# Longest login identifier accepted (User.name, email, username and mobile_no are all shorter).
MAX_LOGIN_LENGTH = 140

# Declared default of HR App Settings.min_app_version; Single values are not stored until saved.
DEFAULT_MIN_APP_VERSION = "1.0.0"


# Guest by design: the app reads branding and the OAuth client before sign-in; no personal data.
@frappe.whitelist(allow_guest=True, methods=["GET"])  # nosemgrep
def site_info() -> dict:
	"""Guest-visible branding and sign-in info the app fetches from the server account_exists found."""
	oauth_client_id = get_oauth_client_id()
	if not oauth_client_id:
		frappe.throw(_("Mobile sign-in is not configured on this site."), exc=MobileSignInNotConfigured)

	company = frappe.db.get_default("company")
	if not company:
		frappe.throw(
			_("This company hasn't finished setting up Future Connect."), exc=MobileSignInNotConfigured
		)
	logo = frappe.db.get_value("Company", company, "company_logo")
	settings = "HR App Settings"
	return {
		"company": company,
		"logo_url": get_url(logo) if logo else None,
		"accent_light": frappe.db.get_single_value(settings, "accent_light") or None,
		"accent_dark": frappe.db.get_single_value(settings, "accent_dark") or None,
		"hr_api_version": future.mobile.__version__,
		"min_app_version": _min_app_version(),
		"oauth_client_id": oauth_client_id,
		"social_logins": _enabled_social_logins(),
		"time_zone": frappe.db.get_single_value("System Settings", "time_zone") or None,
	}


def _min_app_version() -> str:
	"""The oldest app version allowed to sign in: Future ESS's own setting for ESS (blank means no
	check), else the shared one Future Connect (and its 1.0.3 and older builds) reads."""
	if client_app() == "ess":
		return (frappe.db.get_single_value("Future Connect Settings", "ess_min_app_version") or "").strip()
	return frappe.db.get_single_value("HR App Settings", "min_app_version") or DEFAULT_MIN_APP_VERSION


def _enabled_social_logins() -> list[dict]:
	"""The enabled Social Login Keys as {provider (key name), label, icon_url}, by label.

	Only those three fields are read: client_id and client_secret never leave the server."""
	keys = frappe.get_all(
		"Social Login Key",
		filters={"enable_social_login": 1},
		fields=["name", "provider_name", "icon"],
	)
	keys.sort(key=lambda key: key.provider_name.lower())
	return [
		{
			"provider": key.name,
			"label": key.provider_name,
			"icon_url": get_url(key.icon) if key.icon else None,
		}
		for key in keys
	]


# account_exists budgets: per (IP, login) against guessing one account, and a coarser per-IP cap
# against sweeping many logins. Shared office NATs count as one IP, hence the generous cap.
ACCOUNT_PROBE_LOGIN_LIMIT = 10
ACCOUNT_PROBE_IP_LIMIT = 300
ACCOUNT_PROBE_WINDOW = 60
# form_dict field the per-login limit keys on: the login stripped and lower-cased, so case and
# whitespace variants of one login share one budget.
ACCOUNT_PROBE_KEY_FIELD = "_hr_api_login_key"


def normalised_login_key(field: str):
	"""Decorator: puts form_dict[field] normalised in form_dict[ACCOUNT_PROBE_KEY_FIELD], for a
	per-login rate limit keyed on that field. Also used by v1.auth.login (field "usr")."""

	def decorator(fn):
		@wraps(fn)
		def wrapper(*args, **kwargs):
			login = frappe.form_dict.get(field)
			frappe.form_dict[ACCOUNT_PROBE_KEY_FIELD] = (
				login.strip().lower() if isinstance(login, str) else ""
			)
			return fn(*args, **kwargs)

		return wrapper

	return decorator


_normalised_login_key = normalised_login_key("login")


# Guest by design: server discovery before sign-in; rate-limited per IP and per login.
@frappe.whitelist(allow_guest=True, methods=["POST"])  # nosemgrep
@_normalised_login_key
@rate_limit(limit=ACCOUNT_PROBE_IP_LIMIT, seconds=ACCOUNT_PROBE_WINDOW)
@rate_limit(key=ACCOUNT_PROBE_KEY_FIELD, limit=ACCOUNT_PROBE_LOGIN_LIMIT, seconds=ACCOUNT_PROBE_WINDOW)
def account_exists(login: str | None = None) -> dict:
	"""Whether [login] can sign in here: the app asks every Future Connect server this before it
	sends the password to the one that answers yes.

	True for an enabled User found the way Frappe's password login finds one (name/email,
	plus mobile number or username when System Settings allow those). An Employee link is not
	required: a user without one signs in and is told to ask HR to link the account. Anything
	else, malformed input included, is a plain False: the answer never says why. Rate limited
	per (IP, login) and per IP (HTTP 429 beyond either).
	"""
	return {"exists": _account_exists(login)}


def _account_exists(login) -> bool:
	if not isinstance(login, str):
		return False
	login = login.strip()
	if not login or len(login) > MAX_LOGIN_LENGTH:
		return False
	user = User.find_by_credentials(login, "", validate_password=False)
	if not user or user["name"] == "Guest":
		return False
	return bool(user.get("enabled"))


# social_login_url accepts only this site's OAuth authorize URL for the mobile client.
AUTHORIZE_PATH = "/api/method/frappe.integrations.oauth2.authorize"
# The query parameters the app sends; any other one, or any of these twice, is refused.
AUTHORIZE_PARAMS = frozenset(
	{
		"client_id",
		"response_type",
		"scope",
		"redirect_uri",
		"state",
		"code_challenge",
		"code_challenge_method",
	}
)
MAX_REDIRECT_TO_LENGTH = 2048
DEFAULT_PORTS = {"http": 80, "https": 443}


# Guest by design: the app asks for the provider's sign-in before anyone is signed in. Hands out
# only a provider URL whose state returns to the mobile client's authorize URL; rate-limited per IP.
@frappe.whitelist(allow_guest=True, methods=["POST"])  # nosemgrep
@rate_limit(limit=ACCOUNT_PROBE_IP_LIMIT, seconds=ACCOUNT_PROBE_WINDOW)
def social_login_url(provider: str | None = None, redirect_to: str | None = None) -> dict:
	"""The sign-in URL of Social Login Key [provider] (a key name, as site_info lists it), whose
	state carries [redirect_to]: after the provider, Frappe's login_via_* signs the user in on the
	web and redirects there.

	[redirect_to] must be this site's Frappe OAuth authorize URL for the mobile client: same scheme,
	host and port as get_url(), path exactly AUTHORIZE_PATH, no userinfo or fragment, and a query of
	only AUTHORIZE_PARAMS, each at most once, with client_id the mobile OAuth Client,
	redirect_uri one of MOBILE_REDIRECT_URIS (Connect's or ESS's), response_type "code", code_challenge_method "S256" and a
	non-empty code_challenge and state. Authorize then returns the code to the app, never elsewhere
	(no open redirect). Anything else raises SocialLoginNotAllowed (417), without saying why.
	Rate limited per IP like account_exists (HTTP 429 beyond it)."""
	if not _is_enabled_social_login(provider) or not _is_mobile_authorize_url(redirect_to):
		frappe.throw(_("This sign-in option isn't available."), exc=SocialLoginNotAllowed)
	return {"url": get_oauth2_authorize_url(provider, redirect_to)}


def _is_enabled_social_login(provider) -> bool:
	# Exact match in Python: the database compares names case-insensitively, and Frappe's
	# provider lookups (get_oauth2_providers) are keyed by the exact name.
	if not isinstance(provider, str) or not provider:
		return False
	return provider in {row["provider"] for row in _enabled_social_logins()}


def _origin(url) -> tuple[str, str | None, int | None]:
	"""(scheme, host, port) with the scheme's default port filled in. Raises ValueError on a bad port."""
	scheme = url.scheme.lower()
	port = url.port
	return scheme, url.hostname, DEFAULT_PORTS.get(scheme) if port is None else port


def _is_mobile_authorize_url(redirect_to) -> bool:
	if not isinstance(redirect_to, str) or not 0 < len(redirect_to) <= MAX_REDIRECT_TO_LENGTH:
		return False
	# Printable ASCII only, no backslash: browsers and Python must not read the URL differently.
	if not re.fullmatch(r"[!-~]+", redirect_to) or "\\" in redirect_to:
		return False
	try:
		url = urlsplit(redirect_to)
		if _origin(url) != _origin(urlsplit(get_url())):
			return False
	except ValueError:
		return False
	# No userinfo, no fragment (an empty one included), and exactly the authorize path.
	if "@" in url.netloc or "#" in redirect_to or url.path != AUTHORIZE_PATH:
		return False

	query = parse_qs(url.query, keep_blank_values=True)
	if not set(query) <= AUTHORIZE_PARAMS or any(len(values) != 1 for values in query.values()):
		return False
	params = {name: values[0] for name, values in query.items()}
	client_id = get_oauth_client_id()
	return bool(
		client_id
		and params.get("client_id") == client_id
		and params.get("redirect_uri") in MOBILE_REDIRECT_URIS
		and params.get("response_type") == "code"
		and params.get("code_challenge_method") == "S256"
		and params.get("code_challenge")
		and params.get("state")
	)
