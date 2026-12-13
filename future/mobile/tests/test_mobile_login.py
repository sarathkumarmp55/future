"""future.mobile.api.v1.auth.login: the app's sign-in, which replaces Frappe's removed OAuth password
grant. None of these tests use the password grant, so they pass on Frappe versions with or
without it."""

from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.auth import CookieManager, LoginAttemptTracker, validate_auth
from frappe.tests import IntegrationTestCase
from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request

from future.mobile.api.v1 import auth, bootstrap
from future.mobile.auth import ensure_oauth_client
from future.mobile.exceptions import MobileSignInNotConfigured
from future.mobile.push.devices import active_session_hashes, sha256_hex
from future.mobile.tests import seed

TOKEN = "OAuth Bearer Token"
LOGIN_CMD = "future.mobile.api.v1.auth.login"
IP = "203.0.113.50"
TRACKER_HASHES = ("login_failed_count", "login_failed_time")
SETTINGS_FIELDS = (
	"allow_login_using_user_name",
	"allow_login_using_mobile_number",
	"allow_consecutive_login_attempts",
	"allow_login_after_fail",
	"disable_user_pass_login",
	"force_user_to_reset_password",
)


def _refuse_employee_on_login(login_manager=None):
	"""A stand-in for another app's on_login hook (e.g. crenya_pos_api.refuse_login)."""
	if login_manager.user == seed.EMPLOYEE_USER:
		raise frappe.AuthenticationError("A device user has no password login")


@contextmanager
def _werkzeug_request(
	headers: dict | None = None, form: dict | None = None, path: str = "/", method: str = "POST"
):
	"""A real frappe.local.request (headers, body; a query string in [path]), restored afterwards."""
	had = hasattr(frappe.local, "request")
	old = getattr(frappe.local, "request", None)
	builder = EnvironBuilder(
		path=path, base_url="https://hr-test.local", method=method, headers=headers or {}, data=form
	)
	frappe.local.request = Request(builder.get_environ())
	try:
		yield frappe.local.request
	finally:
		if had:
			frappe.local.request = old
		else:
			del frappe.local.request


