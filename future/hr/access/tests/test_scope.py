"""Employee Access: who is restricted, and the own / team employees the hooks narrow to."""

import frappe
from frappe.tests import IntegrationTestCase

from future.hr.access import scope, settings
from future.mobile.connect import team
from future.mobile.connect.context import clear_settings_cache
from future.mobile.tests import seed
from future.setup.install import after_migrate

DOMAIN = "@access.test"
SETTINGS = "Future HR Settings"
TABLES = (
	("Employee Access Rule", "access_rules"),
	("Employee Access Report", "access_reports"),
	("Employee Access Role", "access_unrestricted_roles"),
)
TEXT_FIELDS = ("employee_self_edit_fields", "profile_request_blocklist")


def _user(name, roles):
	email = f"{name}{DOMAIN}"
	frappe.get_doc(
		{
			"doctype": "User",
			"email": email,
			"first_name": name.title(),
			"send_welcome_email": 0,
			"roles": [{"role": role} for role in roles],
		}
	).insert(ignore_permissions=True)
	return email


def _emp(first, **fields):
	doc = frappe.get_doc(
		{
			"doctype": "Employee",
			"custom_payroll_group": "Staff",
			"first_name": first,
			"last_name": "Access",
			"gender": "Male",
			"date_of_birth": "1990-01-01",
			"date_of_joining": "2020-01-01",
			"company": seed.COMPANY,
			"status": "Active",
			**fields,
		}
	)
	doc.insert(ignore_permissions=True)
	return doc.name


def _dept(name, parent=None, hod=None):
	return (
		frappe.get_doc(
			{
				"doctype": "Department",
				"department_name": name,
				"company": seed.COMPANY,
				"parent_department": parent or "All Departments",
				"custom_hod": hod,
				"is_group": 1,
			}
		)
		.insert(ignore_permissions=True)
		.name
	)


