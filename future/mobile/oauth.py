"""The end of the app's social sign-in: Frappe's OAuth approve, wrapped for the mobile client.

A provider sign-in (public.social_login_url) is a Frappe web login that ends on
frappe.integrations.oauth2.authorize for the mobile OAuth Client, which (Skip Authorization)
redirects straight to approve. hooks.override_whitelisted_methods points authorize and approve
here. Frappe 16's authorize issues the code itself when it skips the consent page (frappe 15
redirected to approve), so `authorize` below sends the mobile client's request on to approve, as
before. For the mobile client `approve`:

- refuses the sign-in when the site's policies would refuse the app's password sign-in
  (Administrator, expired password, two-factor, IP allowlist, login hours; Frappe's web login
  has already run the on_login hooks), redirecting to the app with error=access_denied;
- otherwise issues the code with Frappe's own approve and writes the "signed in to the mobile
  app" Authentication Log row, as the password sign-in does;
- either way ends the web session the provider login made, so the system browser is not left
  signed in to the site. The redirect to the app is kept.

Any other OAuth client gets Frappe's approve unchanged.
"""

from urllib.parse import parse_qs, urlencode, urlsplit

import frappe
from frappe.auth import clear_cookies
from frappe.integrations import oauth2
from frappe.integrations.oauth2 import encode_params, sanitize_kwargs
from frappe.integrations.utils import get_oauth_settings
from frappe.sessions import delete_session
from oauthlib.oauth2 import FatalClientError, OAuth2Error

from future.mobile.api.v1.auth import SignInRefused, check_sign_in_policies, log_mobile_sign_in
from future.mobile.auth import DEFAULT_REDIRECT_URI, MOBILE_REDIRECT_URIS, get_oauth_client_id

# Activity Log reason of the ended web session.
SESSION_END_REASON = "Signed in to the mobile app"


APPROVE_PATH = "/api/method/frappe.integrations.oauth2.approve"


@frappe.whitelist(allow_guest=True, methods=["GET", "POST"])
def authorize(**kwargs):
	"""frappe.integrations.oauth2.authorize. A signed-in request for the mobile client that skips
	the consent page redirects to approve (the override above) instead of getting its code here,
	so the sign-in policies and the end of the web session always apply. Everything else (Guest,
	another client, an invalid request, the consent page) is Frappe's authorize unchanged."""
	r = frappe.request
	form_post = r.method == "POST" and r.mimetype == "application/x-www-form-urlencoded"
	if frappe.session.user != "Guest" and (r.method == "GET" or form_post):
		credentials = _mobile_request_credentials()
		if credentials is not None and _skips_consent(credentials["client_id"]):
			frappe.local.response["type"] = "redirect"
			frappe.local.response["location"] = f"{APPROVE_PATH}?{encode_params(sanitize_kwargs(kwargs))}"
			return
	return oauth2.authorize(**kwargs)


def _skips_consent(client_id: str) -> bool:
	"""Frappe's authorize condition for skipping the Allow/Deny page."""
	if frappe.db.get_value("OAuth Client", client_id, "skip_authorization"):
		return True
	return get_oauth_settings().skip_authorization == "Auto" and bool(
		frappe.db.exists(
			"OAuth Bearer Token", {"status": "Active", "user": frappe.session.user, "client": client_id}
		)
	)


@frappe.whitelist()
def approve(*args, **kwargs):
	"""frappe.integrations.oauth2.approve, with the mobile client's sign-in policies and the
	web session ended afterwards (see the module docstring)."""
	credentials = _mobile_request_credentials()
	if credentials is None:
		return oauth2.approve(*args, **kwargs)

	user = frappe.session.user
	try:
		check_sign_in_policies(user)
	except SignInRefused:
		frappe.clear_messages()
		_end_web_session(user)
		params = {"error": "access_denied"}
		if credentials.get("state"):
			params["state"] = credentials["state"]
		frappe.local.response["type"] = "redirect"
		# Back to the app that asked; any other redirect (an admin's extra URI) falls back to Connect's.
		redirect_uri = credentials.get("redirect_uri")
		if redirect_uri not in MOBILE_REDIRECT_URIS:
			redirect_uri = DEFAULT_REDIRECT_URI
		frappe.local.response["location"] = f"{redirect_uri}?{urlencode(params)}"
		return

	result = oauth2.approve(*args, **kwargs)
	if _issued_code():
		log_mobile_sign_in(user)
		_end_web_session(user)
	return result


def _mobile_request_credentials() -> dict | None:
	"""The validated authorization request's credentials when it is for the mobile client;
	None for another client or an invalid request (Frappe's approve answers those itself).

	The client is read from what oauthlib validated, not from form_dict, so a client_id in the
	body cannot make another client's request look like ours or the reverse."""
	client_id = get_oauth_client_id()
	if not client_id:
		return None
	r = frappe.request
	try:
		_scopes, credentials = oauth2.get_oauth_server().validate_authorization_request(
			r.url, r.method, r.get_data(), r.headers
		)
	except (FatalClientError, OAuth2Error):
		return None
	if credentials.get("client_id") != client_id:
		return None
	return credentials


def _issued_code() -> bool:
	"""Whether Frappe's approve answered with a redirect carrying a code."""
	response = frappe.local.response
	if response.get("type") != "redirect" or not response.get("location"):
		return False
	return bool(parse_qs(urlsplit(response["location"]).query).get("code"))


def _end_web_session(user: str) -> None:
	"""End the web session of this request without touching the response.

	LoginManager.logout would also sign the request in as Guest, whose post_login rewrites
	frappe.local.response (and so the redirect to the app). Deleting the session (row, cache;
	delete_session commits, which also keeps this request's Activity Log rows on a GET) and
	clearing the cookies is the logout without that. session_obj is dropped so the end-of-request
	session update does not put the deleted session back in the cache."""
	sid = frappe.session.sid
	if not sid or sid == "Guest":
		return
	delete_session(sid, user=user, reason=SESSION_END_REASON)
	cookie_manager = getattr(frappe.local, "cookie_manager", None)
	if cookie_manager is not None:
		cookie_manager.cookies.pop("sid", None)
		clear_cookies()
	else:
		frappe.session.sid = ""
	frappe.local.session_obj = None
