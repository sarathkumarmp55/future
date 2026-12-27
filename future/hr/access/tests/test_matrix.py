"""Employee Access end to end (Task 7): every seeded rule and report as an employee, an RM, a leave approver,
an HOD and HR; the Future Connect / Future ESS endpoints and the approval chain after the switch; and the
read-only live audit helper (future.hr.access.audit).

Every fixture is rolled back after each test; the switch, Salary Privacy and User Permissions are left as
they were found."""

import csv
import io
import json
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, getdate

from future.hr import salary_privacy
from future.hr.access import audit, permissions, reports, scope, settings
from future.hr.access.tests import test_scope as ts
from future.hr.access.tests.test_permissions import _insert
from future.mobile.api.v1 import advance, approvals, attendance, expense, leave, payslip, requests
from future.mobile.connect import chain, ess
from future.mobile.connect.context import clear_settings_cache
from future.mobile.connect.fields import ensure_connect_fields
from future.mobile.custom_fields import ensure_property_setters
from future.mobile.tests import seed as test_seed
from future.mobile.tests import test_connect_chain as connect_chain_tests
from future.mobile.tests.seed import level_employee
from future.mobile.tests.test_approvals import _ensure_user
from future.mobile.tests.test_connect_ess import app_header
from future.mobile.tests.test_expense import fixture
from future.mobile.tests.test_expense import item as expense_item
from future.mobile.tests.test_leave import _free_week

SETTINGS = "Future HR Settings"
CHAIN_ADMIN = connect_chain_tests.ADMIN
CHAIN_LEAD = connect_chain_tests.LEAD
MANAGER_USER = test_seed.MANAGER_USER
EMPLOYEE_USER = test_seed.EMPLOYEE_USER
QUEUE_KINDS = ("leave", "attendance", "compoff")
DOC_PTYPES = ("read", "print", "email")
OWN_ONLY_PTYPES = ("write", "submit", "cancel", "delete", "amend", "create")
MY_TEAM = "My Team"


class AccessTestMixin:
	"""Rollback after every test, and the switch helpers the matrix and the app checks share."""

	def _rollback(self):
		frappe.set_user("Administrator")
		frappe.local.form_dict = frappe._dict()
		frappe.db.rollback()
		frappe.clear_cache()  # roles, DocPerms and User Permissions of the rolled-back users
		frappe.clear_cache(doctype=salary_privacy.SETTINGS)
		salary_privacy.clear_memo()
		settings.clear_cache()
		clear_settings_cache()

	def _enable(self, on=1):
		frappe.db.set_single_value(SETTINGS, "employee_access_enabled", on)
		settings.clear_cache()

	def _drop_user_permissions(self, users):
		"""What "Switch to scope rules" does to the self User Permissions (rolled back after the test)."""
		frappe.db.delete("User Permission", {"user": ("in", list(users))})
		for user in users:
			frappe.cache.hdel("user_permissions", user)
			frappe.clear_cache(user=user)

	def _as(self, user):
		frappe.set_user(user)
		settings.clear_cache()
		getattr(frappe.local, "request_cache", {}).clear()


