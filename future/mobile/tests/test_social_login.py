"""public.social_login_url: a provider sign-in that ends on Frappe's OAuth authorize for the
mobile client, and only that (no open redirect); plus the authorization-code flow it ends in."""

import base64
import hashlib
import secrets
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

import frappe
from frappe.auth import CookieManager
from frappe.integrations import oauth2
from frappe.sessions import Session
from frappe.tests import IntegrationTestCase
from frappe.utils import get_fullname, get_url, now_datetime
from frappe.utils.oauth import OAUTH_LOGIN_FLOW_CACHE_PREFIX

from future.mobile.api.v1 import auth as v1_auth
from future.mobile.api.v1 import public
from future.mobile.auth import DEFAULT_REDIRECT_URI, ESS_REDIRECT_URI, ensure_oauth_client
from future.mobile.exceptions import SocialLoginNotAllowed
from future.mobile.tests import seed
from future.mobile.tests.test_mobile_login import _werkzeug_request

AUTHORIZE_PATH = "/api/method/frappe.integrations.oauth2.authorize"
APPROVE_PATH = "/api/method/frappe.integrations.oauth2.approve"
APPROVE_METHOD = "frappe.integrations.oauth2.approve"
AUTHORIZE_METHOD = "frappe.integrations.oauth2.authorize"
TOKEN_PATH = "/api/method/frappe.integrations.oauth2.get_token"
IDP_AUTHORIZE = "https://idp.example/authorize"
TOKEN = "OAuth Bearer Token"
CODE = "OAuth Authorization Code"
SOCIAL_KEY = "Social Login Key"
OAUTH_CLIENT = "OAuth Client"
PARTNER_APP_NAME = "hr_api test: partner web app"
PARTNER_REDIRECT_URI = "https://partner.example/cb"


def _has_session_row(sid) -> bool:
	"""Sessions is a table, not a DocType, so frappe.db.exists cannot read it."""
	sessions = frappe.qb.Table("tabSessions")
	return bool(frappe.qb.from_(sessions).select(sessions.sid).where(sessions.sid == sid).run())


def _pkce() -> tuple[str, str]:
	"""(code_verifier, S256 code_challenge), as the app makes them."""
	verifier = secrets.token_urlsafe(48)
	digest = hashlib.sha256(verifier.encode()).digest()
	return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


