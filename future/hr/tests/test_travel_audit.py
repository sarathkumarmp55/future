"""Travel audit (future.hr.travel.audit, TR-45): a read-only GET for HR Manager / System Manager that lists
what the travel policy still needs on the site, check by check, with what HR does about it.

Uses test_travel_matrix's set-up (every role a real user). Every test runs inside a savepoint that is
rolled back."""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from future.hr.tests import test_travel_claim as base
from future.hr.tests import test_travel_matrix as matrix
from future.hr.tests.test_travel_claim import HR_HEAD, hotel
from future.hr.tests.test_travel_matrix import DH, DIRECTOR
from future.hr.tests.test_travel_request import HR_MANAGER
from future.hr.tests.test_travel_routing import FINANCE, MGMT, _user
from future.hr.travel import audit, defaults
from future.hr.travel.policy import CLAIM_TYPES, SETTINGS, TABLES
from future.mobile.tests.seed import COMPANY, EMPLOYEE_USER, HR_USER

KEYS = [
	"switch",
	"approver_users",
	"employee_grades",
	"employee_logins",
	"designations",
	"departments",
	"rates",
	"matrix",
	"claim_types",
	"travel_request_permissions",
	"advance_accounts",
	"holiday_lists",
	"upload_limits",
	"stuck_approvals",
]


