from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from future.mobile.api.v1 import public
from future.mobile.tests import seed

NO_EMPLOYEE_USER = "account-exists-noemp@alnoor.test"


class TestAccountExists(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = seed.run()
		if not frappe.db.exists("User", NO_EMPLOYEE_USER):
			frappe.get_doc(
				{
					"doctype": "User",
					"email": NO_EMPLOYEE_USER,
					"first_name": "NoEmployee",
					"send_welcome_email": 0,
				}
			).insert(ignore_permissions=True)
		cls._settings = frappe.db.get_value(
			"System Settings",
			None,
			["allow_login_using_mobile_number", "allow_login_using_user_name"],
			as_dict=True,
		)
		frappe.db.commit()  # nosemgrep

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		frappe.delete_doc("User", NO_EMPLOYEE_USER, ignore_permissions=True, force=True)
		frappe.db.commit()  # nosemgrep
		super().tearDownClass()

	def setUp(self):
		frappe.set_user("Guest")

	def tearDown(self):
		frappe.set_user("Administrator")
		for field, value in self._settings.items():
			frappe.db.set_single_value("System Settings", field, value)

	def exists(self, login):
		return public.account_exists(login)

	def test_active_employee_by_email(self):
		self.assertEqual(self.exists(seed.EMPLOYEE_USER), {"exists": True})
		self.assertEqual(self.exists(seed.MANAGER_USER), {"exists": True})

	def test_input_is_trimmed_and_case_insensitive(self):
		self.assertEqual(self.exists(f"  {seed.EMPLOYEE_USER.upper()}\t"), {"exists": True})

	def test_unknown_user(self):
		self.assertEqual(self.exists("nobody@alnoor.test"), {"exists": False})

	def test_malformed_input_is_a_plain_false(self):
		for login in (None, "", "   ", "x" * 141, 42, ["fatma@alnoor.test"], {"a": 1}):
			with self.subTest(login=login):
				self.assertEqual(self.exists(login), {"exists": False})

	def test_user_without_employee_exists(self):
		# Signs in and is told to ask HR to link the account (NoEmployee screen).
		self.assertEqual(self.exists(NO_EMPLOYEE_USER), {"exists": True})

	def test_guest_never_exists(self):
		self.assertEqual(self.exists("Guest"), {"exists": False})

	def test_disabled_user(self):
		frappe.db.set_value("User", seed.EMPLOYEE_USER, "enabled", 0)
		try:
			self.assertEqual(self.exists(seed.EMPLOYEE_USER), {"exists": False})
		finally:
			frappe.db.set_value("User", seed.EMPLOYEE_USER, "enabled", 1)

	def test_employee_not_active_still_exists(self):
		employee = self.seed["employee"]
		frappe.db.set_value("Employee", employee, "status", "Left")
		try:
			self.assertEqual(self.exists(seed.EMPLOYEE_USER), {"exists": True})
		finally:
			frappe.db.set_value("Employee", employee, "status", "Active")

	def test_disabled_user_without_employee(self):
		frappe.db.set_value("User", NO_EMPLOYEE_USER, "enabled", 0)
		try:
			self.assertEqual(self.exists(NO_EMPLOYEE_USER), {"exists": False})
		finally:
			frappe.db.set_value("User", NO_EMPLOYEE_USER, "enabled", 1)

	def test_username_only_when_login_by_username_is_allowed(self):
		username = frappe.db.get_value("User", seed.EMPLOYEE_USER, "username")
		self.assertTrue(username)
		frappe.db.set_single_value("System Settings", "allow_login_using_user_name", 0)
		self.assertEqual(self.exists(username), {"exists": False})
		frappe.db.set_single_value("System Settings", "allow_login_using_user_name", 1)
		self.assertEqual(self.exists(username), {"exists": True})

	def test_mobile_only_when_login_by_mobile_is_allowed(self):
		old = frappe.db.get_value("User", seed.EMPLOYEE_USER, "mobile_no")
		frappe.db.set_value("User", seed.EMPLOYEE_USER, "mobile_no", "+96891234500")
		try:
			frappe.db.set_single_value("System Settings", "allow_login_using_mobile_number", 0)
			self.assertEqual(self.exists("+96891234500"), {"exists": False})
			frappe.db.set_single_value("System Settings", "allow_login_using_mobile_number", 1)
			self.assertEqual(self.exists("+96891234500"), {"exists": True})
		finally:
			frappe.db.set_value("User", seed.EMPLOYEE_USER, "mobile_no", old)

	def test_guest_whitelisted_post_only(self):
		fn = public.account_exists
		self.assertIn(fn, frappe.guest_methods)
		self.assertEqual(frappe.allowed_http_methods_for_whitelisted_func[fn], ["POST"])

	def _as_request(self, ip, login):
		"""Calls account_exists as an HTTP request from [ip] would (form_dict carries login)."""
		with (
			patch.object(frappe.local, "request", SimpleNamespace(method="POST"), create=True),
			patch.object(frappe.local, "request_ip", ip, create=True),
			patch.dict(
				frappe.local.form_dict,
				{"cmd": "future.mobile.api.v1.public.account_exists", "login": login},
			),
		):
			return self.exists(login)

	def test_rate_limited_per_ip_and_login(self):
		frappe.cache.delete_keys("rl:")
		try:
			for _ in range(public.ACCOUNT_PROBE_LOGIN_LIMIT):
				self.assertEqual(self._as_request("203.0.113.7", "nobody@alnoor.test"), {"exists": False})
			with self.assertRaises(frappe.RateLimitExceededError):
				self._as_request("203.0.113.7", "nobody@alnoor.test")
			# Another login from the same address, or the same login from another address,
			# has its own budget.
			self.assertEqual(self._as_request("203.0.113.7", seed.EMPLOYEE_USER), {"exists": True})
			self.assertEqual(self._as_request("203.0.113.8", "nobody@alnoor.test"), {"exists": False})
		finally:
			frappe.cache.delete_keys("rl:")

	def test_per_login_budget_ignores_case_and_spaces(self):
		frappe.cache.delete_keys("rl:")
		try:
			variants = ["nobody@alnoor.test", " NoBody@Alnoor.test ", "NOBODY@ALNOOR.TEST\t"]
			for i in range(public.ACCOUNT_PROBE_LOGIN_LIMIT):
				self._as_request("203.0.113.20", variants[i % len(variants)])
			with self.assertRaises(frappe.RateLimitExceededError):
				self._as_request("203.0.113.20", "  nobody@ALNOOR.test")
		finally:
			frappe.cache.delete_keys("rl:")

	def test_rate_limited_per_ip_across_logins(self):
		frappe.cache.delete_keys("rl:")
		try:
			# Each login stays under its own budget; the per-IP cap still trips.
			for i in range(public.ACCOUNT_PROBE_IP_LIMIT):
				self._as_request("198.51.100.9", f"sweep{i}@alnoor.test")
			with self.assertRaises(frappe.RateLimitExceededError):
				self._as_request("198.51.100.9", "sweep-next@alnoor.test")
			# Another address is unaffected.
			self.assertEqual(self._as_request("198.51.100.10", seed.EMPLOYEE_USER), {"exists": True})
		finally:
			frappe.cache.delete_keys("rl:")

	def test_limits_are_ten_per_login_and_300_per_ip_per_minute(self):
		self.assertEqual(public.ACCOUNT_PROBE_LOGIN_LIMIT, 10)
		self.assertEqual(public.ACCOUNT_PROBE_IP_LIMIT, 300)
		self.assertEqual(public.ACCOUNT_PROBE_WINDOW, 60)
