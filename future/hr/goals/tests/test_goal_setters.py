import frappe
from frappe.utils import add_days, today

from future.hr.goals import policy
from future.hr.performance.tests.utils import PerformanceTestCase
from future.mobile.connect import goals as api

ASSIGNMENT = "Goal Assignment"


class TestGoalSetters(PerformanceTestCase):
	def setUp(self):
		super().setUp()
		self._org()
		self.set_settings(goals_enabled=1)
		self.assignments = []
		# the management user is an employee with the HOD as a reportee
		self.mgmt_emp = self._emp("Mgmt", self.mgmt_user, department=self.other_dept)
		frappe.db.set_value("Employee", self.hod_emp, "reports_to", self.mgmt_emp)
		self.both_user = self._user("Both", ("HR Manager", "Management"))

	def tearDown(self):
		frappe.set_user("Administrator")
		goals = frappe.get_all(
			"Goal",
			or_filters={
				"employee": ("in", self.employees or [""]),
				"custom_assignment": ("in", self.assignments or [""]),
			},
			pluck="name",
		)
		for name in goals:
			frappe.delete_doc("Goal", name, force=True, ignore_permissions=True)
		for name in self.assignments:
			frappe.delete_doc(ASSIGNMENT, name, force=True, ignore_permissions=True)
		super().tearDown()

	def _assign(self, user, scope, **fields):
		frappe.set_user(user)
		try:
			doc = frappe.get_doc(
				{
					"doctype": ASSIGNMENT,
					"goal_name": "Weighted",
					"scope": scope,
					"target_value": 10,
					"unit": "Number",
					"source": "Manual",
					"start_date": add_days(today(), -1),
					"end_date": add_days(today(), 1),
					**fields,
				}
			)
			doc.insert(ignore_permissions=True)
			self.assignments.append(doc.name)
		finally:
			frappe.set_user("Administrator")
		return doc

	def test_hr_manager_assigns_anyone(self):
		for scope, value in (
			("Individual", self.other_emp),
			("Team", None),
			("Department", self.other_dept),
			("Designation", "Perftest Counsellor"),
		):
			self.assertTrue(policy.can_create(self.hr_user, scope, value), scope)

	def test_management_only_hods(self):
		self.assertTrue(policy.management_only(self.mgmt_user))
		self.assertTrue(policy.is_hod(self.hod_emp))
		self.assertFalse(policy.is_hod(self.emp))
		self.assertTrue(policy.can_create(self.mgmt_user, "Individual", self.hod_emp))
		self.assertFalse(policy.can_create(self.mgmt_user, "Individual", self.emp))
		self.assertFalse(policy.can_create(self.mgmt_user, "Department", self.other_dept))
		self.assertFalse(policy.can_create(self.mgmt_user, "Designation", "Perftest Counsellor"))
		self.assertTrue(policy.can_create(self.mgmt_user, "Team", None))
		# a non-HOD reportee is not reached by their Team
		frappe.db.set_value("Employee", self.emp, "reports_to", self.mgmt_emp)
		doc = self._assign(self.mgmt_user, "Team")
		self.assertEqual(policy.members(doc), [self.hod_emp])
		# without an HOD among the reportees there is no Team
		frappe.db.set_value("Employee", self.hod_emp, "reports_to", None)
		self.assertFalse(policy.can_create(self.mgmt_user, "Team", None))

	def test_hr_and_management_unrestricted(self):
		self.assertFalse(policy.management_only(self.both_user))
		for scope, value in (
			("Individual", self.emp),
			("Department", self.other_dept),
			("Designation", "Perftest Counsellor"),
			("Team", None),
		):
			self.assertTrue(policy.can_create(self.both_user, scope, value), scope)

	def test_management_hods_only_off(self):
		self.set_settings(goal_management_hods_only=0)
		self.assertTrue(policy.can_create(self.mgmt_user, "Individual", self.emp))
		self.assertTrue(policy.can_create(self.mgmt_user, "Department", self.other_dept))

	def test_rm_hod_cannot_assign_by_default(self):
		self.assertFalse(policy.can_create(self.rm_user, "Team", None))
		self.assertFalse(policy.can_create(self.rm_user, "Individual", self.emp))
		self.assertFalse(policy.can_create(self.hod_user, "Department", self.child_dept))
		with self.assertRaises(frappe.PermissionError):
			self._assign(self.rm_user, "Individual", employee=self.emp)

	def test_rm_hod_assign_setting(self):
		self.set_settings(goal_rm_hod_assign=1)
		self.assertTrue(policy.can_create(self.rm_user, "Individual", self.emp))
		self.assertTrue(policy.can_create(self.hod_user, "Department", self.child_dept))
		self.assertFalse(policy.can_create(self.rm_user, "Individual", self.other_emp))

	def test_existing_assignment_creator_can_manage(self):
		self.set_settings(goal_rm_hod_assign=1)
		doc = self._assign(self.rm_user, "Individual", employee=self.emp)
		self.set_settings(goal_rm_hod_assign=0)
		self.assertTrue(policy.can_manage(self.rm_user, doc))
		self.assertFalse(policy.can_manage(self.other_user, doc))

	def _weighted_goal(self, weight):
		doc = self._assign(self.hr_user, "Individual", employee=self.emp, weight=weight)
		self.assertEqual(
			frappe.db.get_value("Goal", {"custom_assignment": doc.name}, "custom_weight"), weight
		)

	def test_weight_warn(self):
		self._weighted_goal(70)
		self.assertEqual(policy.weight_total(self.emp, today()), 70)
		frappe.local.message_log = []
		self._assign(self.hr_user, "Individual", employee=self.emp, weight=40)
		self.assertIn("would be 110%", " ".join(str(m) for m in frappe.local.message_log))
		self.assertEqual(policy.weight_total(self.emp, today()), 110)

	def test_weight_block(self):
		self.set_settings(goal_weight_rule="Block")
		self._weighted_goal(70)
		with self.assertRaisesRegex(frappe.ValidationError, "would be 110%"):
			self._assign(self.hr_user, "Individual", employee=self.emp, weight=40)
		self.assertEqual(policy.weight_total(self.emp, today()), 70)
		# an archived goal does not count
		frappe.db.set_value("Goal", {"employee": self.emp}, "status", "Archived")
		self.assertEqual(policy.weight_total(self.emp, today()), 0)

	def test_custom_setter_roles_exclude_management(self):
		self.set_settings(goal_setter_roles="HR Manager")
		self.assertFalse(policy.can_create(self.mgmt_user, "Individual", self.hod_emp))
		self.assertTrue(policy.unrestricted(self.mgmt_user))  # still reads everything
		frappe.set_user(self.mgmt_user)
		try:
			self.assertFalse(api.scopes()["can_assign"])
		finally:
			frappe.set_user("Administrator")
		# and cannot manage an assignment they did not create
		doc = self._assign(self.hr_user, "Individual", employee=self.emp)
		self.assertFalse(policy.can_manage(self.mgmt_user, doc))

	def test_blank_setter_roles_fall_back(self):
		self.set_settings(goal_setter_roles="")
		self.assertTrue(policy.is_setter(self.mgmt_user))
		self.assertTrue(policy.is_setter(self.both_user))
		self.assertFalse(policy.is_setter(self.rm_user))
		self.assertTrue(policy.can_create(self.mgmt_user, "Individual", self.hod_emp))

	def test_scopes_reflects_rules(self):
		frappe.set_user(self.mgmt_user)
		try:
			result = api.scopes()
		finally:
			frappe.set_user("Administrator")
		self.assertEqual(result["scopes"], ["Individual", "Team"])
		names = [e["name"] for e in result["employees"]]
		self.assertIn(self.hod_emp, names)  # other HODs of the site (demo data) may be listed too
		self.assertNotIn(self.emp, names)
		self.assertEqual(result["weight_rule"], "Warn")
		frappe.set_user(self.rm_user)
		try:
			self.assertFalse(api.scopes()["can_assign"])
		finally:
			frappe.set_user("Administrator")

	# final review fixes

	def test_management_writes_only_in_scope(self):
		"""Management reads every goal and assignment but changes only what it may manage (HODs, while
		goal_management_hods_only is on); HR and System Managers change any."""
		from future.hr.goals import permissions

		self.set_settings(goal_setter_roles="", goal_management_hods_only=1)
		outside = self._assign(self.hr_user, "Individual", employee=self.emp)
		inside = self._assign(self.hr_user, "Individual", employee=self.hod_emp)
		goal_out = frappe.get_doc("Goal", {"custom_assignment": outside.name})
		goal_in = frappe.get_doc("Goal", {"custom_assignment": inside.name})
		for ptype in ("read", "write"):
			for user in (self.hr_user, self.both_user, "Administrator"):
				self.assertTrue(permissions.assignment_has_permission(outside, ptype, user), (ptype, user))
				self.assertTrue(permissions.goal_has_permission(goal_out, ptype, user), (ptype, user))
		self.assertTrue(permissions.assignment_has_permission(outside, "read", self.mgmt_user))
		self.assertTrue(permissions.goal_has_permission(goal_out, "read", self.mgmt_user))
		for ptype in ("write", "delete", "cancel"):
			self.assertFalse(permissions.assignment_has_permission(outside, ptype, self.mgmt_user), ptype)
			self.assertFalse(permissions.goal_has_permission(goal_out, ptype, self.mgmt_user), ptype)
		self.assertTrue(permissions.assignment_has_permission(inside, "write", self.mgmt_user))
		self.assertTrue(permissions.goal_has_permission(goal_in, "write", self.mgmt_user))
		# the assignment's own save checks it too (a save with ignore_permissions, as the API's)
		doc = frappe.get_doc(ASSIGNMENT, outside.name)
		doc.target_value = 20
		frappe.set_user(self.mgmt_user)
		try:
			with self.assertRaises(frappe.PermissionError):
				doc.save(ignore_permissions=True)
		finally:
			frappe.set_user("Administrator")
		doc = frappe.get_doc(ASSIGNMENT, outside.name)
		doc.target_value = 20
		frappe.set_user(self.hr_user)
		try:
			doc.save(ignore_permissions=True)
		finally:
			frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value(ASSIGNMENT, outside.name, "target_value"), 20)

	def test_weight_set_by_setters_only(self):
		"""An employee cannot give their own goal a weight (it counts in their score); a setter may."""
		self.set_settings(goal_setter_roles="")
		plain = frappe.get_doc(
			{"doctype": "Goal", "goal_name": "Own", "employee": self.emp, "start_date": today()}
		).insert(ignore_permissions=True)
		plain.custom_weight = 50
		frappe.set_user(self.emp_user)
		try:
			with self.assertRaises(frappe.PermissionError):
				plain.save(ignore_permissions=True)
			forged = frappe.get_doc(
				{
					"doctype": "Goal",
					"goal_name": "Forged weight",
					"employee": self.emp,
					"start_date": today(),
					"custom_weight": 90,
				}
			)
			with self.assertRaises(frappe.PermissionError):
				forged.insert(ignore_permissions=True)
		finally:
			frappe.set_user("Administrator")
		self.assertFalse(frappe.db.get_value("Goal", plain.name, "custom_weight"))
		# a setter (management here) may, in Desk
		plain = frappe.get_doc("Goal", plain.name)
		plain.custom_weight = 40
		frappe.set_user(self.mgmt_user)
		try:
			plain.save(ignore_permissions=True)
		finally:
			frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("Goal", plain.name, "custom_weight"), 40)
		# and the employee's other edits still save
		plain = frappe.get_doc("Goal", plain.name)
		plain.description = "mine"
		frappe.set_user(self.emp_user)
		try:
			plain.save(ignore_permissions=True)
		finally:
			frappe.set_user("Administrator")