class TestAccessScope(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		seed.run()
		frappe.db.commit()

	def setUp(self):
		frappe.set_user("Administrator")
		# every fixture is rolled back after the test (nothing below commits)
		self.addCleanup(self._rollback)
		self.hr = _user("hr", ["Employee", "HR User"])
		self.sysman = _user("sysman", ["System Manager"])
		self.manager = _user("manager", ["Employee"])
		self.approver = _user("approver", ["Employee"])
		self.plain = _user("plain", ["Employee"])

		self.manager_emp = _emp("Manager", user_id=self.manager)
		self.plain_emp = _emp("Plain", user_id=self.plain)
		parent = _dept("Access P", hod=self.manager_emp)
		child = _dept("Access C", parent=parent)
		other = _dept("Access S")
		frappe.db.set_value("Employee", self.manager_emp, "department", parent)  # the HOD's own: excluded
		self.reportee = _emp("Reportee", reports_to=self.manager_emp, department=other)
		self.assigned = _emp("Assigned", leave_approver=self.manager, department=other)
		self.in_parent = _emp("InParent", department=parent)
		self.in_child = _emp("InChild", department=child)
		self.outsider = _emp("Outsider", department=other)
		self.approver_only = _emp("ApproverOnly", leave_approver=self.approver, department=other)
		settings.clear_cache()

	def _rollback(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()
		settings.clear_cache()
		clear_settings_cache()

	def _enable(self, on=1):
		frappe.db.set_single_value(SETTINGS, "employee_access_enabled", on)
		settings.clear_cache()

	def test_switch_off_means_unrestricted(self):
		self._enable(0)
		self.assertFalse(settings.is_restricted(self.plain))
		self.assertFalse(settings.is_restricted(self.manager))
		self._enable(1)
		self.assertTrue(settings.is_restricted(self.plain))
		self.assertTrue(settings.is_restricted(self.manager))
		self.assertFalse(settings.is_restricted("Administrator"))
		self.assertFalse(settings.is_restricted("Guest"))

	def test_unrestricted_roles_never_restricted(self):
		self._enable(1)
		self.assertFalse(settings.is_restricted(self.hr))
		self.assertFalse(settings.is_restricted(self.sysman))
		self.assertTrue(settings.is_restricted(self.plain))
		# a role HR adds to the table frees its holders
		frappe.get_doc(
			{
				"doctype": "Employee Access Role",
				"parent": SETTINGS,
				"parenttype": SETTINGS,
				"parentfield": "access_unrestricted_roles",
				"idx": 99,
				"role": "Leave Approver",
			}
		).db_insert()
		frappe.get_doc("User", self.plain).add_roles("Leave Approver")
		settings.clear_cache()
		self.assertFalse(settings.is_restricted(self.plain))

	def test_team_is_rm_plus_leave_approver_plus_hod_subtree(self):
		self.assertCountEqual(scope.own_employees(self.manager), [self.manager_emp])
		self.assertCountEqual(
			scope.team_employees(self.manager),
			[self.reportee, self.assigned, self.in_parent, self.in_child],
		)
		# a leave approver with no Employee of their own: only the employees assigned to them
		self.assertEqual(scope.own_employees(self.approver), [])
		self.assertCountEqual(scope.team_employees(self.approver), [self.approver_only])
		self.assertEqual(scope.team_employees(self.plain), [])

		self.assertTrue(scope.in_scope(self.manager, self.manager_emp, team=False))
		self.assertFalse(scope.in_scope(self.manager, self.reportee, team=False))
		self.assertTrue(scope.in_scope(self.manager, self.reportee, team=True))
		self.assertFalse(scope.in_scope(self.manager, self.outsider, team=True))
		self.assertFalse(scope.in_scope(self.manager, None, team=True))

	def test_team_includes_left_employees(self):
		frappe.db.set_value("Employee", self.reportee, {"status": "Left", "relieving_date": "2024-01-01"})
		frappe.db.set_value("Employee", self.in_child, "status", "Inactive")
		settings.clear_cache()
		team_now = scope.team_employees(self.manager)
		self.assertIn(self.reportee, team_now)
		self.assertIn(self.in_child, team_now)
		self.assertTrue(scope.in_scope(self.manager, self.reportee, team=True))

	def test_defaults_seeded_once(self):
		for child, _field in TABLES:
			frappe.db.delete(child, {"parent": SETTINGS, "parenttype": SETTINGS})
		for field in TEXT_FIELDS:
			frappe.db.set_single_value(SETTINGS, field, None)
		frappe.clear_document_cache(SETTINGS, SETTINGS)

		after_migrate()
		counts = {child: frappe.db.count(child, {"parent": SETTINGS}) for child, _field in TABLES}
		linked = settings._employee_linked_rules()
		self.assertEqual(
			counts["Employee Access Rule"],
			len(settings.DEFAULT_RULES) + len(linked) + len(settings.HANDLED_ELSEWHERE),
		)
		self.assertEqual(counts["Employee Access Report"], len(settings.DEFAULT_REPORTS))
		roles = [role for role in settings.DEFAULT_UNRESTRICTED_ROLES if frappe.db.exists("Role", role)]
		self.assertEqual(counts["Employee Access Role"], len(roles))
		# ruling F-4: Accounts pay claims and advances
		self.assertTrue({"Accounts User", "Accounts Manager"} <= set(settings.DEFAULT_UNRESTRICTED_ROLES))

		conf = settings.access_settings()
		self.assertFalse(conf.enabled)
		leave = settings.rule_for("Leave Application")
		self.assertEqual((leave.approver_field, leave.own_create, leave.team_read), ("leave_approver", 1, 1))
		self.assertEqual(settings.rule_for("Expense Claim").approver_field, "expense_approver")
		# ruling F-1: the app's expense and advance create / withdraw keep working
		for doctype in ("Expense Claim", "Employee Advance"):
			rule = settings.rule_for(doctype)
			self.assertEqual((rule.own_create, rule.own_write, rule.team_read), (1, 1, 0), doctype)
		# ruling F-2: the Employee-linked doctypes the employees use
		grievance = settings.rule_for("Employee Grievance")
		self.assertEqual(
			(grievance.employee_field, grievance.own_create, grievance.team_read), ("raised_by", 1, 0)
		)
		timesheet = settings.rule_for("Timesheet")
		self.assertEqual(
			(timesheet.employee_field, timesheet.own_create, timesheet.own_write, timesheet.team_read),
			("employee", 1, 1, 1),
		)
		if frappe.db.exists("DocType", "Call Log"):
			self.assertEqual(settings.rule_for("Call Log").employee_field, "call_received_by")
		self.assertEqual(settings.rule_for("Attendance Request").approver_field, "custom_current_approver")
		self.assertEqual(settings.rule_for("Employee").employee_field, "name")
		for handled in ("Salary Slip", "Performance Appraisal", "Goal", "Goal Update", "Goal Assignment"):
			self.assertTrue(settings.rule_for(handled).handled_elsewhere, handled)
		for handled in ("Resignation", "Tenure Review", "Employee Referral"):
			self.assertTrue(settings.rule_for(handled).handled_elsewhere, handled)
		self.assertTrue(settings.report_rule("Income Tax Deductions").refused)
		self.assertFalse(settings.report_rule("Employee CTC Break-up").team_allowed)
		self.assertTrue(settings.report_rule("Leave Ledger").team_allowed)
		self.assertIsNone(settings.rule_for("Employee Promotion"))
		self.assertIn("cell_number", conf.self_edit_fields)
		self.assertIn("reports_to", conf.profile_request_blocklist)
		self.assertNotIn("bank_ac_no", conf.profile_request_blocklist)

		# HR edits a row and a text field: a second migrate keeps both and adds nothing
		row = frappe.db.get_value(
			"Employee Access Rule", {"parent": SETTINGS, "ref_doctype": "Attendance"}, "name"
		)
		frappe.db.set_value("Employee Access Rule", row, "team_read", 0)
		frappe.db.set_single_value(SETTINGS, "employee_self_edit_fields", "cell_number")
		after_migrate()
		self.assertEqual(
			{child: frappe.db.count(child, {"parent": SETTINGS}) for child, _field in TABLES}, counts
		)
		self.assertEqual(frappe.db.get_value("Employee Access Rule", row, "team_read"), 0)
		self.assertEqual(frappe.db.get_single_value(SETTINGS, "employee_self_edit_fields"), "cell_number")

	def test_ensure_default_rules_adds_missing_linked_rows_once(self):
		frappe.db.delete("Employee Access Rule", {"parent": SETTINGS, "parenttype": SETTINGS})
		frappe.clear_document_cache(SETTINGS, SETTINGS)
		# an empty table is seed_defaults' to fill
		settings.ensure_default_rules()
		self.assertFalse(frappe.db.count("Employee Access Rule", {"parent": SETTINGS}))
		settings.seed_defaults()
		linked = {row["ref_doctype"] for row in settings._employee_linked_rules()}
		self.assertTrue({"Employee Grievance", "Timesheet"} <= linked)
		# a table seeded before these rows were defaults, with one of them edited by HR
		frappe.db.delete(
			"Employee Access Rule", {"parent": SETTINGS, "ref_doctype": ("in", list(linked - {"Timesheet"}))}
		)
		timesheet = frappe.db.get_value(
			"Employee Access Rule", {"parent": SETTINGS, "ref_doctype": "Timesheet"}
		)
		frappe.db.set_value("Employee Access Rule", timesheet, "team_read", 0)
		before = frappe.db.count("Employee Access Rule", {"parent": SETTINGS})
		settings.ensure_default_rules()
		after = frappe.db.count("Employee Access Rule", {"parent": SETTINGS})
		self.assertEqual(after, before + len(linked) - 1)
		self.assertEqual(frappe.db.get_value("Employee Access Rule", timesheet, "team_read"), 0)
		self.assertEqual(settings.rule_for("Employee Grievance").employee_field, "raised_by")
		idx = frappe.get_all("Employee Access Rule", {"parent": SETTINGS}, pluck="idx")
		self.assertEqual(len(idx), len(set(idx)))
		# idempotent
		settings.ensure_default_rules()
		self.assertEqual(frappe.db.count("Employee Access Rule", {"parent": SETTINGS}), after)

	def test_seed_blanks_missing_approver_field(self):
		frappe.db.delete("Employee Access Rule", {"parent": SETTINGS, "parenttype": SETTINGS})
		frappe.clear_document_cache(SETTINGS, SETTINGS)
		settings.seed_defaults()
		# HRMS 16 has no expense_approver on Employee Advance: seeded blank, not a dangling name
		self.assertFalse(frappe.get_meta("Employee Advance").has_field("expense_approver"))
		self.assertEqual(settings.rule_for("Employee Advance").approver_field, "")
		self.assertEqual(settings.rule_for("Employee Advance").employee_field, "employee")
		self.assertEqual(settings.rule_for("Leave Application").approver_field, "leave_approver")
		self.assertEqual(settings.rule_for("Employee").employee_field, "name")
		self.assertEqual(settings.rule_for("Holiday List").employee_field, "")

	def test_settings_reject_unknown_employee_field(self):
		doc = frappe.get_doc(SETTINGS)
		doc.access_rules = []  # only the rows below
		doc.append("access_rules", {"ref_doctype": "Attendance", "employee_field": "no_such_field"})
		with self.assertRaises(frappe.ValidationError) as raised:
			doc.validate_access_rules()
		self.assertIn("no_such_field", str(raised.exception))

		doc.access_rules[-1].employee_field = "employee"
		doc.access_rules[-1].approver_field = "no_such_approver"
		with self.assertRaises(frappe.ValidationError):
			doc.validate_access_rules()

		# name, blanks, Holiday List and handled-elsewhere rows pass
		doc.access_rules[-1].approver_field = ""
		doc.append("access_rules", {"ref_doctype": "Employee", "employee_field": "name"})
		doc.append("access_rules", {"ref_doctype": "Holiday List", "employee_field": "employee"})
		doc.append(
			"access_rules", {"ref_doctype": "Goal", "employee_field": "whatever", "handled_elsewhere": 1}
		)
		doc.validate_access_rules()

	def test_empty_unrestricted_table_falls_back_to_defaults(self):
		frappe.db.delete("Employee Access Role", {"parent": SETTINGS, "parenttype": SETTINGS})
		self._enable(1)
		self.assertEqual(
			settings.access_settings().unrestricted_roles, set(settings.DEFAULT_UNRESTRICTED_ROLES)
		)
		self.assertFalse(settings.is_restricted(self.hr))
		self.assertFalse(settings.is_restricted(self.sysman))
		self.assertTrue(settings.is_restricted(self.plain))

	def test_connect_team_of_unchanged(self):
		frappe.db.set_single_value("Future Connect Settings", "team_hr_sees_all", 1)
		clear_settings_cache()
		# Active only, self excluded, sorted by name: the same members as the scope engine's, less the left
		frappe.db.set_value("Employee", self.reportee, {"status": "Left", "relieving_date": "2024-01-01"})
		members = team.team_of(self.manager)
		self.assertCountEqual(members, [self.assigned, self.in_parent, self.in_child])
		self.assertNotIn(self.manager_emp, members)
		self.assertEqual(
			members,
			frappe.get_all(
				"Employee", {"name": ("in", members)}, order_by="employee_name asc, name asc", pluck="name"
			),
		)
		self.assertEqual(team.team_of(self.approver), [self.approver_only])

		# an HR Manager sees every Active employee but themself while team_hr_sees_all is on
		frappe.get_doc("User", self.hr).add_roles("HR Manager")
		hr_emp = _emp("Hr", user_id=self.hr)
		active = frappe.get_all("Employee", {"status": "Active", "name": ("!=", hr_emp)}, pluck="name")
		self.assertCountEqual(team.team_of(self.hr), active)
		frappe.db.set_single_value("Future Connect Settings", "team_hr_sees_all", 0)
		clear_settings_cache()
		self.assertEqual(team.team_of(self.hr), [])