class TestAccessMatrix(AccessTestMixin, IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		test_seed.run()
		frappe.db.commit()

	def setUp(self):
		frappe.set_user("Administrator")
		self.addCleanup(self._rollback)
		if not frappe.db.exists("Employee Access Rule", {"parent": SETTINGS}):
			settings.seed_defaults()
		self.plain = ts._user("plain", ["Employee"])
		self.rm = ts._user("rm", ["Employee"])
		self.approver = ts._user("approver", ["Employee", "Leave Approver"])
		self.hod = ts._user("hod", ["Employee"])
		self.hr = ts._user("hr", ["Employee", "HR User"])
		self.users = (self.plain, self.rm, self.approver, self.hod, self.hr)

		self.rm_emp = ts._emp("Rm", user_id=self.rm)
		self.plain_emp = ts._emp("Plain", user_id=self.plain, reports_to=self.rm_emp)
		self.approver_emp = ts._emp("Approver", user_id=self.approver)
		self.assigned_emp = ts._emp("Assigned", leave_approver=self.approver)
		self.hod_emp = ts._emp("Hod", user_id=self.hod)
		parent = ts._dept("Matrix P", hod=self.hod_emp)
		child = ts._dept("Matrix C", parent=parent)
		self.dept_emp = ts._emp("InChild", department=child)
		self.hr_emp = ts._emp("Hr", user_id=self.hr)
		self.outsider = ts._emp("Outsider")
		self.employees = (
			self.plain_emp,
			self.rm_emp,
			self.approver_emp,
			self.assigned_emp,
			self.hod_emp,
			self.dept_emp,
			self.hr_emp,
			self.outsider,
		)
		# own and team of each restricted user (HR is unrestricted and sees everything)
		self.own = {
			self.plain: {self.plain_emp},
			self.rm: {self.rm_emp},
			self.approver: {self.approver_emp},
			self.hod: {self.hod_emp},
		}
		self.team = {
			self.plain: set(),
			self.rm: {self.plain_emp},
			self.approver: {self.assigned_emp},
			self.hod: {self.dept_emp},
		}
		self._drop_user_permissions(self.users)
		settings.clear_cache()

	# --- fixtures

	def _rule_doctypes(self):
		"""(doctype, target) of every seeded rule the hooks govern. Holiday List is derived from the
		employees' lists (test_permissions.test_holiday_list_only_assigned); it is checked below."""
		found = []
		for doctype in settings.access_settings().rules:
			if doctype == "Holiday List" or not frappe.db.exists("DocType", doctype):
				continue
			target = permissions._target(doctype)
			if target:
				found.append((doctype, target))
		return found

	def _rows(self, doctype, target):
		"""{employee: document name}: one raw row per employee (the hooks read the employee field only)."""
		if doctype == "Employee":
			return {emp: emp for emp in self.employees}
		return {
			emp: _insert(doctype, **{target.field: emp, "company": test_seed.COMPANY, "docstatus": 0}).name
			for emp in self.employees
		}

	def _hook_list(self, doctype, user, names):
		condition = permissions.query_conditions(user, doctype=doctype)
		where = f" and {condition}" if condition else ""
		return set(
			frappe.db.sql_list(
				f"select name from `tab{doctype}` where name in %(names)s{where}",
				{"names": tuple(names)},
			)
		)

	def _role_reads(self, doctype, user):
		return bool(frappe.permissions.get_role_permissions(frappe.get_meta(doctype), user=user).get("read"))

	# --- the matrix

	def test_matrix_every_rule_doctype_list_form_report_print(self):
		rule_doctypes = self._rule_doctypes()
		self.assertTrue({"Attendance", "Leave Application", "Employee"} <= {dt for dt, _t in rule_doctypes})

		# switched off: the hooks narrow nobody (baseline)
		self._enable(0)
		for doctype, target in rule_doctypes:
			rows = self._rows(doctype, target)
			for user in self.users:
				self.assertEqual(permissions.query_conditions(user, doctype=doctype), "", (doctype, user))
				doc = frappe.get_doc(doctype, rows[self.outsider])
				for ptype in (*DOC_PTYPES, *OWN_ONLY_PTYPES, "share"):
					self.assertIs(permissions.has_permission(doc, ptype, user=user), True, (doctype, ptype))

		self._enable(1)
		for user in self.users:
			if user == self.hr:
				self.assertFalse(settings.is_restricted(user))
				continue
			self.assertTrue(settings.is_restricted(user), user)
			self.assertEqual(set(scope.own_employees(user)), self.own[user], user)
			self.assertEqual(set(scope.team_employees(user)), self.team[user], user)

		for doctype, target in rule_doctypes:
			rows = self._rows(doctype, target)
			names = set(rows.values())
			for user in self.users:
				with self.subTest(doctype=doctype, user=user):
					self._check_doctype(doctype, target, rows, names, user)

		for report, rule in settings.access_settings().reports.items():
			if frappe.db.exists("Report", report):
				for user in self.users:
					with self.subTest(report=report, user=user):
						self._check_report(report, rule, user)

		self._check_holiday_list()

	def _check_doctype(self, doctype, target, rows, names, user):
		if user == self.hr:
			self.assertEqual(permissions.query_conditions(user, doctype=doctype), "")
			for name in names:
				doc = frappe.get_doc(doctype, name)
				for ptype in (*DOC_PTYPES, *OWN_ONLY_PTYPES, "share"):
					self.assertIs(permissions.has_permission(doc, ptype, user=user), True, ptype)
			if self._role_reads(doctype, user):
				listed = set(
					frappe.get_list(doctype, user=user, filters={"name": ("in", names)}, pluck="name")
				)
				self.assertEqual(listed, names)
			return

		own = self.own[user]
		visible_emps = own | (self.team[user] if target.team else set())
		expected = {rows[emp] for emp in visible_emps}
		# list (the query condition) and, where the role reads the doctype, the list view itself
		self.assertEqual(self._hook_list(doctype, user, names), expected)
		if self._role_reads(doctype, user):
			listed = set(frappe.get_list(doctype, user=user, filters={"name": ("in", names)}, pluck="name"))
			self.assertEqual(listed, expected)

		for emp, name in rows.items():
			doc = frappe.get_doc(doctype, name)
			readable = emp in visible_emps
			# form, print and email
			for ptype in DOC_PTYPES:
				self.assertEqual(permissions.has_permission(doc, ptype, user=user), readable, (emp, ptype))
			if self._role_reads(doctype, user):
				self.assertEqual(
					bool(frappe.has_permission(doctype, "read", doc=doc, user=user)), readable, emp
				)
			# report / export on one's own only
			self.assertEqual(permissions.has_permission(doc, "report", user=user), emp in own, emp)
			# changes: own only, and only where the rule allows; never share
			for ptype in OWN_ONLY_PTYPES:
				flag = permissions.OWN_FLAG.get(ptype)
				allowed = emp in own and bool(flag and target.rule.get(flag))
				if allowed and doctype == permissions.CHECKIN and ptype == "create":
					allowed = bool(
						frappe.db.get_single_value("HR Settings", "allow_employee_checkin_from_mobile_app")
					)
				self.assertEqual(permissions.has_permission(doc, ptype, user=user), allowed, (emp, ptype))
			self.assertFalse(permissions.has_permission(doc, "share", user=user), emp)

	def _check_report(self, report, rule, user):
		self._as(user)
		try:
			if user == self.hr:
				filters = {"employee": self.outsider}
				self.assertIs(reports.guard(report, filters), filters)
				return
			field = (rule.employee_filter or "").strip()
			if rule.refused or not field:
				with self.assertRaises(frappe.PermissionError):
					reports.guard(report, {"employee": next(iter(self.own[user]))})
				return
			own = next(iter(self.own[user]))
			self.assertEqual(reports.guard(report, {field: own})[field], own)
			for member in self.team[user]:
				if rule.team_allowed:
					self.assertEqual(reports.guard(report, {field: member})[field], member)
				else:
					with self.assertRaises(frappe.PermissionError):
						reports.guard(report, {field: member})
			with self.assertRaises(frappe.PermissionError):
				reports.guard(report, {field: self.outsider})
			# a missing filter is filled only when the user's own employee is the only choice
			if rule.team_allowed and self.team[user]:
				with self.assertRaises(frappe.PermissionError):
					reports.guard(report, {})
			else:
				self.assertEqual(reports.guard(report, {})[field], own)
		finally:
			self._as("Administrator")

	def _check_holiday_list(self):
		year = getdate().year
		lists = {
			emp: _insert(
				"Holiday List",
				holiday_list_name=f"TMX {frappe.generate_hash(length=8)}",
				from_date=f"{year}-01-01",
				to_date=f"{year}-12-31",
			).name
			for emp in self.employees
		}
		for emp, name in lists.items():
			frappe.db.set_value("Employee", emp, "holiday_list", name)
		team_read = bool(settings.rule_for("Holiday List").team_read)
		for user in self.users:
			if user == self.hr:
				self.assertEqual(permissions.query_conditions(user, doctype="Holiday List"), "")
				continue
			scope.request_cache().clear()
			visible = self.own[user] | (self.team[user] if team_read else set())
			self.assertEqual(
				self._hook_list("Holiday List", user, lists.values()), {lists[emp] for emp in visible}, user
			)
			for emp, name in lists.items():
				doc = frappe.get_doc("Holiday List", name)
				self.assertEqual(permissions.has_permission(doc, "read", user=user), emp in visible, emp)
				self.assertFalse(permissions.has_permission(doc, "write", user=user), emp)

	# --- My Team export (ruling T6-a: custom columns never reach the export)

	def test_my_team_export_strips_custom_columns_for_hr(self):
		custom = [
			{
				"doctype": "Employee",
				"fieldname": "date_of_birth",
				"label": "Date of Birth",
				"link_field": {"fieldname": "employee"},
				"insert_after_index": 0,
			}
		]
		for on in (0, 1):
			self._enable(on)
			self._as(self.hr)
			frappe.local.form_dict = frappe._dict(
				report_name=MY_TEAM,
				filters=json.dumps({"status": "Active"}),
				custom_columns=json.dumps(custom),
				file_format_type="CSV",
				visible_idx="[]",
				ignore_visible_idx=1,
				export_in_background=0,
			)
			frappe.local.response = frappe._dict()
			salary_privacy.export_report()
			self.assertNotIn("custom_columns", frappe.local.form_dict)
			content = frappe.local.response.filecontent
			if isinstance(content, bytes):
				content = content.decode("utf-8-sig")
			header = next(csv.reader(io.StringIO(content)))
			self.assertIn("Employee ID", header, header)
			self.assertNotIn("Date of Birth", header, header)
			body = content.split("\n", 1)[1]
			self.assertNotIn("1990-01-01", body)  # every fixture's date of birth
			self._as("Administrator")


class TestAccessApps(AccessTestMixin, IntegrationTestCase):
	"""Future Connect / Future ESS after the switch: the approval queues, the employee's own endpoints and
	the Desk approval chain (connect_chain.js -> chain.decide_from_desk) by restricted chain approvers."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = test_seed.run()
		ensure_connect_fields()
		ensure_property_setters()
		frappe.db.commit()
		cls.monday = _free_week(cls.seed)
		cls.employee = cls.seed["employee"]

	def setUp(self):
		frappe.set_user("Administrator")
		self.addCleanup(self._rollback)
		if not frappe.db.exists("Employee Access Rule", {"parent": SETTINGS}):
			settings.seed_defaults()
		_ensure_user(CHAIN_ADMIN, "Aisha", ["Employee"])
		_ensure_user(CHAIN_LEAD, "Lateef", ["Employee"])
		frappe.db.set_value(
			"Employee",
			self.employee,
			{
				"custom_approval_level_1": level_employee(CHAIN_ADMIN),
				"custom_approval_level_2": level_employee(CHAIN_LEAD),
				"reports_to": self.seed["manager"],
			},
		)
		settings.clear_cache()

	# the chain module's own fixtures (they read the same seed, users and settings)
	_comp_off_setup = connect_chain_tests.TestConnectChain._comp_off_setup

	def _apply_leave(self):
		self._as(EMPLOYEE_USER)
		day = str(self.monday)
		name = leave.apply("Annual Leave", day, day, reason="Matrix check")["name"]
		self._as("Administrator")
		return name

	def _attendance_request(self, offset=1):
		self._as(EMPLOYEE_USER)
		day = str(add_days(self.monday, offset))
		name = attendance.request_create(day, day, "Official Meeting / Client Visit")["name"]
		self._as("Administrator")
		return name

	def _queues(self, users):
		"""{(user, kind): queue rows} and {user: counts}, each as the user sees it in the app."""
		found = {}
		for user in users:
			self._as(user)
			for kind in QUEUE_KINDS:
				found[(user, kind)] = approvals.queue(kind)
			found[(user, "counts")] = approvals.counts()
		self._as("Administrator")
		return found

	def _desk(self, user, doctype, name, decision="Approve", reason=""):
		self._as(user)
		try:
			return chain.decide_from_desk(doctype, name, decision, reason)
		finally:
			self._as("Administrator")

	def test_connect_approval_queues_unchanged(self):
		leave_name = self._apply_leave()
		request = self._attendance_request()
		comp_off = self._comp_off_setup()
		users = (CHAIN_ADMIN, CHAIN_LEAD, MANAGER_USER)

		self._enable(0)
		before = self._queues(users)
		for kind, name in (("leave", leave_name), ("attendance", request), ("compoff", comp_off)):
			self.assertIn(name, [row["name"] for row in before[(CHAIN_ADMIN, kind)]], kind)

		self._enable(1)
		self.assertTrue(settings.is_restricted(CHAIN_ADMIN))
		self.assertEqual(self._queues(users), before)
		# after "Switch to scope rules": the self User Permissions are gone
		self._drop_user_permissions((*users, EMPLOYEE_USER))
		self.assertEqual(self._queues(users), before)

	def test_connect_and_ess_endpoints_still_work_for_employee(self):
		month = self.seed["attendance_month"]

		def endpoints():
			self._as(EMPLOYEE_USER)
			try:
				with app_header("ess"):
					home = ess.home()
				home.pop("server_time")
				slips = payslip.list()
				calendar = attendance.calendar(month)
				return home, slips, calendar
			finally:
				self._as("Administrator")

		self._enable(0)
		before = endpoints()
		self.assertTrue(before[1]["slips"] or before[1]["years"])
		self.assertTrue(before[2]["days"])
		self._enable(1)
		self.assertTrue(settings.is_restricted(EMPLOYEE_USER))
		self.assertEqual(endpoints(), before)
		self._drop_user_permissions((EMPLOYEE_USER,))
		self.assertEqual(endpoints(), before)

	def test_expense_and_advance_flows_after_switch(self):
		"""Ruling F-1: Future Connect's expense create (with a receipt) and advance create + withdraw keep
		working for a restricted employee, with the default rule rows."""
		for doctype, _field, *flags, _approver in settings.DEFAULT_RULES:
			if doctype in ("Expense Claim", "Employee Advance"):
				frappe.db.set_value(
					"Employee Access Rule",
					{"parent": SETTINGS, "ref_doctype": doctype},
					dict(zip(settings.RULE_FLAGS, flags, strict=True)),
				)
		# withdrawing deletes the draft: the delete right comes from Employee Self Service (as today)
		frappe.get_doc("User", EMPLOYEE_USER).add_roles("Employee Self Service")
		self._enable(1)
		self._drop_user_permissions((EMPLOYEE_USER,))
		self.assertTrue(settings.is_restricted(EMPLOYEE_USER))

		self._as(EMPLOYEE_USER)
		claim = expense._create(self.employee, [expense_item()], "", "", [fixture("receipt.png")])
		# the receipt is on disk: removed before the rollback (cleanups run last-in first-out)
		self.addCleanup(self._delete_files, "Expense Claim", claim["name"])
		self.assertEqual((claim["receipts"], claim["duplicate"]), (1, False))
		self.assertTrue(frappe.has_permission("Expense Claim", "read", doc=claim["name"]))
		made = advance.create("Client visit", "50.000")
		self.assertTrue(requests.get("advance", made["name"])["can_withdraw"])
		self.assertEqual(requests.withdraw("advance", made["name"])["name"], made["name"])
		self._as("Administrator")
		self.assertFalse(frappe.db.exists("Employee Advance", made["name"]))

	def _delete_files(self, doctype, name):
		frappe.set_user("Administrator")
		for file in frappe.get_all(
			"File", {"attached_to_doctype": doctype, "attached_to_name": name}, pluck="name"
		):
			frappe.delete_doc("File", file, force=1, ignore_permissions=True)

	def test_desk_chain_approvers_decide_after_switch(self):
		"""Deferred T2 item: a restricted chain approver approves Attendance Request and Compensatory Leave
		Request from the Desk form (decide_from_desk), level by level, up to the final submit."""
		self._enable(1)
		self._drop_user_permissions((CHAIN_ADMIN, CHAIN_LEAD, MANAGER_USER, EMPLOYEE_USER))
		for user in (CHAIN_ADMIN, CHAIN_LEAD, MANAGER_USER):
			self.assertTrue(settings.is_restricted(user), user)

		request = self._attendance_request()
		for user in (CHAIN_ADMIN, CHAIN_LEAD):
			state = self._desk(user, "Attendance Request", request)
			self.assertTrue(state["open"])
		self._desk(MANAGER_USER, "Attendance Request", request)
		self.assertEqual(frappe.db.get_value("Attendance Request", request, "docstatus"), 1)

		comp_off = self._comp_off_setup()
		# the applicant's colleagues outside the chain may not decide it
		with self.assertRaises(frappe.PermissionError):
			self._desk(CHAIN_LEAD, "Compensatory Leave Request", comp_off)
		self._desk(CHAIN_ADMIN, "Compensatory Leave Request", comp_off)
		self._desk(CHAIN_LEAD, "Compensatory Leave Request", comp_off)
		with patch("hrms.hr.utils.nowdate", return_value="2026-12-31"):
			self._desk(MANAGER_USER, "Compensatory Leave Request", comp_off)
		values = frappe.db.get_value(
			"Compensatory Leave Request", comp_off, ["docstatus", "leave_allocation"], as_dict=True
		)
		self.assertEqual(values.docstatus, 1)
		self.assertTrue(values.leave_allocation)
		# the approver who decided keeps no write on the employee's request once it moved on
		doc = frappe.get_doc("Compensatory Leave Request", comp_off)
		self.assertFalse(permissions.has_permission(doc, "write", user=CHAIN_ADMIN))


class TestAccessAudit(AccessTestMixin, IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		test_seed.run()
		frappe.db.commit()

	def setUp(self):
		frappe.set_user("Administrator")
		self.addCleanup(self._rollback)
		if not frappe.db.exists("Employee Access Rule", {"parent": SETTINGS}):
			settings.seed_defaults()

	def test_audit_capture_read_only(self):
		writes = frappe.db.transaction_writes
		result = audit.capture()
		self.assertEqual(frappe.db.transaction_writes, writes)
		self.assertEqual(
			set(result),
			{
				"employee_access_enabled",
				"scope_active",
				"custom_docperms",
				"role_holders",
				"user_permissions",
				"leave_approvers",
				"hods",
				"employee_search",
				"salary_privacy_enabled",
				"company_count",
				"report_manager_holders",
				"report_custom_roles",
				"ungoverned_employee_doctypes",
				"restricted_role_holders",
			},
		)
		self.assertEqual(set(result["employee_search"]), {"search_fields", "title_field"})
		self.assertEqual(result["company_count"], frappe.db.count("Company"))
		self.assertEqual(set(result["report_manager_holders"]), {"count", "users"})
		self.assertTrue(set(result["report_custom_roles"]) <= set(settings.access_settings().reports))
		self.assertEqual(set(result["restricted_role_holders"]), set(audit.RESTRICTED_ROLES_AUDITED))
		self.assertIn("Employee", result["custom_docperms"])
		for rows in result["custom_docperms"].values():
			for row in rows:
				self.assertEqual(set(row), {"role", "permlevel", "if_owner", "rights"})
		self.assertEqual(set(result["role_holders"]), set(audit.AUDITED_ROLES))
		for held in result["role_holders"].values():
			self.assertEqual(set(held), {"count", "users"})
			self.assertEqual(held["count"], len(held["users"]))
		self.assertEqual(
			result["user_permissions"],
			{
				row.allow: row.count
				for row in frappe.get_all(
					"User Permission", fields=["allow", {"COUNT": "*", "as": "count"}], group_by="allow"
				)
			},
		)
		approvers = frappe.get_all(
			"Employee", filters={"leave_approver": ("is", "set")}, pluck="leave_approver", distinct=True
		)
		self.assertEqual(result["leave_approvers"], len(set(approvers)))
		hods = frappe.get_all("Department", filters={"custom_hod": ("is", "set")}, pluck="custom_hod")
		self.assertEqual(result["hods"], len(set(hods)))
		# counts and names only: no Employee or salary values
		text = json.dumps(result, default=str)
		for value in frappe.get_all("Employee", pluck="date_of_birth", limit=20):
			if value:
				self.assertNotIn(str(value), text)

	def test_ungoverned_employee_doctypes(self):
		plain = ts._user("plain", ["Employee"])
		self.assertTrue(settings.is_restricted(plain, ignore_switch=True))
		# Call Log links an Employee; give the Employee role read on it
		if not frappe.db.exists("DocType", "Call Log"):
			self.skipTest("no Call Log")
		frappe.permissions.setup_custom_perms("Call Log")
		row = {"parent": "Call Log", "role": "Employee", "permlevel": 0, "if_owner": 0}
		if not frappe.db.exists("Custom DocPerm", row):
			frappe.permissions.add_permission("Call Log", "Employee", 0)
		frappe.db.set_value("Custom DocPerm", frappe.db.get_value("Custom DocPerm", row), "read", 1)
		frappe.clear_cache(doctype="Call Log")
		# governed by its rule row: not listed
		rule = settings.rule_for("Call Log")
		if rule:
			self.assertNotIn("Call Log", {row["doctype"] for row in audit.ungoverned_employee_doctypes()})
			frappe.db.delete("Employee Access Rule", {"parent": SETTINGS, "ref_doctype": "Call Log"})
			settings.clear_cache()
		found = {row["doctype"]: row for row in audit.ungoverned_employee_doctypes()}
		self.assertIn("Call Log", found)
		self.assertIn("call_received_by", found["Call Log"]["fields"])
		self.assertIn("Employee", found["Call Log"]["roles"])
		# governed doctypes and Employee itself never appear
		for doctype in (
			"Employee",
			"Attendance",
			"Leave Application",
			"Salary Slip",
			"Employee Profile Request",
		):
			self.assertNotIn(doctype, found)

	def test_audit_capture_system_manager_only(self):
		hr_manager = ts._user("hrmanager", ["Employee", "HR Manager"])
		self._as(hr_manager)
		with self.assertRaises(frappe.PermissionError):
			audit.capture()
		self._as("Administrator")
		sysman = ts._user("sysman", ["System Manager"])
		self._as(sysman)
		self.assertIn("custom_docperms", audit.capture())
		self._as("Administrator")
		self.assertIn(audit.capture, frappe.whitelisted)