class TestMobileLogin(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		seed.run()
		cls.client_id = ensure_oauth_client()
		cls._settings = {f: frappe.db.get_single_value("System Settings", f) for f in SETTINGS_FIELDS}
		frappe.db.commit()  # nosemgrep

	def setUp(self):
		self._reset_trackers()
		frappe.set_user("Guest")

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.local.response = frappe._dict()
		frappe.form_dict.clear()
		for field, value in self._settings.items():
			frappe.db.set_single_value("System Settings", field, value)
		frappe.clear_cache(doctype="System Settings")
		self._reset_trackers()

	@staticmethod
	def _reset_trackers():
		frappe.cache.delete_keys("rl:")
		for key in TRACKER_HASHES:
			frappe.cache.delete_value(key)

	def _settings_set(self, **values):
		for field, value in values.items():
			frappe.db.set_single_value("System Settings", field, value)
		frappe.clear_cache(doctype="System Settings")

	def login(self, usr, pwd, ip=IP, extra=None):
		"""auth.login as an HTTP POST from [ip] would call it; returns (status, body)."""
		form = {"cmd": LOGIN_CMD, "usr": usr, "pwd": pwd, **(extra or {})}
		frappe.local.response = frappe._dict()
		request = SimpleNamespace(method="POST", path=f"/api/method/{LOGIN_CMD}")
		with (
			patch.object(frappe.local, "request", request, create=True),
			patch.object(frappe.local, "request_ip", ip, create=True),
			patch.dict(frappe.local.form_dict, form),
		):
			self.assertIsNone(auth.login(usr=usr, pwd=pwd))
			self.assertNotIn("pwd", frappe.local.form_dict)
		body = dict(frappe.local.response)
		frappe.local.response = frappe._dict()
		status = body.pop("http_status_code", 200)
		return status, body

	def assertInvalidGrant(self, result, description="Invalid login credentials"):
		status, body = result
		self.assertEqual(status, 401)
		self.assertEqual(body, {"error": "invalid_grant", "error_description": description})

	def assertDenied(self, result, description):
		status, body = result
		self.assertEqual(status, 403)
		self.assertEqual(body["error"], "access_denied")
		self.assertIn(description, body["error_description"])

	def _failed_count(self, key):
		return LoginAttemptTracker(key).login_failed_count

	def _active_tokens(self, user=seed.EMPLOYEE_USER):
		return frappe.db.count(TOKEN, {"user": user, "status": "Active", "client": self.client_id})

	# --- success

	def test_success_answers_like_get_token(self):
		status, body = self.login(seed.EMPLOYEE_USER, seed.PASSWORD)
		self.assertEqual(status, 200)
		self.assertEqual(set(body), {"access_token", "refresh_token", "expires_in", "token_type", "scope"})
		self.assertEqual(body["token_type"], "Bearer")
		self.assertEqual(body["expires_in"], 3600)
		self.assertEqual(body["scope"], "all")
		self.assertNotEqual(body["access_token"], body["refresh_token"])

		row = frappe.get_doc(TOKEN, body["access_token"])
		self.assertEqual(row.client, self.client_id)
		self.assertEqual(row.user, seed.EMPLOYEE_USER)
		self.assertEqual(row.status, "Active")
		self.assertEqual(row.scopes, "all")
		self.assertEqual(row.refresh_token, body["refresh_token"])
		self.assertEqual(row.expires_in, 3600)
		remaining = (row.expiration_time - frappe.utils.now_datetime()).total_seconds()
		self.assertTrue(3500 < remaining <= 3600, remaining)
		# The mobile session is known to push delivery (session_hash binding).
		self.assertIn(sha256_hex(body["access_token"]), active_session_hashes(seed.EMPLOYEE_USER))
		self.assertEqual(frappe.session.user, "Guest")

	def test_token_works_as_bearer_for_bootstrap(self):
		_, body = self.login(seed.EMPLOYEE_USER, seed.PASSWORD)
		with _werkzeug_request(
			{"Authorization": f"Bearer {body['access_token']}"},
			path="/api/method/future.mobile.api.v1.bootstrap.get",
		):
			validate_auth()
			self.assertEqual(frappe.session.user, seed.EMPLOYEE_USER)
			data = bootstrap.get()
		self.assertEqual(data["user"]["email"], seed.EMPLOYEE_USER)
		self.assertTrue(data["employee"])

	def test_token_refreshes_with_the_standard_refresh_grant(self):
		_, body = self.login(seed.EMPLOYEE_USER, seed.PASSWORD)
		form = {
			"grant_type": "refresh_token",
			"refresh_token": body["refresh_token"],
			"client_id": self.client_id,
		}
		from frappe.integrations.oauth2 import get_token

		frappe.local.form_dict = frappe._dict(form)
		with _werkzeug_request(form=form), patch.object(frappe.db, "commit"):
			get_token()
		refreshed = dict(frappe.local.response)
		frappe.local.response = frappe._dict()
		self.assertNotIn("error", refreshed)
		self.assertTrue(refreshed["access_token"])
		self.assertNotEqual(refreshed["access_token"], body["access_token"])
		# hr_api's rotation hook revoked the signed-in token.
		self.assertEqual(frappe.db.get_value(TOKEN, body["access_token"], "status"), "Revoked")
		self.assertEqual(frappe.db.get_value(TOKEN, refreshed["access_token"], "status"), "Active")
		self.assertEqual(frappe.db.get_value(TOKEN, refreshed["access_token"], "user"), seed.EMPLOYEE_USER)

	def test_no_web_session_or_cookie(self):
		frappe.local.cookie_manager = CookieManager()
		sessions = frappe.db.count("Sessions", {"user": seed.EMPLOYEE_USER})
		status, _ = self.login(seed.EMPLOYEE_USER, seed.PASSWORD)
		self.assertEqual(status, 200)
		self.assertEqual(frappe.db.count("Sessions", {"user": seed.EMPLOYEE_USER}), sessions)
		self.assertEqual(frappe.local.cookie_manager.cookies, {})
		self.assertEqual(frappe.session.user, "Guest")

	def test_success_resets_failed_attempts_and_logs(self):
		self._settings_set(allow_consecutive_login_attempts=5, allow_login_after_fail=60)
		self.login(seed.EMPLOYEE_USER, "wrong")
		self.assertEqual(self._failed_count(seed.EMPLOYEE_USER), 1)
		self.assertEqual(self.login(seed.EMPLOYEE_USER, seed.PASSWORD)[0], 200)
		self.assertFalse(self._failed_count(seed.EMPLOYEE_USER))
		last = frappe.get_all(
			"Activity Log",
			filters={"user": seed.EMPLOYEE_USER, "operation": "Login"},
			fields=["status", "subject"],
			order_by="creation desc",
			limit=1,
		)[0]
		self.assertEqual(last.status, "Success")
		self.assertIn("mobile app", last.subject)

	def test_post_body_cannot_trigger_refresh_rotation(self):
		_, first = self.login(seed.EMPLOYEE_USER, seed.PASSWORD)
		# A grant_type/refresh_token smuggled into the sign-in must not revoke another session.
		_, second = self.login(
			seed.EMPLOYEE_USER,
			seed.PASSWORD,
			extra={"grant_type": "refresh_token", "refresh_token": first["refresh_token"]},
		)
		self.assertTrue(second["access_token"])
		self.assertEqual(frappe.db.get_value(TOKEN, first["access_token"], "status"), "Active")

	# --- login identifiers

	def test_username_only_when_allowed(self):
		username = frappe.db.get_value("User", seed.EMPLOYEE_USER, "username")
		self.assertTrue(username)
		self._settings_set(allow_login_using_user_name=0)
		self.assertInvalidGrant(self.login(username, seed.PASSWORD))
		self._settings_set(allow_login_using_user_name=1)
		status, body = self.login(username, seed.PASSWORD)
		self.assertEqual(status, 200)
		self.assertEqual(frappe.db.get_value(TOKEN, body["access_token"], "user"), seed.EMPLOYEE_USER)

	def test_email_is_trimmed(self):
		self.assertEqual(self.login(f"  {seed.EMPLOYEE_USER} ", seed.PASSWORD)[0], 200)

	# --- refusals

	def test_wrong_password_is_invalid_grant_and_counts(self):
		self._settings_set(allow_consecutive_login_attempts=5, allow_login_after_fail=60)
		before = self._active_tokens()
		self.assertInvalidGrant(self.login(seed.EMPLOYEE_USER, "wrong-password"))
		self.assertEqual(self._failed_count(seed.EMPLOYEE_USER), 1)
		self.assertEqual(self._failed_count(IP), 1)
		self.assertEqual(self._active_tokens(), before)
		failed = frappe.get_all(
			"Activity Log",
			filters={"user": seed.EMPLOYEE_USER, "status": "Failed"},
			fields=["subject"],
			order_by="creation desc",
			limit=1,
		)
		self.assertEqual(failed[0].subject, "Invalid login credentials")

	def test_unknown_user_reads_like_wrong_password(self):
		self.assertInvalidGrant(self.login("nobody@alnoor.test", "x"))

	def test_incomplete_or_malformed_input(self):
		self.assertInvalidGrant(self.login(seed.EMPLOYEE_USER, ""))
		self.assertInvalidGrant(self.login("", seed.PASSWORD))
		self.assertInvalidGrant(self.login(seed.EMPLOYEE_USER, "x" * 513))
		self.assertInvalidGrant(self.login("a" * 200, seed.PASSWORD))

	def test_guest_refused(self):
		self.assertInvalidGrant(self.login("Guest", "anything"))
		self.assertInvalidGrant(self.login("Guest", ""))

	def test_disabled_user_refused(self):
		frappe.db.set_value("User", seed.EMPLOYEE_USER, "enabled", 0)
		try:
			before = self._active_tokens()
			# Same generic answer as a wrong password: no enumeration.
			self.assertInvalidGrant(self.login(seed.EMPLOYEE_USER, seed.PASSWORD))
			self.assertEqual(self._active_tokens(), before)
		finally:
			frappe.db.set_value("User", seed.EMPLOYEE_USER, "enabled", 1)

	def test_lockout_refuses_even_the_right_password(self):
		self._settings_set(allow_consecutive_login_attempts=2, allow_login_after_fail=60)
		self.assertInvalidGrant(self.login(seed.EMPLOYEE_USER, "wrong-1", ip="198.51.100.1"))
		self.assertInvalidGrant(self.login(seed.EMPLOYEE_USER, "wrong-2", ip="198.51.100.2"))
		# Frappe locks once the failures exceed the allowed count.
		self.assertInvalidGrant(self.login(seed.EMPLOYEE_USER, "wrong-3", ip="198.51.100.3"))
		status, body = self.login(seed.EMPLOYEE_USER, seed.PASSWORD, ip="198.51.100.5")
		self.assertEqual(status, 401)
		self.assertEqual(body["error"], "invalid_grant")
		self.assertIn("locked", body["error_description"])
		self.assertEqual(frappe.local.message_log, [])
		# Another account is not locked.
		self.assertEqual(self.login(seed.MANAGER_USER, seed.PASSWORD, ip="198.51.100.4")[0], 200)

	def _with_on_login(self, *methods):
		real = frappe.get_hooks

		def hooks(hook=None, *args, **kwargs):
			return list(methods) if hook == "on_login" else real(hook, *args, **kwargs)

		return patch.object(auth.frappe, "get_hooks", side_effect=hooks)

	def test_on_login_hook_can_refuse(self):
		before = self._active_tokens()
		with self._with_on_login(f"{__name__}._refuse_employee_on_login"):
			self.assertDenied(self.login(seed.EMPLOYEE_USER, seed.PASSWORD), "device user")
			# The hook sees the real user: others still sign in.
			self.assertEqual(self.login(seed.MANAGER_USER, seed.PASSWORD)[0], 200)
		self.assertEqual(self._active_tokens(), before)  # no token for the refused employee

	def test_site_on_login_hooks_run_and_allow(self):
		# The bench's real hooks (frappe's unseen-notes reader) run without refusing.
		self.assertEqual(self.login(seed.EMPLOYEE_USER, seed.PASSWORD)[0], 200)

	def test_administrator_refused(self):
		before = self._active_tokens()
		with patch.object(auth, "_authenticate", return_value="Administrator"):
			self.assertDenied(self.login("Administrator", "x"), "Administrator")
		self.assertEqual(self._active_tokens(), before)

	def test_password_login_disabled(self):
		self._settings_set(disable_user_pass_login=1)
		self.assertDenied(self.login(seed.EMPLOYEE_USER, seed.PASSWORD), "not allowed")

	def test_two_factor_is_not_bypassed(self):
		before = self._active_tokens()
		with patch.object(auth, "should_run_2fa", return_value=True):
			self.assertDenied(self.login(seed.EMPLOYEE_USER, seed.PASSWORD), "two-factor")
			# A wrong password still reads as a wrong password, never as "uses 2FA".
			self.assertInvalidGrant(self.login(seed.EMPLOYEE_USER, "wrong"))
		self.assertEqual(self._active_tokens(), before)

	def test_expired_password_refused(self):
		self._settings_set(force_user_to_reset_password=30)
		old = frappe.db.get_value("User", seed.EMPLOYEE_USER, "last_password_reset_date")
		frappe.db.set_value(
			"User",
			seed.EMPLOYEE_USER,
			"last_password_reset_date",
			frappe.utils.add_days(frappe.utils.today(), -31),
		)
		try:
			self.assertDenied(self.login(seed.EMPLOYEE_USER, seed.PASSWORD), "expired")
		finally:
			frappe.db.set_value("User", seed.EMPLOYEE_USER, "last_password_reset_date", old)

	def test_ip_restriction(self):
		frappe.db.set_value("User", seed.EMPLOYEE_USER, "restrict_ip", "10.20.")
		try:
			self.assertDenied(self.login(seed.EMPLOYEE_USER, seed.PASSWORD, ip="203.0.113.9"), "IP Address")
			self.assertEqual(frappe.local.message_log, [])
			self.assertEqual(self.login(seed.EMPLOYEE_USER, seed.PASSWORD, ip="10.20.0.5")[0], 200)
		finally:
			frappe.db.set_value("User", seed.EMPLOYEE_USER, "restrict_ip", None)

	def test_login_hours(self):
		hour = int(frappe.utils.now_datetime().strftime("%H"))
		field, value = ("login_after", hour + 1) if hour < 23 else ("login_before", hour)
		frappe.db.set_value("User", seed.EMPLOYEE_USER, field, value)
		try:
			self.assertDenied(self.login(seed.EMPLOYEE_USER, seed.PASSWORD), "not allowed at this time")
		finally:
			frappe.db.set_value("User", seed.EMPLOYEE_USER, field, 0)

	def test_missing_client_answers_like_site_info(self):
		with patch.object(auth, "get_oauth_client_id", return_value=None):
			with self.assertRaisesRegex(MobileSignInNotConfigured, "Mobile sign-in is not configured"):
				self.login(seed.EMPLOYEE_USER, seed.PASSWORD)

	# --- endpoint

	def test_guest_whitelisted_post_only(self):
		fn = auth.login
		self.assertIn(fn, frappe.guest_methods)
		self.assertEqual(frappe.allowed_http_methods_for_whitelisted_func[fn], ["POST"])

	def test_rate_limited_per_ip_and_login(self):
		for _ in range(auth.LOGIN_ATTEMPT_LOGIN_LIMIT):
			self.login("nobody@alnoor.test", "x", ip="192.0.2.7")
		with self.assertRaises(frappe.RateLimitExceededError):
			self.login(" NoBody@alnoor.test", "x", ip="192.0.2.7")
		# Another login from that address, or that login elsewhere, has its own budget.
		self.assertEqual(self.login(seed.EMPLOYEE_USER, seed.PASSWORD, ip="192.0.2.7")[0], 200)
		self.assertInvalidGrant(self.login("nobody@alnoor.test", "x", ip="192.0.2.8"))

	def test_rate_limited_per_ip_across_logins(self):
		with patch.object(auth, "_authenticate", side_effect=auth.SignInRefused(401, "invalid_grant", "x")):
			for i in range(auth.LOGIN_ATTEMPT_IP_LIMIT):
				self.login(f"sweep{i}@alnoor.test", "x", ip="192.0.2.30")
			with self.assertRaises(frappe.RateLimitExceededError):
				self.login("sweep-next@alnoor.test", "x", ip="192.0.2.30")

	def test_limits(self):
		self.assertEqual(auth.LOGIN_ATTEMPT_LOGIN_LIMIT, 10)
		self.assertEqual(auth.LOGIN_ATTEMPT_IP_LIMIT, 300)
		self.assertEqual(auth.LOGIN_ATTEMPT_WINDOW, 60)