class TestTravelAudit(IntegrationTestCase):
	desk_claim = base.TestTravelClaim.desk_claim

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = base.run()
		frappe.db.commit()
		cls.employee = cls.seed["employee"]

	def setUp(self):
		matrix.TestTravelMatrix.setUp(self)
		frappe.db.set_single_value(SETTINGS, "travel_finance_head", FINANCE)
		_user(FINANCE, "Faisal")

	def tearDown(self):
		matrix.TestTravelMatrix.tearDown(self)

	def run_audit(self, user=HR_MANAGER) -> dict:
		frappe.set_user(user)
		try:
			return {c["key"]: c for c in audit.travel_audit()["checks"]}
		finally:
			frappe.set_user("Administrator")

	def names(self, check) -> list[str]:
		return [i["name"] for i in check["items"]]

	def test_shape_roles_and_get_only(self):
		checks = self.run_audit()
		self.assertEqual(list(checks), KEYS)
		for check in checks.values():
			self.assertEqual(set(check), {"key", "label", "status", "count", "items", "fix"})
			self.assertIn(check["status"], ("ok", "warn", "error"))
			self.assertTrue(check["fix"])
			self.assertLessEqual(len(check["items"]), audit.ITEM_LIMIT)
		for user in (EMPLOYEE_USER, HR_USER, "Guest"):
			with self.subTest(user=user), self.assertRaises(frappe.PermissionError):
				self.run_audit(user)
		self.assertEqual(frappe.allowed_http_methods_for_whitelisted_func[audit.travel_audit], ["GET"])

	def test_writes_nothing(self):
		statements = []
		real = frappe.db.sql

		def spy(query, *args, **kwargs):
			statements.append(str(query).strip().split(None, 1)[0].lower())
			return real(query, *args, **kwargs)

		with patch.object(frappe.db, "sql", spy):
			self.run_audit()
		self.assertTrue(statements)
		self.assertFalse(
			{s for s in statements if s in ("insert", "update", "delete", "replace", "alter", "create")}
		)

	def test_set_up_site(self):
		"""After Apply Travel Defaults and the users of the matrix tests: the policy parts are ok; what
		the test site still lacks is named (Finance Head without Expense Approver, HR Manager's read on
		Travel Request)."""
		checks = self.run_audit()
		for key in ("switch", "rates", "matrix"):
			self.assertEqual(checks[key]["status"], "ok", (key, checks[key]))
		# other companies on the site (demo data) may still lack accounts; the test company has them
		self.assertFalse([i for i in checks["claim_types"]["items"] if COMPANY in i["missing"]])
		self.assertNotIn(self.department, self.names(checks["departments"]))
		self.assertEqual(checks["approver_users"]["status"], "error")
		self.assertEqual(
			[(i["name"], i["missing"]) for i in checks["approver_users"]["items"]],
			[("Finance Head", f"{FINANCE} does not have the Expense Approver role")],
		)
		self.assertEqual(checks["travel_request_permissions"]["status"], "error")
		self.assertIn("HR Manager", self.names(checks["travel_request_permissions"]))
		self.assertEqual(
			self.names(checks["upload_limits"]),
			[
				"Request size (site config max_file_size)",
				"File size (System Settings)",
				"Odometer photo limit (Future HR Settings)",
			],
		)

	def test_switch_and_defaults(self):
		self.assertEqual(self.run_audit()["switch"]["status"], "ok")
		applied = frappe.db.get_single_value(SETTINGS, defaults.APPLIED_FIELD)
		frappe.db.set_single_value(SETTINGS, defaults.APPLIED_FIELD, None)
		self.assertEqual(self.run_audit()["switch"]["status"], "error")
		frappe.db.set_single_value(SETTINGS, defaults.APPLIED_FIELD, applied)
		self.switch(False)
		self.assertEqual(self.run_audit()["switch"]["status"], "warn")

	switch = base.TestTravelClaim.switch

	def test_approver_users(self):
		frappe.db.set_single_value(SETTINGS, {"travel_finance_head": None})
		frappe.db.set_value("User", MGMT, "enabled", 0)
		items = {i["name"]: i["missing"] for i in self.run_audit()["approver_users"]["items"]}
		self.assertEqual(items["Finance Head"], "not set")
		self.assertIn("disabled", items["Management user"])
		self.assertNotIn("HR Head", items)  # HR_HEAD: enabled, Expense Approver

	def test_employees_without_a_user(self):
		"""TR-15: exception approval is refused for an employee without a login: a warning, count + first 50."""
		check = self.run_audit()["employee_logins"]
		self.assertNotIn(self.employee, " ".join(self.names(check)))  # fatma has a login
		frappe.db.set_value("Employee", self.employee, "user_id", None)
		check = self.run_audit()["employee_logins"]
		self.assertEqual(check["status"], "warn")
		self.assertTrue(any(n.startswith(f"{self.employee}:") for n in self.names(check)))
		self.assertEqual(check["fix"], "Link a user to each employee who claims travel.")
		self.assertGreaterEqual(check["count"], len(check["items"]))

	def test_grades_and_designations(self):
		designation = "ZZ Travel Audit Role"
		frappe.get_doc({"doctype": "Designation", "designation_name": designation}).insert()
		frappe.db.set_value("Employee", self.employee, {"grade": None, "designation": designation})
		checks = self.run_audit()
		self.assertEqual(checks["employee_grades"]["status"], "error")
		[item] = [i for i in checks["employee_grades"]["items"] if i["name"].startswith(self.employee)]
		self.assertIn(designation, item["missing"])
		self.assertIn(designation, self.names(checks["designations"]))
		self.assertEqual(checks["designations"]["status"], "warn")

		# mapped in the table: the engine finds the grade, nothing to fix for this employee
		frappe.get_doc(
			{
				"doctype": TABLES["travel_designation_grades"],
				"parent": SETTINGS,
				"parenttype": SETTINGS,
				"parentfield": "travel_designation_grades",
				"designation": designation,
				"grade": "Middle Management",
			}
		).db_insert()
		checks = self.run_audit()
		self.assertFalse(
			[i for i in checks["employee_grades"]["items"] if i["name"].startswith(self.employee)]
		)
		self.assertNotIn(designation, self.names(checks["designations"]))

	def test_departments(self):
		frappe.db.set_value("Department", self.department, {"custom_hod": None, "custom_director": None})
		check = self.run_audit()["departments"]
		self.assertEqual(check["status"], "warn")  # Management falls back to the settings' user
		[item] = [i for i in check["items"] if i["name"] == self.department]
		self.assertIn("no Department Head", item["missing"])
		self.assertIn(MGMT, item["missing"])
		frappe.db.set_single_value(SETTINGS, "travel_management_user", None)
		self.assertEqual(self.run_audit()["departments"]["status"], "error")

	def test_rates_and_matrix(self):
		frappe.db.delete(
			TABLES["travel_hotel_limits"], {"parent": SETTINGS, "grade": "Associates", "city_category": "C"}
		)
		frappe.db.delete(TABLES["travel_approval_matrix"], {"parent": SETTINGS, "nature": "Upgrade"})
		checks = self.run_audit()
		self.assertEqual(checks["rates"]["status"], "warn")
		self.assertEqual(
			[(i["name"], i["missing"]) for i in checks["rates"]["items"]],
			[("Associates", "hotel limit for category C")],
		)  # Associates' missing four-wheeler rate is the policy's own
		self.assertEqual(checks["matrix"]["status"], "error")
		self.assertEqual(self.names(checks["matrix"]), ["Upgrade"])

	def test_claim_types(self):
		hotel_type = CLAIM_TYPES["Hotel"]
		frappe.db.delete("Expense Claim Account", {"parent": hotel_type, "company": COMPANY})
		frappe.db.set_value("Expense Claim Type", CLAIM_TYPES["Fare"], "custom_travel_item", None)
		check = self.run_audit()["claim_types"]
		self.assertEqual(check["status"], "error")
		items = {i["name"]: i["missing"] for i in check["items"]}
		self.assertIn(COMPANY, items[hotel_type])
		self.assertIn("Fare", items)

	def test_travel_request_permission_and_advance_account(self):
		frappe.get_doc(
			{"doctype": "Custom DocPerm", "parent": "Travel Request", "role": "HR Manager", "read": 1}
		).insert(ignore_permissions=True)
		frappe.get_doc(
			{
				"doctype": "Custom DocPerm",
				"parent": "Travel Request",
				"role": "Employee",
				"create": 1,
				"read": 1,
			}
		).insert(ignore_permissions=True)
		self.assertEqual(self.run_audit()["travel_request_permissions"]["status"], "ok")

		frappe.db.set_value("Company", COMPANY, "default_employee_advance_account", None)
		check = self.run_audit()["advance_accounts"]
		self.assertEqual(check["status"], "warn")
		self.assertIn(COMPANY, self.names(check))

	def test_stuck_approvals(self):
		doc = self.desk_claim(hotel(amount=5000, custom_exception_reason="Conference"))
		self.assertEqual(self.run_audit()["stuck_approvals"]["status"], "ok")
		frappe.db.set_value("User", DIRECTOR, "enabled", 0)  # Management, still to decide
		check = self.run_audit()["stuck_approvals"]
		self.assertEqual(check["status"], "error")
		[item] = [i for i in check["items"] if doc.name in i["name"]]
		self.assertIn(DIRECTOR, item["missing"])
		self.assertNotIn(DH, item["missing"])
		self.assertNotIn(HR_HEAD, item["missing"])