class TestSocialLoginUrl(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		seed.run()
		cls.client_id = ensure_oauth_client()
		frappe.db.commit()  # nosemgrep

	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.savepoint("social_login")
		self.addCleanup(frappe.db.rollback, save_point="social_login")
		self.provider = self._social_key("Test IdP Test", 1).name
		frappe.set_user("Guest")

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.local.response = frappe._dict()

	def _social_key(self, provider_name: str, enabled: int):
		return frappe.get_doc(
			{
				"doctype": "Social Login Key",
				"provider_name": provider_name,
				"social_login_provider": "Custom",
				"enable_social_login": enabled,
				"client_id": "test-client-id",
				"client_secret": "test-client-secret",
				"authorize_url": IDP_AUTHORIZE,
				"access_token_url": "https://idp.example/token",
				"redirect_url": "/api/method/frappe.integrations.oauth2_logins.custom/" + provider_name,
			}
		).insert(ignore_permissions=True)

	def _query(self, **overrides) -> dict:
		_verifier, challenge = _pkce()
		query = {
			"client_id": self.client_id,
			"response_type": "code",
			"scope": "all",
			"redirect_uri": DEFAULT_REDIRECT_URI,
			"state": secrets.token_urlsafe(16),
			"code_challenge": challenge,
			"code_challenge_method": "S256",
		}
		query.update(overrides)
		return {k: v for k, v in query.items() if v is not None}

	def _authorize_url(self, base=None, path=AUTHORIZE_PATH, **overrides) -> str:
		return (base or get_url()) + path + "?" + urlencode(self._query(**overrides))

	def assertRefused(self, provider, redirect_to):
		with self.assertRaises(SocialLoginNotAllowed):
			public.social_login_url(provider=provider, redirect_to=redirect_to)

	# --- shape

	def test_guest_whitelisted_post_only(self):
		fn = public.social_login_url
		self.assertIn(fn, frappe.guest_methods)
		self.assertEqual(frappe.allowed_http_methods_for_whitelisted_func[fn], ["POST"])

	def test_refusal_is_417(self):
		self.assertEqual(SocialLoginNotAllowed.http_status_code, 417)

	# --- accepted

	def test_valid_returns_provider_url_whose_state_carries_redirect_to(self):
		redirect_to = self._authorize_url()
		result = public.social_login_url(provider=self.provider, redirect_to=redirect_to)
		self.assertEqual(set(result), {"url"})
		url = result["url"]
		self.assertTrue(url.startswith(IDP_AUTHORIZE + "?"), url)
		query = parse_qs(urlsplit(url).query)
		self.assertEqual(query["client_id"], ["test-client-id"])
		# frappe 16: state is a single-use token; the redirect_to it carries is kept in the cache.
		state = query["state"][0]
		self.assertTrue(state)
		self.assertEqual(frappe.cache.get_value(f"{OAUTH_LOGIN_FLOW_CACHE_PREFIX}:{state}"), redirect_to)

	def test_param_order_and_explicit_default_port_do_not_matter(self):
		site = urlsplit(get_url())
		query = self._query()
		reordered = urlencode(dict(reversed(list(query.items()))))
		self.assertIn(
			"url", public.social_login_url(self.provider, get_url() + AUTHORIZE_PATH + "?" + reordered)
		)
		if site.port is None:
			default = 443 if site.scheme == "https" else 80
			base = f"{site.scheme}://{site.hostname}:{default}"
			self.assertIn("url", public.social_login_url(self.provider, self._authorize_url(base=base)))

	# --- refused: redirect_to

	def test_refuses_other_host(self):
		self.assertRefused(self.provider, self._authorize_url(base="https://evil.example"))
		site = urlsplit(get_url())
		self.assertRefused(
			self.provider, self._authorize_url(base=f"{site.scheme}://{site.hostname}.evil.example")
		)

	def test_refuses_other_scheme_or_port(self):
		site = urlsplit(get_url())
		other_scheme = "https" if site.scheme == "http" else "http"
		self.assertRefused(self.provider, self._authorize_url(base=f"{other_scheme}://{site.netloc}"))
		self.assertRefused(self.provider, self._authorize_url(base=f"{site.scheme}://{site.hostname}:1"))

	def test_refuses_userinfo(self):
		site = urlsplit(get_url())
		self.assertRefused(self.provider, self._authorize_url(base=f"{site.scheme}://user@{site.netloc}"))
		self.assertRefused(
			self.provider, self._authorize_url(base=f"{site.scheme}://{site.netloc}@evil.example")
		)

	def test_refuses_other_path(self):
		self.assertRefused(
			self.provider, self._authorize_url(path="/api/method/frappe.integrations.oauth2.approve")
		)
		self.assertRefused(self.provider, self._authorize_url(path="/login"))
		self.assertRefused(self.provider, self._authorize_url(path=AUTHORIZE_PATH + "/"))
		self.assertRefused(
			self.provider,
			self._authorize_url(path="/api/method/../method/frappe.integrations.oauth2.authorize"),
		)

	def test_refuses_other_client_id(self):
		self.assertRefused(self.provider, self._authorize_url(client_id="someone-else"))
		self.assertRefused(self.provider, self._authorize_url(client_id=None))

	def test_ess_redirect_accepted(self):
		redirect_to = self._authorize_url(redirect_uri=ESS_REDIRECT_URI)
		result = public.social_login_url(provider=self.provider, redirect_to=redirect_to)
		self.assertEqual(set(result), {"url"})

	def test_unknown_scheme_refused(self):
		for uri in (
			"in.edfuture.evil://oauth",
			"in.edfuture.ess://oauth/x",
			"in.edfuture.ess://other",
			"IN.EDFUTURE.ESS://oauth ",
			"in.edfuture.ess://oauth in.edfuture.hr://oauth",
			"com.crenya.hr://oauth",
		):
			self.assertRefused(self.provider, self._authorize_url(redirect_uri=uri))

	def test_refuses_other_redirect_uri(self):
		self.assertRefused(self.provider, self._authorize_url(redirect_uri="https://evil.example/cb"))
		self.assertRefused(self.provider, self._authorize_url(redirect_uri="in.edfuture.hr://oauth/x"))
		self.assertRefused(self.provider, self._authorize_url(redirect_uri=None))

	def test_refuses_other_response_type(self):
		self.assertRefused(self.provider, self._authorize_url(response_type="token"))
		self.assertRefused(self.provider, self._authorize_url(response_type=None))

	def test_refuses_missing_code_challenge(self):
		self.assertRefused(self.provider, self._authorize_url(code_challenge=None))
		self.assertRefused(self.provider, self._authorize_url(code_challenge=""))

	def test_refuses_plain_method(self):
		self.assertRefused(self.provider, self._authorize_url(code_challenge_method="plain"))
		self.assertRefused(self.provider, self._authorize_url(code_challenge_method=None))

	def test_refuses_missing_state(self):
		self.assertRefused(self.provider, self._authorize_url(state=None))
		self.assertRefused(self.provider, self._authorize_url(state=""))

	def test_refuses_duplicated_params(self):
		good = self._authorize_url()
		self.assertRefused(self.provider, good + "&client_id=someone-else")
		self.assertRefused(self.provider, good + "&" + urlencode({"redirect_uri": "https://evil.example/cb"}))
		self.assertRefused(self.provider, good + "&" + urlencode({"client_id": self.client_id}))

	def test_refuses_unknown_params_fragment_and_odd_characters(self):
		self.assertRefused(self.provider, self._authorize_url() + "&response_mode=form_post")
		self.assertRefused(self.provider, self._authorize_url() + "#frag")
		self.assertRefused(
			self.provider, self._authorize_url().replace(AUTHORIZE_PATH, "\\" + AUTHORIZE_PATH[1:])
		)
		self.assertRefused(self.provider, " " + self._authorize_url())
		self.assertRefused(self.provider, self._authorize_url().replace("://", ":/\t/"))

	def test_refuses_malformed_redirect_to(self):
		for value in (None, "", "not a url", AUTHORIZE_PATH, "http://[::1", "x" * 5000):
			self.assertRefused(self.provider, value)
		# Non-strings stop at Frappe's type check of the signature (also a 417).
		for value in (42, ["x"]):
			with self.assertRaises(frappe.FrappeTypeError):
				public.social_login_url(provider=self.provider, redirect_to=value)

	# --- refused: provider

	def test_refuses_disabled_provider(self):
		frappe.set_user("Administrator")
		disabled = self._social_key("Test IdP Off", 0).name
		frappe.set_user("Guest")
		self.assertRefused(disabled, self._authorize_url())

	def test_refuses_unknown_provider(self):
		for provider in ("no_such_provider", self.provider.upper(), None, ""):
			self.assertRefused(provider, self._authorize_url())
		with self.assertRaises(frappe.FrappeTypeError):
			public.social_login_url(provider=["x"], redirect_to=self._authorize_url())

	# --- rate limit

	def test_rate_limited_per_ip(self):
		frappe.cache.delete_keys("rl:")
		self.addCleanup(frappe.cache.delete_keys, "rl:")
		redirect_to = self._authorize_url()

		def call(ip):
			with (
				patch.object(
					frappe.local,
					"request",
					SimpleNamespace(method="POST", host=None, headers={}),
					create=True,
				),
				patch.object(frappe.local, "request_ip", ip, create=True),
				patch.dict(frappe.local.form_dict, {"cmd": "future.mobile.api.v1.public.social_login_url"}),
			):
				return public.social_login_url(provider=self.provider, redirect_to=redirect_to)

		for _ in range(public.ACCOUNT_PROBE_IP_LIMIT):
			call("203.0.113.70")
		with self.assertRaises(frappe.RateLimitExceededError):
			call("203.0.113.70")
		self.assertIn("url", call("203.0.113.71"))


class TestAuthorizationCodeFlow(IntegrationTestCase):
	"""What happens after the provider: Frappe's web session for the employee meets the authorize
	URL social_login_url accepted, approve (future.mobile.oauth.approve, through the hooks' override)
	applies the sign-in policies, issues the code and ends the web session, and the app redeems
	the code. Frappe's OAuth endpoints commit, so the rows a test creates (Social Login Key,
	sessions and Activity Log rows included) are deleted afterwards."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		seed.run()
		cls.client_id = ensure_oauth_client()
		frappe.db.commit()  # nosemgrep

	def setUp(self):
		frappe.set_user("Administrator")
		self._before = {
			doctype: set(frappe.get_all(doctype, pluck="name"))
			for doctype in (TOKEN, CODE, SOCIAL_KEY, OAUTH_CLIENT)
		}
		self._started = now_datetime()
		self._sids = []
		self.addCleanup(self._delete_new_rows)
		ip = patch.object(frappe.local, "request_ip", "203.0.113.90", create=True)
		ip.start()
		self.addCleanup(ip.stop)
		cookies = patch.object(frappe.local, "cookie_manager", CookieManager(), create=True)
		cookies.start()
		self.addCleanup(cookies.stop)
		self.addCleanup(setattr, frappe.local, "session_obj", None)
		self.provider = (
			frappe.get_doc(
				{
					"doctype": SOCIAL_KEY,
					"provider_name": "Test IdP Flow",
					"social_login_provider": "Custom",
					"enable_social_login": 1,
					"client_id": "test-client-id",
					"client_secret": "test-client-secret",
					"authorize_url": IDP_AUTHORIZE,
					"access_token_url": "https://idp.example/token",
					"redirect_url": "/api/method/frappe.integrations.oauth2_logins.custom/test_idp_flow",
				}
			)
			.insert(ignore_permissions=True)
			.name
		)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.local.response = frappe._dict()
		frappe.form_dict.clear()
		frappe.flags.oauth_credentials = None

	def _delete_new_rows(self):
		frappe.set_user("Administrator")
		for doctype, before in self._before.items():
			for name in set(frappe.get_all(doctype, pluck="name")) - before:
				frappe.delete_doc(doctype, name, force=True, ignore_permissions=True)
		for sid in self._sids:
			frappe.db.delete("Sessions", {"sid": sid})
			frappe.cache.hdel("session", sid)
		frappe.db.delete(
			"Activity Log",
			{
				"creation": (">=", self._started),
				"user": ("in", [seed.EMPLOYEE_USER, "Administrator"]),
				"operation": ("in", ["Login", "Logout"]),
			},
		)
		frappe.db.commit()  # nosemgrep

	def _start_web_session(self, user) -> str:
		"""[user] signed in on the web, as the provider login leaves the browser: a Sessions row,
		the request's session, and its sid cookie."""
		frappe.set_user(user)
		with _werkzeug_request(path="/login", method="GET"):
			frappe.local.session_obj = Session(
				user=user, resume=False, full_name=get_fullname(user), user_type="System User"
			)
		frappe.local.cookie_manager.init_cookies()
		sid = frappe.session.sid
		self.assertTrue(sid and sid != user)
		self.assertTrue(_has_session_row(sid))
		self._sids.append(sid)
		return sid

	def _session_ended(self, sid) -> bool:
		cookies = frappe.local.cookie_manager
		return (
			not _has_session_row(sid)
			and not frappe.cache.hget("session", sid)
			and "sid" in cookies.to_delete
			and "sid" not in cookies.cookies
			and getattr(frappe.local, "session_obj", None) is None
		)

	def _call(self, fn, path, method, query=None, form=None) -> dict:
		"""Run a whitelisted Frappe OAuth endpoint the way a request to [path] would."""
		frappe.local.response = frappe._dict()
		frappe.flags.oauth_credentials = None
		frappe.form_dict.clear()
		frappe.form_dict.update(query or form or {})
		full_path = path + ("?" + urlencode(query) if query else "")
		with _werkzeug_request(path=full_path, method=method, form=form):
			fn(**(query or {}))
		response = dict(frappe.local.response)
		frappe.local.response = frappe._dict()
		return response

	def _approve_as(self, user, challenge, client_id=None, redirect_uri=DEFAULT_REDIRECT_URI):
		"""As [user] signed in on the web: authorize, then approve (the hooks' override of it);
		returns (approve's response, state, the web session's sid)."""
		state = secrets.token_urlsafe(16)
		query = {
			"client_id": client_id or self.client_id,
			"response_type": "code",
			"scope": "all",
			"redirect_uri": redirect_uri,
			"state": state,
			"code_challenge": challenge,
			"code_challenge_method": "S256",
		}
		if client_id is None:
			# The URL the app builds is the one social_login_url accepts.
			redirect_to = get_url(AUTHORIZE_PATH) + "?" + urlencode(query)
			frappe.set_user("Guest")
			public.social_login_url(provider=self.provider, redirect_to=redirect_to)

		sid = self._start_web_session(user)
		authorize = frappe.get_attr(frappe.override_whitelisted_method(AUTHORIZE_METHOD))
		response = self._call(authorize, AUTHORIZE_PATH, "GET", query=query)
		# No consent page: straight on to approve.
		self.assertEqual(response.get("type"), "redirect", response)
		location = urlsplit(response["location"])
		if client_id is not None and location.path != APPROVE_PATH:
			# Another client: frappe 16's authorize issues its code itself (no approve step).
			return response, state, sid
		self.assertEqual(location.path, APPROVE_PATH)

		approve_query = {k: v[0] for k, v in parse_qs(location.query).items()}
		approve = frappe.get_attr(frappe.override_whitelisted_method(APPROVE_METHOD))
		response = self._call(approve, APPROVE_PATH, "GET", query=approve_query)
		return response, state, sid

	def _code_for(self, user, challenge) -> tuple[str, str]:
		"""As [user] signed in on the web: authorize, then approve; returns (code, state)."""
		response, state, _sid = self._approve_as(user, challenge)
		self.assertEqual(response.get("type"), "redirect", response)
		self.assertTrue(
			response["location"].startswith(DEFAULT_REDIRECT_URI + "?code="), response["location"]
		)
		params = parse_qs(urlsplit(response["location"]).query)
		self.assertEqual(params["state"], [state])
		frappe.set_user("Guest")
		return params["code"][0], state

	def _new_codes(self) -> set:
		return set(frappe.get_all(CODE, pluck="name")) - self._before[CODE]

	def _auth_logs(self, user, status) -> list[str]:
		return frappe.get_all(
			"Activity Log",
			filters={
				"user": user,
				"operation": "Login",
				"status": status,
				"creation": (">=", self._started),
			},
			pluck="subject",
		)

	def _partner_client(self) -> str:
		return (
			frappe.get_doc(
				{
					"doctype": OAUTH_CLIENT,
					"app_name": PARTNER_APP_NAME,
					"scopes": "all",
					"redirect_uris": PARTNER_REDIRECT_URI,
					"default_redirect_uri": PARTNER_REDIRECT_URI,
					"grant_type": "Authorization Code",
					"response_type": "Code",
					"skip_authorization": 1,
				}
			)
			.insert(ignore_permissions=True)
			.name
		)

	# --- approve, for the mobile client

	def test_approve_is_overridden_by_hr_api(self):
		self.assertEqual(frappe.override_whitelisted_method(APPROVE_METHOD), "future.mobile.oauth.approve")
		self.assertEqual(
			frappe.override_whitelisted_method(AUTHORIZE_METHOD), "future.mobile.oauth.authorize"
		)

	def test_approve_ends_the_web_session_and_keeps_the_redirect(self):
		_verifier, challenge = _pkce()
		response, state, sid = self._approve_as(seed.EMPLOYEE_USER, challenge)
		self.assertEqual(response.get("type"), "redirect", response)
		self.assertTrue(
			response["location"].startswith(DEFAULT_REDIRECT_URI + "?code="), response["location"]
		)
		self.assertEqual(parse_qs(urlsplit(response["location"]).query)["state"], [state])
		self.assertEqual(len(self._new_codes()), 1)
		self.assertTrue(self._session_ended(sid))

	def test_approve_writes_the_mobile_sign_in_log(self):
		_verifier, challenge = _pkce()
		self._code_for(seed.EMPLOYEE_USER, challenge)
		subject = f"{get_fullname(seed.EMPLOYEE_USER)} signed in to the mobile app"
		self.assertIn(subject, self._auth_logs(seed.EMPLOYEE_USER, "Success"))

	def assertRefusedToApp(self, response, state):
		self.assertEqual(response.get("type"), "redirect", response)
		self.assertEqual(
			response["location"],
			f"{DEFAULT_REDIRECT_URI}?{urlencode({'error': 'access_denied', 'state': state})}",
		)
		self.assertEqual(self._new_codes(), set())

	def test_refusal_redirects_to_calling_app(self):
		_verifier, challenge = _pkce()
		for uri in (ESS_REDIRECT_URI, DEFAULT_REDIRECT_URI):
			with patch.object(v1_auth, "should_run_2fa", return_value=True):
				response, state, _sid = self._approve_as(seed.EMPLOYEE_USER, challenge, redirect_uri=uri)
			self.assertEqual(response.get("type"), "redirect", response)
			self.assertEqual(
				response["location"],
				f"{uri}?{urlencode({'error': 'access_denied', 'state': state})}",
			)
			frappe.local.response = frappe._dict()
			frappe.set_user("Guest")

	def test_two_factor_user_is_refused(self):
		_verifier, challenge = _pkce()
		with patch.object(v1_auth, "should_run_2fa", return_value=True):
			response, state, sid = self._approve_as(seed.EMPLOYEE_USER, challenge)
		self.assertRefusedToApp(response, state)
		self.assertTrue(self._session_ended(sid))
		failed = self._auth_logs(seed.EMPLOYEE_USER, "Failed")
		self.assertTrue(any("two-factor" in subject for subject in failed), failed)
		self.assertFalse(
			any("signed in to the mobile app" in s for s in self._auth_logs(seed.EMPLOYEE_USER, "Success"))
		)

	def test_administrator_is_refused(self):
		_verifier, challenge = _pkce()
		response, state, sid = self._approve_as("Administrator", challenge)
		self.assertRefusedToApp(response, state)
		self.assertTrue(self._session_ended(sid))

	def test_expired_password_is_refused(self):
		_verifier, challenge = _pkce()
		with patch.object(v1_auth, "_password_expired", return_value=True):
			response, state, _sid = self._approve_as(seed.EMPLOYEE_USER, challenge)
		self.assertRefusedToApp(response, state)

	# --- approve, for any other client

	def test_other_client_is_unaffected(self):
		partner = self._partner_client()
		_verifier, challenge = _pkce()
		with patch.object(v1_auth, "should_run_2fa", return_value=True):
			response, state, sid = self._approve_as(
				seed.EMPLOYEE_USER, challenge, client_id=partner, redirect_uri=PARTNER_REDIRECT_URI
			)
		# Frappe's flow, unchanged: a code for the partner, no policy refusal, session kept.
		self.assertEqual(response.get("type"), "redirect", response)
		self.assertTrue(
			response["location"].startswith(PARTNER_REDIRECT_URI + "?code="), response["location"]
		)
		self.assertEqual(parse_qs(urlsplit(response["location"]).query)["state"], [state])
		self.assertTrue(_has_session_row(sid))
		self.assertNotIn("sid", frappe.local.cookie_manager.to_delete)
		self.assertFalse(
			any("signed in to the mobile app" in s for s in self._auth_logs(seed.EMPLOYEE_USER, "Success"))
		)

	def _redeem(self, code, verifier) -> tuple[int, dict]:
		form = {
			"grant_type": "authorization_code",
			"code": code,
			"redirect_uri": DEFAULT_REDIRECT_URI,
			"client_id": self.client_id,
			"code_verifier": verifier,
		}
		body = self._call(oauth2.get_token, TOKEN_PATH, "POST", form=form)
		status = body.pop("http_status_code", 200)
		return status, body

	def test_code_redeems_for_a_mobile_token_of_the_user(self):
		verifier, challenge = _pkce()
		code, _state = self._code_for(seed.EMPLOYEE_USER, challenge)
		status, body = self._redeem(code, verifier)
		self.assertEqual(status, 200, body)
		self.assertTrue(body.get("access_token"))
		self.assertTrue(body.get("refresh_token"))
		row = frappe.get_doc(TOKEN, body["access_token"])
		self.assertEqual(row.client, self.client_id)
		self.assertEqual(row.user, seed.EMPLOYEE_USER)
		self.assertEqual(row.status, "Active")
		# A code is used once.
		status, body = self._redeem(code, verifier)
		self.assertEqual(status, 400, body)

	def test_works_with_another_redirect_uri_listed(self):
		"""An admin's extra redirect URI next to ours (newline-joined, as an earlier hr_api wrote
		it) is normalised by ensure_oauth_client, and authorize still accepts ours."""
		original = frappe.db.get_value("OAuth Client", self.client_id, "redirect_uris")

		def restore():
			frappe.db.set_value("OAuth Client", self.client_id, "redirect_uris", original)
			frappe.db.commit()  # nosemgrep

		self.addCleanup(restore)
		frappe.db.set_value(
			"OAuth Client",
			self.client_id,
			"redirect_uris",
			f"https://partner.example/cb\n{DEFAULT_REDIRECT_URI}",
		)
		ensure_oauth_client()
		verifier, challenge = _pkce()
		code, _state = self._code_for(seed.EMPLOYEE_USER, challenge)
		status, body = self._redeem(code, verifier)
		self.assertEqual(status, 200, body)
		self.assertTrue(body.get("access_token"))

	def test_wrong_verifier_is_refused(self):
		_verifier, challenge = _pkce()
		code, _state = self._code_for(seed.EMPLOYEE_USER, challenge)
		other_verifier, _ = _pkce()
		status, body = self._redeem(code, other_verifier)
		self.assertEqual(status, 400, body)
		self.assertEqual(body.get("error"), "invalid_grant")
		self.assertFalse(body.get("access_token"))
		new_tokens = set(frappe.get_all(TOKEN, pluck="name")) - self._before[TOKEN]
		self.assertEqual(new_tokens, set())
