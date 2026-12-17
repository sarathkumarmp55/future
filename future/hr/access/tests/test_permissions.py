"""Employee Access: the "*" permission dispatcher (future.hr.access.permissions) as each user sees it
through frappe.get_list / frappe.has_permission. The test users' User Permissions are removed (they are
ANDed with the hooks; Task 4 removes them for real), so what is narrowed here is narrowed by the hooks."""

from unittest.mock import patch

import frappe
from frappe.client import validate_link_and_fetch
from frappe.desk.search import search_link
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, nowdate
from werkzeug.datastructures import Headers

from future.hr import salary_privacy
from future.hr.access import employee_search, permissions, settings
from future.hr.access.tests import test_scope as ts
from future.mobile.connect.context import clear_settings_cache
from future.mobile.tests import seed

SETTINGS = "Future HR Settings"
QC_PATH = "future.hr.access.permissions.query_conditions"
HP_PATH = "future.hr.access.permissions.has_permission"


def _insert(doctype, **fields):
	"""A raw row (no validation): the hooks only read the employee and approver fields."""
	doc = frappe.get_doc({"doctype": doctype, "name": f"TACC-{frappe.generate_hash(length=10)}", **fields})
	doc.db_insert()
	return frappe.get_doc(doctype, doc.name)


class TestAccessPermissions(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		seed.run()
		frappe.db.commit()

	def setUp(self):
		frappe.set_user("Administrator")
		self.addCleanup(self._rollback)
		if not frappe.db.exists("Employee Access Rule", {"parent": SETTINGS}):
			settings.seed_defaults()
		self.manager = ts._user("manager", ["Employee", "Leave Approver"])
		self.plain = ts._user("plain", ["Employee"])
		self.approver = ts._user("approver", ["Employee", "Leave Approver"])
		self.users = (self.manager, self.plain, self.approver)

		self.manager_emp = ts._emp("Manager", user_id=self.manager)
		hod_dept = ts._dept("Access P", hod=self.manager_emp)
		child_dept = ts._dept("Access C", parent=hod_dept)
		other = ts._dept("Access S")
		self.plain_emp = ts._emp("Plain", user_id=self.plain, reports_to=self.manager_emp, department=other)
		self.approver_emp = ts._emp("Approver", user_id=self.approver, department=other)
		self.dept_emp = ts._emp("InChild", department=child_dept)
		self.assigned_emp = ts._emp("Assigned", leave_approver=self.manager, department=other)
		self.outsider = ts._emp("Outsider", department=other)
		self.outsider2 = ts._emp("Outsider2", department=other)
		self.team = (self.plain_emp, self.dept_emp, self.assigned_emp)
		# the self User Permissions ERPNext made for the users above are ANDed with the hooks
		frappe.db.delete("User Permission", {"user": ("in", self.users)})
		for user in self.users:
			frappe.cache.hdel("user_permissions", user)
			frappe.clear_cache(user=user)

		self.attendance = {
			emp: _insert(
				"Attendance",
				employee=emp,
				attendance_date=nowdate(),
				status="Present",
				company=seed.COMPANY,
				docstatus=1,
			).name
			for emp in (self.manager_emp, self.approver_emp, self.outsider, *self.team)
		}
		self.leave = {
			emp: self._leave(emp, approver=None).name
			for emp in (self.manager_emp, self.plain_emp, self.dept_emp, self.outsider)
		}
		settings.clear_cache()

	def _rollback(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()
		settings.clear_cache()
		clear_settings_cache()

	def _enable(self, on=1):
		frappe.db.set_single_value(SETTINGS, "employee_access_enabled", on)
		settings.clear_cache()

	def _leave(self, employee, approver):
		return _insert(
			"Leave Application",
			employee=employee,
			leave_type="Annual Leave",
			from_date=add_days(nowdate(), 10),
			to_date=add_days(nowdate(), 10),
			status="Open",
			leave_approver=approver,
			company=seed.COMPANY,
			docstatus=0,
		)

	def _list(self, doctype, user, **kwargs):
		return set(frappe.get_list(doctype, user=user, pluck="name", limit=0, **kwargs))

	def _can(self, doctype, name, ptype, user):
		doc = frappe.get_doc(doctype, name) if isinstance(name, str) else name
		return frappe.has_permission(doctype, ptype, doc=doc, user=user)

	def test_own_only_by_default_for_attendance_and_leave(self):
		self._enable(1)
		self.assertEqual(self._list("Attendance", self.plain), {self.attendance[self.plain_emp]})
		self.assertEqual(self._list("Leave Application", self.plain), {self.leave[self.plain_emp]})
		self.assertTrue(self._can("Attendance", self.attendance[self.plain_emp], "read", self.plain))
		self.assertFalse(self._can("Attendance", self.attendance[self.outsider], "read", self.plain))
		self.assertFalse(self._can("Leave Application", self.leave[self.manager_emp], "read", self.plain))
		# own leave: the rule allows write (the role's DocPerm too); never another's
		self.assertTrue(self._can("Leave Application", self.leave[self.plain_emp], "write", self.plain))
		self.assertFalse(self._can("Leave Application", self.leave[self.outsider], "write", self.plain))

	def test_team_read_for_rm_hod_leave_approver(self):
		self._enable(1)
		expected = {self.attendance[emp] for emp in (self.manager_emp, *self.team)}
		self.assertEqual(self._list("Attendance", self.manager), expected)
		for emp in self.team:  # reportee (RM), HOD subtree, leave approver of
			self.assertTrue(self._can("Attendance", self.attendance[emp], "read", self.manager), emp)
			self.assertTrue(self._can("Attendance", self.attendance[emp], "print", self.manager), emp)
		self.assertFalse(self._can("Attendance", self.attendance[self.outsider], "read", self.manager))
		self.assertEqual(
			self._list("Leave Application", self.manager),
			{self.leave[emp] for emp in (self.manager_emp, self.plain_emp, self.dept_emp)},
		)

	def test_team_cannot_write_submit_cancel_delete(self):
		request = _insert(
			"Attendance Request",
			employee=self.plain_emp,
			from_date=nowdate(),
			to_date=nowdate(),
			reason="On Duty",
			company=seed.COMPANY,
			docstatus=0,
		)
		team_leave = self.leave[self.plain_emp]
		# switched off (and no User Permissions): the role's DocPerms alone let the RM write and delete
		self._enable(0)
		self.assertTrue(self._can("Attendance Request", request, "write", self.manager))
		self.assertTrue(self._can("Leave Application", team_leave, "cancel", self.manager))
		self._enable(1)
		self.assertTrue(self._can("Attendance Request", request, "read", self.manager))
		for ptype in ("write", "submit", "cancel", "delete", "amend"):
			self.assertFalse(self._can("Attendance Request", request, ptype, self.manager), ptype)
			self.assertFalse(self._can("Leave Application", team_leave, ptype, self.manager), ptype)
		# the team reads, prints and emails only: no report / export rights on a member's document
		team_doc = request
		for ptype in ("report", "export"):
			self.assertFalse(permissions.has_permission(team_doc, ptype, user=self.manager), ptype)
			self.assertTrue(permissions.has_permission(team_doc, ptype, user=self.plain), ptype)
		# the owner still may, where the rule allows
		self.assertTrue(self._can("Attendance Request", request, "write", self.plain))

	def test_unlisted_employee_doctype_defaults_to_own(self):
		self.assertIsNone(settings.rule_for("Employee Promotion"))
		promotions = {
			emp: _insert(
				"Employee Promotion",
				employee=emp,
				promotion_date=nowdate(),
				company=seed.COMPANY,
				docstatus=1,
			).name
			for emp in (self.plain_emp, self.manager_emp, self.outsider)
		}
		self._enable(0)
		self.assertTrue(set(promotions.values()) <= self._list("Employee Promotion", self.plain))
		self._enable(1)
		self.assertEqual(self._list("Employee Promotion", self.plain), {promotions[self.plain_emp]})
		# no team read on an unlisted doctype, even for the reportee's manager
		self.assertEqual(self._list("Employee Promotion", self.manager), {promotions[self.manager_emp]})
		self.assertFalse(self._can("Employee Promotion", promotions[self.plain_emp], "read", self.manager))
		# read-own only (PF-2): no create / write / submit even on one's own
		own = frappe.get_doc("Employee Promotion", promotions[self.plain_emp])
		self.assertTrue(permissions.has_permission(own, "read", user=self.plain))
		for ptype in ("write", "create", "submit", "cancel", "delete"):
			self.assertFalse(permissions.has_permission(own, ptype, user=self.plain), ptype)
		# handled elsewhere, ungoverned and child doctypes are left to their own rules
		for doctype in ("Salary Slip", "Goal", "Resignation", "Tenure Review", "Performance Appraisal"):
			self.assertEqual(permissions.query_conditions(self.plain, doctype=doctype), "", doctype)
			doc = frappe.new_doc(doctype)
			doc.employee = self.outsider
			self.assertIs(permissions.has_permission(doc, "read", user=self.plain), True, doctype)
		for doctype in ("Company", "HR Policy", "Holiday", "Training Event Employee"):
			self.assertEqual(permissions.query_conditions(self.plain, doctype=doctype), "", doctype)

	def test_leave_approver_keeps_approval_only_on_own_queue(self):
		self._enable(1)
		queued = self._leave(self.outsider, approver=self.approver).name
		elsewhere = self._leave(self.outsider2, approver=self.manager).name
		visible = self._list("Leave Application", self.approver)
		self.assertIn(queued, visible)
		self.assertNotIn(elsewhere, visible)
		self.assertNotIn(self.leave[self.outsider], visible)  # the same employee's leave, not routed to them
		for ptype in ("read", "write", "submit"):
			self.assertTrue(self._can("Leave Application", queued, ptype, self.approver), ptype)
		# the approver prints and emails the leave too, but gets no report / export rights on it
		queued_doc = frappe.get_doc("Leave Application", queued)
		for ptype in ("print", "email"):
			self.assertTrue(permissions.has_permission(queued_doc, ptype, user=self.approver), ptype)
		for ptype in ("report", "export"):
			self.assertFalse(permissions.has_permission(queued_doc, ptype, user=self.approver), ptype)
		for ptype in ("cancel", "delete"):
			self.assertFalse(self._can("Leave Application", queued, ptype, self.approver), ptype)
		self.assertFalse(self._can("Leave Application", elsewhere, "read", self.approver))
		# switched off the same approver could cancel and delete (Leave Approver DocPerm)
		self._enable(0)
		self.assertTrue(self._can("Leave Application", queued, "cancel", self.approver))
		self._enable(1)

		# Connect: an approval-chain request routed to a restricted approver stays listed to them
		for doctype in ("Attendance Request", "Compensatory Leave Request"):
			self.assertTrue(frappe.get_meta(doctype).has_field("custom_current_approver"), doctype)
		routed = _insert(
			"Attendance Request",
			employee=self.outsider,
			from_date=nowdate(),
			to_date=nowdate(),
			reason="On Duty",
			company=seed.COMPANY,
			custom_current_approver=self.approver,
			docstatus=0,
		).name
		self.assertEqual(
			self._list(
				"Attendance Request",
				self.approver,
				filters={"docstatus": 0, "custom_current_approver": self.approver},
			),
			{routed},
		)
		self.assertTrue(self._can("Attendance Request", routed, "write", self.approver))
		self.assertFalse(self._can("Attendance Request", routed, "cancel", self.approver))
		# the hook lets the approver submit; the Employee role's DocPerm decides (it has no submit)
		routed_doc = frappe.get_doc("Attendance Request", routed)
		self.assertTrue(permissions.has_permission(routed_doc, "submit", user=self.approver))
		self.assertFalse(permissions.has_permission(routed_doc, "delete", user=self.approver))

	def test_checkin_create_follows_mobile_punching_setting(self):
		self._enable(1)
		own = frappe.get_doc({"doctype": "Employee Checkin", "employee": self.plain_emp, "log_type": "IN"})
		team = frappe.get_doc({"doctype": "Employee Checkin", "employee": self.plain_emp, "log_type": "IN"})
		frappe.db.set_single_value("HR Settings", "allow_employee_checkin_from_mobile_app", 0)
		self.assertFalse(self._can("Employee Checkin", own, "create", self.plain))
		frappe.db.set_single_value("HR Settings", "allow_employee_checkin_from_mobile_app", 1)
		# read once per request: still off until the request cache is cleared
		self.assertFalse(permissions.has_permission(own, "create", user=self.plain))
		settings.clear_cache()
		with patch.object(frappe.db, "get_single_value", wraps=frappe.db.get_single_value) as read:
			self.assertTrue(self._can("Employee Checkin", own, "create", self.plain))
			self.assertTrue(permissions.has_permission(own, "create", user=self.plain))
		punching = [c for c in read.call_args_list if "allow_employee_checkin_from_mobile_app" in c.args]
		self.assertEqual(len(punching), 1)
		# never for a team member, whatever the setting
		self.assertFalse(self._can("Employee Checkin", team, "create", self.manager))

	def test_restricted_user_cannot_share(self):
		own = self.attendance[self.plain_emp]
		self._enable(0)
		self.assertTrue(self._can("Attendance", own, "share", self.plain))
		self._enable(1)
		self.assertTrue(self._can("Attendance", own, "read", self.plain))
		self.assertFalse(self._can("Attendance", own, "share", self.plain))

	def test_employee_record_own_only_no_team(self):
		self._enable(1)
		self.assertEqual(self._list("Employee", self.manager), {self.manager_emp})
		self.assertEqual(self._list("Employee", self.plain), {self.plain_emp})
		self.assertTrue(self._can("Employee", self.manager_emp, "read", self.manager))
		for emp in self.team:  # the team uses the My Team report, not the Employee form (§14)
			self.assertFalse(self._can("Employee", emp, "read", self.manager), emp)
		own = frappe.get_doc("Employee", self.plain_emp)
		self.assertTrue(permissions.has_permission(own, "write", user=self.plain))  # field limits: Task 5
		self.assertFalse(permissions.has_permission(own, "create", user=self.plain))
		self.assertFalse(permissions.has_permission(own, "delete", user=self.plain))

	def test_holiday_list_only_assigned(self):
		def holiday_list(label):
			return _insert(
				"Holiday List",
				holiday_list_name=f"TACC {label} {frappe.generate_hash(length=6)}",
				from_date=f"{frappe.utils.getdate().year}-01-01",
				to_date=f"{frappe.utils.getdate().year}-12-31",
			).name

		assigned, legacy, team_list, unrelated = (
			holiday_list(label) for label in ("assigned", "legacy", "team", "unrelated")
		)
		_insert(
			"Holiday List Assignment",
			applicable_for="Employee",
			assigned_to=self.plain_emp,
			holiday_list=assigned,
			from_date=add_days(nowdate(), -30),
			docstatus=1,
		)
		frappe.db.set_value("Employee", self.plain_emp, "holiday_list", legacy)
		frappe.db.set_value("Employee", self.dept_emp, "holiday_list", team_list)
		company_default = frappe.db.get_value("Company", seed.COMPANY, "default_holiday_list")
		for user in (self.plain, self.manager):
			frappe.get_doc("User", user).add_roles("Employee Self Service")  # Holiday List read
		self._enable(1)

		ours = {assigned, legacy, team_list, unrelated}
		mine = self._list("Holiday List", self.plain)
		self.assertEqual(mine & ours, {assigned, legacy})
		if company_default:
			self.assertIn(company_default, mine)
		self.assertTrue(self._can("Holiday List", assigned, "read", self.plain))
		self.assertFalse(self._can("Holiday List", unrelated, "read", self.plain))
		self.assertFalse(self._can("Holiday List", team_list, "read", self.plain))
		# the manager reads the team's lists too (team_read on the Holiday List rule)
		self.assertEqual(self._list("Holiday List", self.manager) & ours, {assigned, legacy, team_list})
		self.assertTrue(self._can("Holiday List", team_list, "read", self.manager))
		# reading only: nobody restricted edits a holiday list
		doc = frappe.get_doc("Holiday List", assigned)
		self.assertFalse(permissions.has_permission(doc, "write", user=self.plain))

	def test_switch_off_identical_behaviour(self):
		self._enable(0)
		for user in (*self.users, "Administrator", "Guest"):
			for doctype in (
				"Attendance",
				"Leave Application",
				"Employee",
				"Employee Promotion",
				"Holiday List",
			):
				self.assertEqual(permissions.query_conditions(user, doctype=doctype), "", (user, doctype))
		doc = frappe.get_doc("Attendance", self.attendance[self.outsider])
		for ptype in ("read", "write", "create", "submit", "cancel", "delete", "share", "amend", "print"):
			self.assertIs(permissions.has_permission(doc, ptype, user=self.plain), True, ptype)
		self.assertTrue(set(self.attendance.values()) <= self._list("Attendance", self.plain))
		# on, unrestricted users are untouched too
		self._enable(1)
		frappe.get_doc("User", self.plain).add_roles("HR User")
		self.assertEqual(permissions.query_conditions(self.plain, doctype="Attendance"), "")
		self.assertIs(permissions.has_permission(doc, "share", user=self.plain), True)
		self.assertEqual(permissions.query_conditions("Administrator", doctype="Attendance"), "")

	def test_unsaved_doc_without_employee_does_not_crash(self):
		self._enable(1)
		for doctype in ("Leave Application", "Employee Promotion", "Employee", "Holiday List", "Attendance"):
			doc = frappe.new_doc(doctype)
			for ptype in ("read", "create", "write", "submit", "print", None):
				self.assertIsInstance(permissions.has_permission(doc, ptype, user=self.plain), bool)
		# nothing to leak on a blank new form; what it may become is checked when the employee is set
		self.assertTrue(
			permissions.has_permission(frappe.new_doc("Leave Application"), "create", user=self.plain)
		)
		self.assertFalse(
			permissions.has_permission(frappe.new_doc("Employee Promotion"), "create", user=self.plain)
		)
		self.assertFalse(permissions.has_permission(frappe.new_doc("Employee"), "create", user=self.plain))

	def test_salary_privacy_star_hook_still_runs(self):
		hooks = frappe.get_hooks("permission_query_conditions")["*"]
		self.assertEqual(hooks, ["future.hr.salary_privacy.query_conditions", QC_PATH])
		hooks = frappe.get_hooks("has_permission")["*"]
		self.assertEqual(hooks, ["future.hr.salary_privacy.has_permission", HP_PATH])
		self._enable(1)
		own = self.attendance[self.plain_emp]
		with patch.object(salary_privacy, "has_permission", return_value=False) as privacy:
			self.assertFalse(self._can("Attendance", own, "read", self.plain))
			self.assertTrue(privacy.called)
		with patch.object(salary_privacy, "query_conditions", return_value="1=0") as privacy:
			self.assertEqual(self._list("Attendance", self.plain), set())
			self.assertTrue(privacy.called)
		self.assertEqual(self._list("Attendance", self.plain), {own})

	def test_non_hr_doctypes_not_governed(self):
		self._enable(1)
		self.assertTrue(settings.is_restricted(self.plain))
		for doctype in ("Sales Person", "Instructor"):
			if not frappe.db.exists("DocType", doctype):
				continue
			self.assertIsNone(settings.rule_for(doctype), doctype)
			self.assertEqual(frappe.get_meta(doctype).get_field("employee").options, "Employee", doctype)
			self.assertEqual(permissions.query_conditions(self.plain, doctype=doctype), "", doctype)
			doc = frappe.new_doc(doctype)
			doc.employee = self.outsider
			for ptype in ("read", "write", "create", "share"):
				self.assertIs(permissions.has_permission(doc, ptype, user=self.plain), True, (doctype, ptype))

	def _picker_request(self, cmd, **form):
		"""A Desk link-field call for Lead.custom_employee_id, as frappe's link control sends it."""
		request = frappe._dict(path=f"/api/method/{cmd}", headers=Headers(), host=None, method="POST")
		form_dict = frappe._dict(
			{
				"cmd": cmd,
				"doctype": "Employee",
				"reference_doctype": "Lead",
				"link_fieldname": "custom_employee_id",
				"ignore_user_permissions": 1,
				**form,
			}
		)
		return patch.multiple(frappe.local, request=request, form_dict=form_dict, create=True)

	def test_employee_picker_with_ignore_user_permissions_still_searches(self):
		field = frappe.get_meta("Lead").get_field("custom_employee_id")
		self.assertEqual((field.options, field.ignore_user_permissions), ("Employee", 1))
		self._enable(1)
		colleague = self.outsider
		args = {
			"reference_doctype": "Lead",
			"ignore_user_permissions": 1,
			"link_fieldname": "custom_employee_id",
		}
		frappe.set_user(self.plain)
		with self._picker_request("frappe.desk.search.search_link", txt=colleague):
			found = [row["value"] for row in search_link("Employee", colleague, **args)]
		self.assertIn(colleague, found)
		with self._picker_request("frappe.client.validate_link_and_fetch", docname=colleague):
			self.assertEqual(validate_link_and_fetch("Employee", colleague, **args).get("name"), colleague)

		# outside the picker the colleague stays hidden, and the form still cannot be opened
		self.assertEqual(self._list("Employee", self.plain), {self.plain_emp})
		frappe.set_user("Administrator")
		self.assertFalse(self._can("Employee", colleague, "read", self.plain))
		# the carve-out is only the plain picker: fetching fields, another search field or filters is not
		frappe.set_user(self.plain)
		for extra in (
			{"fields_to_fetch": '["cell_number"]'},
			{"searchfield": "cell_number"},
			{"filters": '{"gender": "Male"}'},
		):
			with self._picker_request("frappe.client.validate_link_and_fetch", docname=colleague, **extra):
				self.assertNotEqual(permissions.query_conditions(self.plain, doctype="Employee"), "", extra)
		with self._picker_request(
			"frappe.desk.search.search_link", reference_doctype="Lead", link_fieldname="lead_owner"
		):
			self.assertNotEqual(permissions.query_conditions(self.plain, doctype="Employee"), "")
		frappe.set_user("Administrator")

	def _picker_conditions(self, **form):
		with self._picker_request("frappe.desk.search.search_link", txt="", **form):
			return permissions.query_conditions(self.plain, doctype="Employee")

	def test_picker_with_custom_query_stays_narrowed(self):
		from frappe.client import get_list
		from frappe.desk.search import search_widget

		self._enable(1)
		frappe.set_user(self.plain)
		args = {
			"reference_doctype": "Lead",
			"ignore_user_permissions": 1,
			"link_fieldname": "custom_employee_id",
		}
		with self._picker_request("frappe.desk.search.search_link", query="frappe.client.get_list"):
			# search_widget runs a client-chosen whitelisted query with the ignore flag set: own-only stays
			try:
				rows = search_widget(
					"Employee",
					'["name", "date_of_birth"]',
					query="frappe.client.get_list",
					as_dict=True,
					**args,
				)
			except (frappe.PermissionError, frappe.FrappeTypeError):
				rows = []
			names = {row.get("name") if isinstance(row, dict) else row[0] for row in rows or []}
			self.assertTrue(names <= {self.plain_emp}, names)
			# what that query would run, inside the flag search_widget sets around it
			frappe.flags.ignore_user_permissions_for_doctype = "Employee"
			try:
				self.assertNotEqual(permissions.query_conditions(self.plain, doctype="Employee"), "")
				rows = get_list("Employee", fields=["name", "date_of_birth"], limit_page_length=0)
			finally:
				frappe.flags.ignore_user_permissions_for_doctype = None
		self.assertEqual({row["name"] for row in rows}, {self.plain_emp})
		frappe.set_user("Administrator")

	def test_picker_needs_short_page_and_name_only_search_fields(self):
		self._enable(1)
		self.assertEqual(self._picker_conditions(page_length=10), "")
		self.assertEqual(self._picker_conditions(), "")  # search_link's own default page, 10
		for page_length in (0, 51, 500, -1):
			self.assertNotEqual(self._picker_conditions(page_length=page_length), "", page_length)
		meta = frappe.get_meta("Employee")
		with patch.object(meta, "search_fields", "employee_name, cell_number"):
			self.assertNotEqual(self._picker_conditions(page_length=10), "")
		with patch.object(meta, "search_fields", ""):
			self.assertEqual(self._picker_conditions(page_length=10), "")

	def _employee_query(self, filters, searchfield="name", **kwargs):
		return employee_search.employee_query(
			"Employee",
			"",
			searchfield,
			0,
			50,
			filters,
			reference_doctype="Lead",
			ignore_user_permissions=1,
			**kwargs,
		)

	def test_employee_query_refuses_hidden_field_filters(self):
		self._enable(1)
		frappe.set_user(self.plain)
		hidden = (
			{"ctc": [">", 100]},
			{"date_of_birth": "1990-01-01"},
			[["Employee", "bank_ac_no", "like", "1%"]],
			[["ctc", ">", 0]],
			[{"cell_number": "123"}],
			"not json",
		)
		for filters in hidden:
			with self.assertRaises(frappe.PermissionError, msg=str(filters)):
				self._employee_query(filters)
		# the same through the search entry points, whatever doctype the search names
		with self.assertRaises(frappe.PermissionError):
			employee_search.search_link(
				"Customer", "", query=employee_search.ERPNEXT_EMPLOYEE_QUERY, filters={"ctc": [">", 0]}
			)
		with self.assertRaises(frappe.PermissionError):
			employee_search.search_widget(
				"Employee", "", query=employee_search.ERPNEXT_EMPLOYEE_QUERY, filters=[["ctc", ">", 0]]
			)
		with self.assertRaises(frappe.PermissionError):
			employee_search.validate_link_and_fetch(
				"Employee", self.outsider, query=employee_search.ERPNEXT_EMPLOYEE_QUERY, filters={"ctc": 0}
			)
		with self.assertRaises(frappe.PermissionError):
			employee_search.payroll_employee_query(
				"Employee", "", "name", 0, 20, {"payroll_frequency": "Monthly"}
			)
		# the safe fields still search
		self.assertIsInstance(
			self._employee_query({"status": "Active", "company": seed.COMPANY}), list | tuple
		)
		self.assertIsInstance(self._employee_query([["Employee", "department", "is", "set"]]), list | tuple)
		frappe.set_user("Administrator")
		# the overrides are registered
		overrides = frappe.get_hooks("override_whitelisted_methods")
		for original, ours in (
			(employee_search.ERPNEXT_EMPLOYEE_QUERY, "employee_query"),
			(employee_search.PAYROLL_EMPLOYEE_QUERY, "payroll_employee_query"),
			("frappe.desk.search.search_link", "search_link"),
			("frappe.desk.search.search_widget", "search_widget"),
			("frappe.client.validate_link_and_fetch", "validate_link_and_fetch"),
		):
			self.assertEqual(overrides[original][-1], f"future.hr.access.employee_search.{ours}")

	def test_employee_query_unchanged_when_off(self):
		from erpnext.controllers.queries import employee_query as original

		filters = {"ctc": [">", -1]}

		def both(user):
			frappe.set_user(user)
			try:
				ours = self._employee_query(filters)
				theirs = original(
					"Employee",
					"",
					"name",
					0,
					50,
					filters,
					reference_doctype="Lead",
					ignore_user_permissions=1,
				)
			finally:
				frappe.set_user("Administrator")
			return ours, theirs

		self._enable(0)
		# the wrappers take what the request handler passes (frappe.call with the whole form_dict)
		handler_args = {
			"cmd": "frappe.desk.search.search_link",
			"doctype": "Employee",
			"txt": "",
			"page_length": 5,
		}
		self.assertTrue(frappe.call(employee_search.search_link, **handler_args))
		with self._picker_request("frappe.client.validate_link_and_fetch"):
			found = frappe.call(
				employee_search.validate_link_and_fetch,
				cmd="frappe.client.validate_link_and_fetch",
				doctype="Employee",
				docname=self.outsider,
				page_length=10,
			)
		self.assertEqual(found.get("name"), self.outsider)
		ours, theirs = both(self.plain)
		self.assertEqual(list(ours), list(theirs))
		self.assertTrue(ours)
		# on, an unrestricted user is untouched too
		self._enable(1)
		frappe.get_doc("User", self.manager).add_roles("HR User")
		ours, theirs = both(self.manager)
		self.assertEqual(list(ours), list(theirs))
		self.assertTrue(ours)

	def test_employee_query_refuses_hidden_searchfield(self):
		year = str(frappe.utils.getdate().year - 30)
		self._enable(1)
		frappe.set_user(self.plain)
		try:
			for searchfield in ("date_of_birth", "ctc", "bank_ac_no", "`tabEmployee`.date_of_birth"):
				with self.assertRaises(frappe.PermissionError, msg=searchfield):
					employee_search.employee_query(
						"Employee",
						year,
						searchfield,
						0,
						50,
						{"name": self.outsider},
						reference_doctype="Lead",
						ignore_user_permissions=1,
					)
			with self.assertRaises(frappe.PermissionError):
				employee_search.search_link(
					"Employee",
					year,
					query=employee_search.ERPNEXT_EMPLOYEE_QUERY,
					searchfield="date_of_birth",
					reference_doctype="Lead",
					ignore_user_permissions=1,
				)
			for entry in (employee_search.search_link, employee_search.search_widget):  # no query too
				with self.assertRaises(frappe.PermissionError):
					entry("Employee", year, searchfield="date_of_birth")
			with self.assertRaises(frappe.PermissionError):
				employee_search.validate_link_and_fetch(
					"Employee", self.outsider, searchfield="date_of_birth"
				)
			with self.assertRaises(frappe.PermissionError):
				employee_search.payroll_employee_query("Employee", year, "date_of_birth", 0, 20, {})
		finally:
			frappe.set_user("Administrator")

	def test_employee_query_name_searchfield_still_works(self):
		self._enable(1)
		frappe.set_user(self.plain)
		try:
			for searchfield in ("name", "employee_name"):
				rows = self._employee_query({"status": "Active"}, searchfield=searchfield)
				self.assertIsInstance(rows, list | tuple, searchfield)
			# blank searchfields, as frappe sends them, pass the guard (search_widget then uses name)
			for searchfield in ("", None, "null", "undefined", " "):
				employee_search.guard_searchfield(searchfield)
			rows = employee_search.employee_query(
				"Employee",
				self.outsider,
				"name",
				0,
				50,
				{},
				reference_doctype="Lead",
				ignore_user_permissions=1,
			)
			self.assertIn(self.outsider, [row[0] for row in rows])
		finally:
			frappe.set_user("Administrator")

	def test_employee_search_refused_when_title_field_widened(self):
		"""frappe adds Employee's title_field to the search's LIKE and shows it as the label: any title field
		but employee_name would let a restricted user probe or read it (deferred from Task 2)."""
		self._enable(1)
		meta = frappe.get_meta("Employee")
		with patch.object(meta, "title_field", "date_of_birth"):
			self.assertNotEqual(self._picker_conditions(page_length=10), "")
			frappe.set_user(self.plain)
			try:
				with self.assertRaises(frappe.PermissionError):
					employee_search.guard_searchfield("name")
				with self.assertRaises(frappe.PermissionError):
					self._employee_query({})
				with self.assertRaises(frappe.PermissionError):
					employee_search.search_link("Employee", "19")
			finally:
				frappe.set_user("Administrator")
		for title_field in ("employee_name", "", None):
			with patch.object(meta, "title_field", title_field):
				self.assertEqual(self._picker_conditions(page_length=10), "", title_field)
				frappe.set_user(self.plain)
				try:
					employee_search.guard_searchfield("name")
				finally:
					frappe.set_user("Administrator")
		# switched off, or unrestricted: unchanged
		self._enable(0)
		with patch.object(meta, "title_field", "date_of_birth"):
			frappe.set_user(self.plain)
			try:
				employee_search.guard_searchfield("name")
			finally:
				frappe.set_user("Administrator")

	def test_employee_query_refused_when_search_fields_widened(self):
		self._enable(1)
		meta = frappe.get_meta("Employee")
		frappe.set_user(self.plain)
		try:
			with patch.object(meta, "search_fields", "employee_name, date_of_birth"):
				with self.assertRaises(frappe.PermissionError):
					self._employee_query({})
				with self.assertRaises(frappe.PermissionError):
					employee_search.search_link("Employee", "19")
			with patch.object(meta, "search_fields", ""):
				self.assertIsInstance(self._employee_query({}), list | tuple)
		finally:
			frappe.set_user("Administrator")

	def test_employee_query_searchfield_unchanged_when_off(self):
		from erpnext.controllers.queries import employee_query as original

		args = ("Employee", "19", "date_of_birth", 0, 50, {"name": self.outsider})
		kwargs = {"reference_doctype": "Lead", "ignore_user_permissions": 1}
		meta = frappe.get_meta("Employee")
		for on, user in ((0, self.plain), (1, self.hr_user())):
			self._enable(on)
			frappe.set_user(user)
			try:
				with patch.object(meta, "search_fields", "employee_name, date_of_birth"):
					self.assertEqual(
						list(employee_search.employee_query(*args, **kwargs)), list(original(*args, **kwargs))
					)
			finally:
				frappe.set_user("Administrator")

	def hr_user(self):
		frappe.get_doc("User", self.manager).add_roles("HR User")
		return self.manager
