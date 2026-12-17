"""Employee Access: Future HR Settings' "Switch to scope rules" / "Restore User Permissions"
(future.hr.access.switch) and new hires while the switch is on. Unlike the other access tests, the self
User Permissions ERPNext makes are kept here: removing and recreating them is what is tested. Every
change is rolled back."""

import frappe
from frappe.core.doctype.custom_docperm.custom_docperm import update_custom_docperm
from frappe.tests import IntegrationTestCase
from frappe.utils import nowdate

from future.hr import salary_privacy
from future.hr.access import seed, settings, switch
from future.hr.access.tests import test_scope as ts
from future.hr.access.tests.test_permissions import _insert
from future.mobile.connect.context import clear_settings_cache
from future.mobile.tests import seed as test_seed

SETTINGS = "Future HR Settings"


class TestAccessSwitch(IntegrationTestCase):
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
		self.manager = ts._user("manager", ["Employee", "Leave Approver"])
		self.plain = ts._user("plain", ["Employee"])
		self.hr = ts._user("hr", ["Employee", "HR User"])
		self.hr_manager = ts._user("hrmanager", ["Employee", "HR Manager"])
		# ERPNext gives each of them an Employee and a Company User Permission (create_user_permission = 1)
		self.manager_emp = ts._emp("Manager", user_id=self.manager)
		# in the manager's team as leave approver: not below the manager in the reports_to tree, which the
		# Employee User Permission already opens (Employee is a nested set; ERPNext's has hide_descendants 0)
		self.plain_emp = ts._emp("Plain", user_id=self.plain, leave_approver=self.manager)
		self.hr_emp = ts._emp("Hr", user_id=self.hr)
		self.attendance = {
			emp: _insert(
				"Attendance",
				employee=emp,
				attendance_date=nowdate(),
				status="Present",
				company=test_seed.COMPANY,
				docstatus=1,
			).name
			for emp in (self.manager_emp, self.plain_emp)
		}
		settings.clear_cache()

	def _rollback(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()
		frappe.flags.pop(switch.SEEDING_FLAG, None)
		frappe.clear_cache()  # DocPerms, the user_permissions cache
		frappe.clear_cache(doctype=salary_privacy.SETTINGS)
		salary_privacy.clear_memo()
		settings.clear_cache()
		clear_settings_cache()

	def _enable(self, on=1):
		frappe.db.set_single_value(SETTINGS, "employee_access_enabled", on)
		settings.clear_cache()

	def _as(self, user):
		frappe.set_user(user)
		settings.clear_cache()

	def _self_perms(self, user):
		"""{(allow, for_value)} of the user's User Permissions."""
		return {
			(row.allow, row.for_value)
			for row in frappe.get_all(
				"User Permission", filters={"user": user}, fields=["allow", "for_value"]
			)
		}

	def _both(self, emp):
		return {("Employee", emp), ("Company", test_seed.COMPANY)}

	def _flag(self, emp):
		return frappe.db.get_value("Employee", emp, "create_user_permission")

	def _state(self):
		return (
			frappe.db.count("User Permission"),
			frappe.db.count("Custom DocPerm"),
			frappe.db.count("Custom Role"),
			frappe.db.count("Comment", {"reference_doctype": SETTINGS}),
			frappe.db.count("Employee", {"create_user_permission": 0}),
			frappe.db.get_single_value(SETTINGS, switch.STATE_FIELD),
		)

	def test_dry_run_changes_nothing(self):
		self._enable(1)
		before = self._state()
		self._as(self.hr_manager)
		counts = switch.switch_to_scope(dry_run=1)
		self._as("Administrator")
		self.assertEqual(self._state(), before)
		self.assertEqual(self._self_perms(self.plain), self._both(self.plain_emp))
		# the counts include our two restricted users and their two Employee User Permissions (the
		# Company ones stay)
		self.assertGreaterEqual(counts["users"], 2)
		self.assertGreaterEqual(counts["user_permissions"], 2)
		# the dry run lists the Employee-linked doctypes the rules do not govern (ruling F-2)
		self.assertIsInstance(counts.pop("ungoverned_employee_doctypes"), list)
		# applying does what the dry run counted; afterwards there is nothing left to do
		self._as(self.hr_manager)
		self.assertEqual(switch.switch_to_scope(dry_run=0), counts)
		again = switch.switch_to_scope(dry_run=1)
		again.pop("ungoverned_employee_doctypes")
		self.assertEqual(again, {"users": 0, "user_permissions": 0})
		# restore's dry run changes nothing either
		self._as("Administrator")
		before = self._state()
		self._as(self.hr_manager)
		restore_counts = switch.restore(dry_run=1)
		self._as("Administrator")
		self.assertEqual(self._state(), before)
		self.assertEqual(restore_counts["users"], counts["users"])
		self.assertGreaterEqual(restore_counts["user_permissions"], counts["user_permissions"])

	def test_switch_removes_only_restricted_users_own_permissions(self):
		self._enable(1)
		# a User Permission HR made by hand (another value, or limited to one doctype) is not ERPNext's
		frappe.permissions.add_user_permission("Employee", self.hr_emp, self.plain, ignore_permissions=True)
		frappe.permissions.add_user_permission(
			"Company",
			test_seed.COMPANY,
			self.manager,
			applicable_for="Leave Application",
			ignore_permissions=True,
		)
		self.assertEqual(self._self_perms(self.hr), self._both(self.hr_emp))
		self._as(self.hr_manager)
		switch.switch_to_scope(dry_run=0)
		self._as("Administrator")
		# ruling F-2: only the Employee User Permission goes; the Company one stays
		self.assertEqual(
			self._self_perms(self.plain), {("Employee", self.hr_emp), ("Company", test_seed.COMPANY)}
		)
		self.assertEqual(self._self_perms(self.manager), {("Company", test_seed.COMPANY)})
		self.assertEqual(frappe.db.count("User Permission", {"user": self.manager, "allow": "Company"}), 2)
		self.assertEqual(self._flag(self.plain_emp), 0)
		self.assertEqual(self._flag(self.manager_emp), 0)
		# HR users are unrestricted: theirs stay, and so does their tick
		self.assertEqual(self._self_perms(self.hr), self._both(self.hr_emp))
		self.assertEqual(self._flag(self.hr_emp), 1)
		# the role rights are seeded and the run is recorded on the settings
		self.assertEqual(
			frappe.db.get_value(
				"Custom DocPerm",
				{"parent": "Leave Ledger Entry", "role": "Employee", "permlevel": 0},
				"report",
			),
			1,
		)
		comment = frappe.get_all(
			"Comment",
			filters={"reference_doctype": SETTINGS, "reference_name": SETTINGS},
			fields=["content"],
			order_by="creation desc",
			limit=1,
		)[0]
		self.assertIn("Switch to scope rules", comment.content)
		self.assertIn("Leave Ledger Entry: report", comment.content)
		# saving the Employee afterwards does not bring them back
		doc = frappe.get_doc("Employee", self.plain_emp)
		doc.cell_number = "0500000000"
		doc.save(ignore_permissions=True)
		self.assertEqual(
			self._self_perms(self.plain), {("Employee", self.hr_emp), ("Company", test_seed.COMPANY)}
		)

	def test_restore_recreates_employee_permission(self):
		self._enable(1)
		self._as(self.hr_manager)
		switch.switch_to_scope(dry_run=0)
		self._as("Administrator")
		self.assertEqual(self._self_perms(self.plain), {("Company", test_seed.COMPANY)})
		self._as(self.hr_manager)
		switch.restore(dry_run=0)
		self._as("Administrator")
		for user, emp in ((self.plain, self.plain_emp), (self.manager, self.manager_emp)):
			self.assertEqual(self._self_perms(user), self._both(emp))
			self.assertEqual(self._flag(emp), 1)
		# made the way ERPNext makes them: every doctype, not a default
		row = frappe.db.get_value(
			"User Permission",
			{"user": self.plain, "allow": "Employee"},
			["apply_to_all_doctypes", "is_default", "applicable_for"],
			as_dict=True,
		)
		self.assertEqual((row.apply_to_all_doctypes, row.is_default, row.applicable_for), (1, 0, None))
		comment = frappe.get_all(
			"Comment",
			filters={"reference_doctype": SETTINGS},
			fields=["content"],
			order_by="creation desc",
			limit=1,
		)[0]
		self.assertIn("Restore User Permissions", comment.content)
		self.assertIn("reverted", comment.content)
		self.assertNotIn("not reverted", comment.content)
		# restore also works once the switch is off again (the way back)
		self._as(self.hr_manager)
		switch.switch_to_scope(dry_run=0)
		self._as("Administrator")
		self._enable(0)
		self._as(self.hr_manager)
		self.assertGreaterEqual(switch.restore(dry_run=0)["users"], 2)
		self._as("Administrator")
		self.assertEqual(self._self_perms(self.plain), self._both(self.plain_emp))

	def test_new_hire_keeps_user_permission_before_switch(self):
		# baseline: switch off, ERPNext makes both
		before = ts._user("hireoff", ["Employee"])
		emp = ts._emp("HireOff", user_id=before)
		self.assertEqual(self._self_perms(before), self._both(emp))
		self.assertEqual(self._flag(emp), 1)
		# switch on but not yet switched to scope rules: User Permissions are still the mechanism
		self._enable(1)
		self.assertFalse(frappe.db.get_single_value(SETTINGS, switch.SCOPE_FLAG))
		on = ts._user("hireon", ["Employee"])
		emp = ts._emp("HireOn", user_id=on)
		self.assertEqual(self._self_perms(on), self._both(emp))
		self.assertEqual(self._flag(emp), 1)

	def test_new_employee_gets_no_user_permission_while_on(self):
		self._enable(1)
		self._as(self.hr_manager)
		switch.switch_to_scope(dry_run=0)
		self._as("Administrator")
		self.assertEqual(frappe.db.get_single_value(SETTINGS, switch.SCOPE_FLAG), 1)
		after = ts._user("hireon", ["Employee"])
		emp = ts._emp("HireOn", user_id=after)
		# create_user_permission = 0: ERPNext makes neither
		self.assertEqual(self._self_perms(after), set())
		self.assertEqual(self._flag(emp), 0)
		# the RM's team view keeps working for the new hire
		frappe.db.set_value("Employee", emp, "leave_approver", self.manager)
		new_att = _insert(
			"Attendance",
			employee=emp,
			attendance_date=nowdate(),
			status="Present",
			company=test_seed.COMPANY,
			docstatus=1,
		).name
		settings.clear_cache()
		self.assertIn(new_att, set(frappe.get_list("Attendance", user=self.manager, pluck="name", limit=0)))
		# after Restore, new hires get ERPNext's default again
		self._as(self.hr_manager)
		switch.restore(dry_run=0)
		self._as("Administrator")
		later = ts._user("hirelater", ["Employee"])
		emp = ts._emp("HireLater", user_id=later)
		self.assertEqual(self._self_perms(later), self._both(emp))

	def test_switch_refused_when_disabled_or_not_hr(self):
		self._enable(0)
		before = self._state()
		with self.assertRaisesRegex(frappe.ValidationError, "Turn on Employee Access"):
			switch.switch_to_scope(dry_run=1)
		self._enable(1)
		for user in (self.plain, self.hr):  # HR User is unrestricted but may not switch
			self._as(user)
			for call in (switch.switch_to_scope, switch.restore):
				with self.assertRaises(frappe.PermissionError):
					call(dry_run=0)
		self._as("Administrator")
		self.assertEqual(self._state(), before)
		# a new hire while the scope rules are not in effect is untouched
		self._enable(0)
		doc = frappe.get_doc({"doctype": "Employee", "create_user_permission": 1})
		switch.before_employee_insert(doc, "before_insert")
		self.assertEqual(doc.create_user_permission, 1)

	def test_team_view_appears_after_switch(self):
		self._enable(1)
		# switch on but User Permissions still there: own only (safe)
		self.assertEqual(
			set(frappe.get_list("Attendance", user=self.manager, pluck="name", limit=0)),
			{self.attendance[self.manager_emp]},
		)
		self._as(self.hr_manager)  # HR Manager, not System Manager
		switch.switch_to_scope(dry_run=0)
		self._as("Administrator")
		self.assertEqual(
			set(frappe.get_list("Attendance", user=self.manager, pluck="name", limit=0)),
			set(self.attendance.values()),
		)
		self.assertEqual(
			set(frappe.get_list("Attendance", user=self.plain, pluck="name", limit=0)),
			{self.attendance[self.plain_emp]},
		)

	def test_seeding_passes_salary_privacy_only_inside_the_switch(self):
		self._enable(1)
		salary_privacy.ensure_setup()
		frappe.db.set_single_value(salary_privacy.SETTINGS, "enabled", 1)
		frappe.clear_cache(doctype=salary_privacy.SETTINGS)
		salary_privacy.clear_memo()
		row = {"parent": "Salary Slip", "role": "Employee", "permlevel": 0, "if_owner": 0}
		frappe.permissions.setup_custom_perms("Salary Slip")  # as Administrator
		employee_row = frappe.db.get_value("Custom DocPerm", row)
		hr_row = frappe.db.get_value("Custom DocPerm", {**row, "role": "HR Manager"})
		self.assertTrue(employee_row and hr_row)
		self._as(self.hr_manager)  # not a custodian
		# outside the switch, the same edit is refused
		with self.assertRaises(frappe.PermissionError):
			update_custom_docperm(employee_row, {"report": 1})
		before = frappe.db.get_value("Custom DocPerm", employee_row, "report")
		switch.switch_to_scope(dry_run=0)
		self.assertEqual(frappe.db.get_value("Custom DocPerm", employee_row, "report"), 1)
		self.assertFalse(frappe.flags.get(switch.SEEDING_FLAG))
		# Restore's revert passes the same way (rows it added are deleted, the others put back)
		switch.restore(dry_run=0)
		self.assertEqual(frappe.db.get_value("Custom DocPerm", employee_row, "report"), before)
		self.assertFalse(frappe.flags.get(switch.SEEDING_FLAG))
		with self.assertRaises(frappe.PermissionError):
			update_custom_docperm(employee_row, {"report": 1})
		# the flag passes the Employee roles' rows only: another role's row stays guarded
		frappe.flags[switch.SEEDING_FLAG] = True
		with self.assertRaises(frappe.PermissionError):
			update_custom_docperm(hr_row, {"export": 1})

	def _scope_active(self):
		return frappe.db.get_single_value(SETTINGS, switch.SCOPE_FLAG)

	def _turn_off(self):
		doc = frappe.get_doc(SETTINGS)
		doc.employee_access_enabled = 0
		doc.save(ignore_permissions=True)

	def test_switch_off_refused_while_scope_active(self):
		self._enable(1)
		self.assertFalse(self._scope_active())
		self._as(self.hr_manager)
		switch.switch_to_scope(dry_run=0)
		self._as("Administrator")
		self.assertEqual(self._scope_active(), 1)
		with self.assertRaisesRegex(frappe.ValidationError, "Restore User Permissions"):
			self._turn_off()
		# the flag is read from the DB: a form posting it as 0 does not get past
		doc = frappe.get_doc(SETTINGS)
		doc.employee_access_enabled = 0
		doc.employee_access_scope_active = 0
		with self.assertRaisesRegex(frappe.ValidationError, "Restore User Permissions"):
			doc.save(ignore_permissions=True)
		# a dry run leaves the flag alone; other edits still save while it is set
		self._as(self.hr_manager)
		switch.restore(dry_run=1)
		self._as("Administrator")
		self.assertEqual(self._scope_active(), 1)
		frappe.get_doc(SETTINGS).save(ignore_permissions=True)

	def test_switch_off_allowed_after_restore(self):
		self._enable(1)
		self._as(self.hr_manager)
		switch.switch_to_scope(dry_run=0)
		switch.restore(dry_run=0)
		self._as("Administrator")
		self.assertEqual(self._scope_active(), 0)
		self._turn_off()
		self.assertEqual(frappe.db.get_single_value(SETTINGS, "employee_access_enabled"), 0)

	def test_restore_clears_flag_even_when_nothing_to_restore(self):
		self._enable(1)
		self._as(self.hr_manager)
		switch.switch_to_scope(dry_run=0)
		switch.restore(dry_run=0)
		self._as("Administrator")
		# stuck on, nothing left to make
		frappe.db.set_single_value(SETTINGS, switch.SCOPE_FLAG, 1)
		self._as(self.hr_manager)
		self.assertEqual(switch.restore(dry_run=1), {"users": 0, "user_permissions": 0})
		switch.restore(dry_run=0)
		self._as("Administrator")
		self.assertEqual(self._scope_active(), 0)
		self._turn_off()

	# --- ruling F-3: the switch is reversible

	def _state_value(self):
		return frappe.parse_json(frappe.db.get_single_value(SETTINGS, switch.STATE_FIELD) or "null")

	def _rights(self):
		"""What the switch may change: the effective DocPerm rows of the doctypes it seeds or takes share
		from, and the roles of the listed reports."""
		doctypes = sorted({doctype for doctype, _right in seed.ROLE_RIGHTS} | set(seed.governed_doctypes()))
		rights = {}
		for doctype in doctypes:
			table = "Custom DocPerm" if frappe.db.exists("Custom DocPerm", {"parent": doctype}) else "DocPerm"
			rights[doctype] = sorted(
				tuple(row.values())
				for row in frappe.get_all(
					table,
					filters={"parent": doctype},
					fields=["role", "permlevel", "if_owner", *frappe.permissions.rights],
				)
			)
		for report in settings.access_settings().reports:
			custom = frappe.db.get_value("Custom Role", {"report": report})
			rights[f"report:{report}"] = (
				sorted(frappe.get_all("Has Role", filters={"parent": custom}, pluck="role"))
				if custom
				else None
			)
		return rights

	def test_switch_stores_state(self):
		self._enable(1)
		self.assertFalse(self._state_value())
		self._as(self.hr_manager)
		switch.switch_to_scope(dry_run=0)
		self._as("Administrator")
		state = self._state_value()
		self.assertTrue({self.plain, self.manager} <= set(state["users"]))
		self.assertNotIn(self.hr, state["users"])
		granted = state["granted"]
		self.assertEqual(set(granted), {"docperms", "report_roles", "share"})
		# each seeded right is stored with the value it replaced
		leave_ledger = [row for row in granted["docperms"] if row["doctype"] == "Leave Ledger Entry"]
		self.assertEqual(len(leave_ledger), 1)
		self.assertIn("report", leave_ledger[0]["previous"])
		# a form save, stale or forged, keeps it
		doc = frappe.get_doc(SETTINGS)
		doc.employee_access_scope_state = None
		doc.employee_access_scope_active = 0
		doc.save(ignore_permissions=True)
		self.assertEqual(self._state_value(), state)
		self.assertEqual(frappe.db.get_single_value(SETTINGS, switch.SCOPE_FLAG), 1)
		# a second run keeps the first run's record and adds nothing
		self._as(self.hr_manager)
		switch.switch_to_scope(dry_run=0)
		self._as("Administrator")
		self.assertEqual(self._state_value(), state)
		# Restore clears it
		self._as(self.hr_manager)
		switch.restore(dry_run=0)
		self._as("Administrator")
		self.assertFalse(self._state_value())
		self.assertFalse(frappe.db.get_single_value(SETTINGS, switch.SCOPE_FLAG))

	def test_restore_returns_baseline_rights(self):
		report = frappe.get_doc("Report", "Monthly Attendance Sheet")
		self._as(self.plain)
		self.assertFalse(report.is_permitted())  # the baseline this test relies on
		self._as("Administrator")
		before = self._rights()
		self._enable(1)
		self._as(self.hr_manager)
		switch.switch_to_scope(dry_run=0)
		self._as("Administrator")
		self.assertNotEqual(self._rights(), before)
		self._as(self.hr_manager)
		switch.restore(dry_run=0)
		self._as("Administrator")
		self._enable(0)
		frappe.clear_cache()
		self.assertEqual(self._rights(), before)
		# a plain employee cannot edit reports_to on their own Employee, nor run the sheet
		self._as(self.plain)
		doc = frappe.get_doc("Employee", self.plain_emp)
		doc.reports_to = self.manager_emp
		with self.assertRaises(frappe.PermissionError):
			doc.save()
		self.assertFalse(frappe.get_doc("Report", "Monthly Attendance Sheet").is_permitted())
		self._as("Administrator")

	def test_restore_remakes_stored_users_who_left_the_rules(self):
		self._enable(1)
		self._as(self.hr_manager)
		switch.switch_to_scope(dry_run=0)
		self._as("Administrator")
		# the plain user becomes HR after the switch: still given back what the switch removed
		frappe.get_doc("User", self.plain).add_roles("HR User")
		settings.clear_cache()
		self._as(self.hr_manager)
		switch.restore(dry_run=0)
		self._as("Administrator")
		self.assertEqual(self._self_perms(self.plain), self._both(self.plain_emp))
		self.assertEqual(self._flag(self.plain_emp), 1)
