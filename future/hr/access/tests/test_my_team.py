"""Employee Access: the "My Team" script report (spec §14), run through Salary Privacy's run_report."""

import json

import frappe
from frappe.tests import IntegrationTestCase

from future.hr import salary_privacy
from future.hr.access import settings
from future.hr.access.tests import test_scope as ts
from future.mobile.connect.context import clear_settings_cache
from future.mobile.tests import seed as test_seed

SETTINGS = "Future HR Settings"
REPORT = "My Team"
COLUMNS = [
	"employee",
	"employee_name",
	"designation",
	"department",
	"date_of_joining",
	"reports_to",
	"leave_approver",
	"company_email",
	"cell_number",
	"status",
	"group",
]
PRIVATE = {
	"date_of_birth",
	"bank_ac_no",
	"bank_name",
	"pan_number",
	"ctc",
	"salary",
	"personal_email",
	"passport_number",
	"gender",
}


class TestMyTeam(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		test_seed.run()
		frappe.db.commit()

	def setUp(self):
		frappe.set_user("Administrator")
		self.addCleanup(self._rollback)
		if not frappe.db.exists("Employee Access Report", {"parent": SETTINGS}):
			settings.seed_defaults()
		self.manager = ts._user("manager", ["Employee"])
		self.plain = ts._user("plain", ["Employee"])
		self.hr = ts._user("hr", ["Employee", "HR User"])
		self.manager_emp = ts._emp("Manager", user_id=self.manager)
		self.plain_emp = ts._emp("Plain", user_id=self.plain)
		self.hr_emp = ts._emp("Hr", user_id=self.hr)
		parent = ts._dept("Team P", hod=self.manager_emp)
		child = ts._dept("Team C", parent=parent)
		other = ts._dept("Team S")
		frappe.db.set_value("Employee", self.manager_emp, "department", parent)
		self.reportee = ts._emp(
			"Reportee",
			reports_to=self.manager_emp,
			department=other,
			company_email="reportee@team.test",
			cell_number="9999900000",
		)
		self.in_child = ts._emp("InChild", department=child)
		self.outsider = ts._emp("Outsider", department=other)
		frappe.db.delete("User Permission", {"user": ("in", (self.manager, self.plain, self.hr))})
		for user in (self.manager, self.plain, self.hr):
			frappe.cache.hdel("user_permissions", user)
			frappe.clear_cache(user=user)
		settings.clear_cache()

	def _rollback(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()
		frappe.clear_cache(doctype="Employee")
		settings.clear_cache()
		clear_settings_cache()

	def _enable(self, on=1):
		frappe.db.set_single_value(SETTINGS, "employee_access_enabled", on)
		settings.clear_cache()

	def _run(self, user, **filters):
		frappe.set_user(user)
		settings.clear_cache()
		filters.setdefault("status", "Active")
		result = salary_privacy.run_report(REPORT, json.dumps(filters))
		return result["result"], [c["fieldname"] for c in result["columns"]]

	def _ids(self, rows):
		return {r["employee"] for r in rows}

	def test_rm_sees_only_team_columns(self):
		self._enable(1)
		rows, columns = self._run(self.manager)
		self.assertEqual(columns, COLUMNS)
		self.assertFalse(PRIVATE & set(columns))
		for row in rows:
			self.assertEqual(set(row), set(COLUMNS))
		self.assertIn(self.reportee, self._ids(rows))
		self.assertNotIn(self.outsider, self._ids(rows))
		self.assertNotIn(self.manager_emp, self._ids(rows))
		mine = next(r for r in rows if r["employee"] == self.reportee)
		self.assertEqual(mine["company_email"], "reportee@team.test")
		self.assertEqual(mine["cell_number"], "9999900000")
		self.assertEqual(mine["reports_to"], self.manager_emp)
		self.assertEqual(mine["group"], "Staff")

	def test_hod_sees_subtree(self):
		self._enable(1)
		rows, _columns = self._run(self.manager)
		self.assertTrue({self.reportee, self.in_child} <= self._ids(rows))
		self.assertNotIn(self.plain_emp, self._ids(rows))
		filtered, _c = self._run(
			self.manager, department=frappe.db.get_value("Employee", self.in_child, "department")
		)
		self.assertEqual(self._ids(filtered), {self.in_child})

	def test_plain_employee_sees_empty(self):
		self._enable(1)
		rows, columns = self._run(self.plain)
		self.assertEqual(rows, [])
		self.assertEqual(columns, COLUMNS)

	def test_hr_sees_all(self):
		self._enable(1)
		rows, _columns = self._run(self.hr)
		self.assertTrue(
			{self.manager_emp, self.plain_emp, self.reportee, self.in_child, self.outsider} <= self._ids(rows)
		)

	def test_switch_off_uses_connect_team_and_hr_all(self):
		self._enable(0)
		rows, _columns = self._run(self.manager)
		self.assertIn(self.reportee, self._ids(rows))
		self.assertNotIn(self.outsider, self._ids(rows))
		self.assertNotIn(self.manager_emp, self._ids(rows))
		self.assertEqual(self._run(self.plain)[0], [])
		self.assertTrue({self.outsider, self.manager_emp} <= self._ids(self._run(self.hr)[0]))

	def test_status_filter(self):
		self._enable(1)
		frappe.db.set_value("Employee", self.reportee, "status", "Inactive")
		self.assertNotIn(self.reportee, self._ids(self._run(self.manager)[0]))
		self.assertIn(self.reportee, self._ids(self._run(self.manager, status="Inactive")[0]))
