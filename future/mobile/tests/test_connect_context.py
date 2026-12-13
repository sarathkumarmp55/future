import frappe
from frappe.tests import IntegrationTestCase

from future.mobile.connect.context import connect_api, current_employee, get_settings
from future.mobile.tests import seed


class TestConnectContext(seed.RestoreConnectSettings, IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = seed.run()

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_current_employee_returns_own_record(self):
		frappe.set_user(seed.EMPLOYEE_USER)
		emp = current_employee()
		self.assertEqual(emp.name, self.seed["employee"])
		self.assertEqual(emp.user_id, seed.EMPLOYEE_USER)
		for key in ("employee_name", "gender", "designation", "department", "company", "image", "reports_to"):
			self.assertIn(key, emp)

	def test_user_without_employee_gets_403(self):
		frappe.set_user("Administrator")
		with self.assertRaises(frappe.PermissionError) as ctx:
			current_employee()
		self.assertIn("No employee linked to your login.", str(ctx.exception))
		self.assertIsNone(current_employee(throw=False))

	def test_connect_api_guards_endpoint(self):
		@connect_api
		def endpoint():
			return "ok"

		frappe.set_user("Administrator")
		with self.assertRaises(frappe.PermissionError):
			endpoint()
		frappe.set_user(seed.EMPLOYEE_USER)
		self.assertEqual(endpoint(), "ok")

	def test_settings_defaults(self):
		settings = get_settings()
		self.assertEqual(settings.el_max_days, 7)
		self.assertEqual(settings.regularisation_max_per_month, 5)
