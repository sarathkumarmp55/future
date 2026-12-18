import frappe
from frappe.utils import add_days, getdate, today

from future.hr.goals import flow, policy
from future.hr.performance.tests.utils import PerformanceTestCase

ASSIGNMENT = "Goal Assignment"


class TestGoals(PerformanceTestCase):
	def setUp(self):
		super().setUp()
		self._org()
		self.set_settings(goals_enabled=1, goal_rm_hod_assign=1, goal_management_hods_only=0)
		self.assignments = []
		# a second member of the HOD's department and a second reportee of the RM elsewhere
		self.emp2 = self._emp("Second", department=self.parent_dept)
		self.emp3 = self._emp("Third", reports_to=self.rm_emp, department=self.other_dept)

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

	# helpers

	def _assign(self, user, scope, target=10, **fields):
		frappe.set_user(user)
		try:
			doc = frappe.get_doc(
				{
					"doctype": ASSIGNMENT,
					"goal_name": "Admissions Q1",
					"scope": scope,
					"target_value": target,
					"unit": "Number",
					"measurement": "Confirmed admissions",
					"source": "Manual",
					"start_date": add_days(today(), -5),
					"end_date": add_days(today(), 30),
					**fields,
				}
			)
			doc.insert(ignore_permissions=True)
			self.assignments.append(doc.name)
		finally:
			frappe.set_user("Administrator")
		return doc

	def _goals(self, assignment):
		return {
			g.employee: g
			for g in frappe.get_all(
				"Goal",
				{"custom_assignment": assignment},
				[
					"name",
					"employee",
					"custom_target_value",
					"custom_achieved_value",
					"custom_unit",
					"custom_source",
					"custom_assigned_by",
					"progress",
					"status",
					"end_date",
				],
			)
		}

	def _goal(self, employee=None, **fields):
		doc = self._assign(self.rm_user, "Individual", employee=employee or self.emp, **fields)
		return self._goals(doc.name)[employee or self.emp].name

	def _update_as(self, user, goal, value, note="progress"):
		frappe.set_user(user)
		try:
			flow.add_update(goal, value, note)
		finally:
			frappe.set_user("Administrator")

	def _close_as(self, user, goal, remarks, final_value=None, next_step=None):
		frappe.set_user(user)
		try:
			flow.close(goal, remarks, final_value, next_step)
		finally:
			frappe.set_user("Administrator")

	# tests

	def test_assignment_department_creates_one_goal_each(self):
		doc = self._assign(self.hod_user, "Department", department=self.parent_dept)
		goals = self._goals(doc.name)
		# the department and the one below it; the creator (the HOD) gets none
		self.assertEqual(set(goals), {self.emp, self.emp2})
		for goal in goals.values():
			self.assertEqual(goal.custom_target_value, 10)
			self.assertEqual(goal.custom_unit, "Number")
			self.assertEqual(goal.custom_source, "Manual")
			self.assertEqual(goal.custom_assigned_by, self.hod_user)
			self.assertEqual(goal.status, "Pending")
			self.assertEqual(goal.progress, 0)

	def test_assignment_team_means_creator_reportees(self):
		doc = self._assign(self.rm_user, "Team")
		self.assertEqual(set(self._goals(doc.name)), {self.emp, self.emp3})

	def test_reapply_is_idempotent(self):
		doc = self._assign(self.hod_user, "Department", department=self.parent_dept)
		before = {e: g.name for e, g in self._goals(doc.name).items()}
		frappe.set_user(self.hod_user)
		self.assertEqual(flow.apply_assignment(doc.name), [])
		frappe.set_user("Administrator")
		self.assertEqual({e: g.name for e, g in self._goals(doc.name).items()}, before)

	def test_target_change_updates_open_goals_and_keeps_history(self):
		doc = self._assign(self.hod_user, "Department", department=self.parent_dept)
		goals = self._goals(doc.name)
		self._update_as(self.emp_user, goals[self.emp].name, 4)
		self._close_as(self.hod_user, goals[self.emp2].name, "Done early", 10)
		frappe.set_user(self.hod_user)
		doc.reload()
		doc.target_value = 20
		doc.end_date = add_days(today(), 60)
		doc.save(ignore_permissions=True)
		frappe.set_user("Administrator")
		goals = self._goals(doc.name)
		open_goal = goals[self.emp]
		self.assertEqual(open_goal.custom_target_value, 20)
		self.assertEqual(getdate(open_goal.end_date), getdate(add_days(today(), 60)))
		self.assertEqual(open_goal.custom_achieved_value, 4)
		self.assertEqual(open_goal.progress, 20)
		updates = frappe.get_doc("Goal", open_goal.name).custom_updates
		self.assertEqual([(u.value, u.by) for u in updates], [(4, self.emp_user)])
		# a closed goal keeps its figures
		self.assertEqual(goals[self.emp2].custom_target_value, 10)
		self.assertEqual(goals[self.emp2].status, "Completed")

	def test_add_new_members(self):
		doc = self._assign(self.hod_user, "Department", department=self.parent_dept)
		late = self._emp("Late", department=self.child_dept)
		# a later save does not add them
		frappe.set_user(self.hod_user)
		doc.reload()
		doc.target_value = 12
		doc.save(ignore_permissions=True)
		self.assertNotIn(late, self._goals(doc.name))
		created = flow.add_new_members(doc.name)
		frappe.set_user("Administrator")
		goals = self._goals(doc.name)
		self.assertEqual(created, [goals[late].name])
		self.assertEqual(goals[late].custom_target_value, 12)
		self.assertEqual(len(goals), 3)

	def test_update_by_employee_counts_and_records_by(self):
		goal = self._goal()
		self._update_as(self.emp_user, goal, 5, "five done")
		doc = frappe.get_doc("Goal", goal)
		self.assertEqual(doc.custom_achieved_value, 5)
		self.assertEqual(doc.progress, 50)
		self.assertEqual(doc.status, "In Progress")
		self.assertEqual(len(doc.custom_updates), 1)
		row = doc.custom_updates[0]
		self.assertEqual((row.value, row.note, row.by), (5, "five done", self.emp_user))
		self.assertEqual(getdate(row.date), getdate(today()))
		# the RM and the HOD correct it; every entry stays
		self._update_as(self.rm_user, goal, 4, "recounted")
		self._update_as(self.hod_user, goal, 6, "two more")
		doc.reload()
		self.assertEqual(doc.custom_achieved_value, 6)
		self.assertEqual(
			[(u.value, u.by) for u in doc.custom_updates],
			[
				(5, self.emp_user),
				(4, self.rm_user),
				(6, self.hod_user),
			],
		)

	def test_update_by_stranger_refused(self):
		goal = self._goal()
		with self.assertRaises(frappe.PermissionError):
			self._update_as(self.other_user, goal, 3)
		self.assertEqual(frappe.db.get_value("Goal", goal, "custom_achieved_value"), 0)

	def test_auto_source_goal_refuses_manual_update(self):
		goal = self._goal(source="Admissions")
		with self.assertRaises(frappe.ValidationError):
			self._update_as(self.emp_user, goal, 3)

	def test_progress_capped_at_100(self):
		goal = self._goal()
		self._update_as(self.emp_user, goal, 15)
		doc = frappe.get_doc("Goal", goal)
		self.assertEqual(doc.custom_achieved_value, 15)
		self.assertEqual(doc.progress, 100)

	def test_close_requires_remarks_and_hod_or_hr(self):
		goal = self._goal()
		with self.assertRaises(frappe.ValidationError):
			self._close_as(self.hod_user, goal, "  ")
		for user in (self.rm_user, self.emp_user, self.other_user):
			with self.assertRaises(frappe.PermissionError):
				self._close_as(user, goal, "Good work")
		self.assertNotEqual(frappe.db.get_value("Goal", goal, "status"), "Completed")
		self._close_as(self.hod_user, goal, "Confirmed by HOD", 9, "Push in Q2")
		doc = frappe.get_doc("Goal", goal)
		self.assertEqual(doc.status, "Completed")
		self.assertEqual(doc.custom_closure_remarks, "Confirmed by HOD")
		self.assertEqual(doc.custom_achieved_value, 9)
		self.assertEqual(doc.custom_updates[-1].by, self.hod_user)
		# HR closes any goal
		other = self._goal(employee=self.emp3)
		self._close_as(self.hr_user, other, "Closed by HR", None, "Retry")
		self.assertEqual(frappe.db.get_value("Goal", other, "status"), "Completed")

	def test_hrms_auto_complete_held_until_close(self):
		from hrms.hr.doctype.goal.goal import update_progress, update_status

		goal = self._goal()
		self._update_as(self.emp_user, goal, 10)
		doc = frappe.get_doc("Goal", goal)
		self.assertEqual(doc.progress, 100)
		self.assertEqual(doc.status, "In Progress")
		# HRMS's own buttons do not complete it either
		update_progress(100, goal)
		update_status("Completed", [goal])
		self.assertEqual(frappe.db.get_value("Goal", goal, "status"), "In Progress")
		self._close_as(self.hod_user, goal, "Target met", None, "Retry")
		self.assertEqual(frappe.db.get_value("Goal", goal, "status"), "Completed")
		# a later save keeps it closed
		frappe.get_doc("Goal", goal).save(ignore_permissions=True)
		self.assertEqual(frappe.db.get_value("Goal", goal, "status"), "Completed")

	def test_rm_cannot_assign_outside_team(self):
		self.assertTrue(policy.can_create(self.rm_user, "Individual", self.emp))
		self.assertTrue(policy.can_create(self.rm_user, "Team", None))
		self.assertFalse(policy.can_create(self.rm_user, "Individual", self.other_emp))
		self.assertFalse(policy.can_create(self.rm_user, "Department", self.parent_dept))
		self.assertFalse(policy.can_create(self.emp_user, "Team", None))
		self.assertTrue(policy.can_create(self.hod_user, "Department", self.child_dept))
		self.assertTrue(policy.can_create(self.hod_user, "Individual", self.emp))
		self.assertTrue(policy.can_create(self.hod_user, "Designation", "Perftest Counsellor"))
		self.assertFalse(policy.can_create(self.hod_user, "Department", self.other_dept))
		self.assertFalse(policy.can_create(self.hod_user, "Individual", self.other_emp))
		for user in (self.hr_user, self.mgmt_user):
			self.assertTrue(policy.can_create(user, "Department", self.other_dept))
			self.assertTrue(policy.can_create(user, "Individual", self.other_emp))
		with self.assertRaises(frappe.PermissionError):
			self._assign(self.rm_user, "Individual", employee=self.other_emp)
		self.assertFalse(frappe.db.exists("Goal", {"employee": self.other_emp}))

	def test_designation_scope_for_hod_stays_in_department(self):
		doc = self._assign(self.hod_user, "Designation", designation="Perftest Counsellor")
		self.assertEqual(set(self._goals(doc.name)), {self.emp, self.emp2})

	def test_switched_off_refuses(self):
		goal = self._goal()
		self.set_settings(goals_enabled=0)
		with self.assertRaisesRegex(frappe.PermissionError, "Not enabled"):
			self._update_as(self.emp_user, goal, 3)
		with self.assertRaisesRegex(frappe.PermissionError, "Not enabled"):
			self._close_as(self.hod_user, goal, "x")
		with self.assertRaisesRegex(frappe.PermissionError, "Not enabled"):
			self._assign(self.rm_user, "Team")

	def test_goal_visibility_and_flow_only_writes(self):
		"""The Goal rules (on top of HRMS's role rights and the Employee User Permissions, which already
		keep a Desk user to their own reporting tree): own, reportees', departments headed."""
		from future.hr.goals import permissions

		goal = self._goal()
		other = self._goal(employee=self.emp3)
		doc = frappe.get_doc("Goal", goal)

		def visible(user):
			cond = permissions.goal_query_conditions(user)
			where = f" and {cond}" if cond else ""
			return set(
				frappe.db.sql_list(
					f"select name from `tabGoal` where name in %(names)s{where}", {"names": (goal, other)}
				)
			)

		self.assertEqual(visible(self.emp_user), {goal})
		self.assertEqual(visible(self.rm_user), {goal, other})
		self.assertEqual(visible(self.hod_user), {goal})
		self.assertEqual(visible(self.other_user), set())
		for user in (self.mgmt_user, self.hr_user):
			self.assertEqual(permissions.goal_query_conditions(user), "")
		# an assigned goal is read-only outside the flow
		self.assertTrue(permissions.goal_has_permission(doc, "read", self.hod_user))
		self.assertTrue(permissions.goal_has_permission(doc, "read", self.emp_user))
		self.assertFalse(permissions.goal_has_permission(doc, "write", self.emp_user))
		self.assertFalse(permissions.goal_has_permission(doc, "read", self.other_user))
		self.assertTrue(permissions.goal_has_permission(doc, "write", self.hr_user))
		# an assignment is seen by its creator, HR and management
		assignment = frappe.get_doc(ASSIGNMENT, doc.custom_assignment)
		self.assertTrue(permissions.assignment_has_permission(assignment, "read", self.rm_user))
		self.assertTrue(permissions.assignment_has_permission(assignment, "read", self.mgmt_user))
		self.assertFalse(permissions.assignment_has_permission(assignment, "read", self.emp_user))
		self.assertEqual(permissions.assignment_query_conditions(self.hr_user), "")

	def test_goal_update_rows_follow_goal_visibility(self):
		from frappe.model.db_query import DatabaseQuery

		goal = self._goal()
		other = self._goal(employee=self.emp3)
		self._update_as(self.rm_user, goal, 2)
		self._update_as(self.rm_user, other, 3)
		args = {"filters": {"parent": ("in", (goal, other))}, "fields": ["parent", "value"]}

		def seen(user):
			parents = set()
			frappe.set_user(user)
			try:
				for parent_doctype in ("Goal", None):
					for fetch in (
						lambda parent_doctype=parent_doctype: frappe.get_list(
							"Goal Update", parent_doctype=parent_doctype, **args
						),
						lambda parent_doctype=parent_doctype: DatabaseQuery("Goal Update").execute(
							parent_doctype=parent_doctype, user=user, **args
						),
					):
						try:
							parents.update(r.parent for r in fetch())
						except frappe.PermissionError:
							pass
			finally:
				frappe.set_user("Administrator")
			return parents

		self.assertEqual(seen(self.emp_user), {goal})
		self.assertEqual(seen(self.other_user), set())
		self.assertEqual(seen(self.rm_user), {goal, other})
		self.assertEqual(seen(self.hr_user), {goal, other})

	def test_plain_hrms_goal_keeps_hrms_behaviour(self):
		"""A goal with no assignment and no target (HRMS's own use) completes at 100% as before."""
		doc = frappe.get_doc(
			{"doctype": "Goal", "goal_name": "Plain", "employee": self.emp, "start_date": today()}
		).insert(ignore_permissions=True)
		doc.progress = 40
		doc.save(ignore_permissions=True)
		self.assertEqual(doc.status, "In Progress")
		self.assertEqual(doc.progress, 40)
		doc.progress = 100
		doc.save(ignore_permissions=True)
		self.assertEqual(doc.status, "Completed")

	# flow-only fields (review fix round 1)

	def _as(self, user, fn):
		frappe.set_user(user)
		try:
			return fn()
		finally:
			frappe.set_user("Administrator")

	def test_direct_insert_with_closure_remarks_refused(self):
		goal = frappe.get_doc(
			{
				"doctype": "Goal",
				"goal_name": "Forged",
				"employee": self.emp,
				"start_date": today(),
				"custom_target_value": 5,
				"custom_closure_remarks": "Closed by me",
			}
		)
		with self.assertRaises(frappe.PermissionError):
			self._as(self.emp_user, lambda: goal.insert(ignore_permissions=True))
		self.assertFalse(frappe.db.exists("Goal", {"goal_name": "Forged", "employee": self.emp}))

	def test_direct_assignment_link_refused(self):
		assignment = self._assign(self.rm_user, "Individual", employee=self.emp3)
		goal = frappe.get_doc(
			{
				"doctype": "Goal",
				"goal_name": "Hijack",
				"employee": self.emp,
				"start_date": today(),
				"custom_target_value": 5,
				"custom_assignment": assignment.name,
			}
		)
		with self.assertRaises(frappe.PermissionError):
			self._as(self.emp_user, lambda: goal.insert(ignore_permissions=True))
		# nor on an existing goal of their own
		plain = frappe.get_doc(
			{"doctype": "Goal", "goal_name": "Own", "employee": self.emp, "start_date": today()}
		).insert(ignore_permissions=True)
		plain.custom_assignment = assignment.name
		with self.assertRaises(frappe.PermissionError):
			self._as(self.emp_user, lambda: plain.save(ignore_permissions=True))
		self.assertEqual(set(self._goals(assignment.name)), {self.emp3})

	def test_assignment_creator_cannot_be_changed(self):
		assignment = self._assign(self.rm_user, "Individual", employee=self.emp3)
		self.assertEqual(assignment.created_by_user, self.rm_user)
		assignment.reload()
		assignment.created_by_user = self.emp_user
		with self.assertRaisesRegex(frappe.ValidationError, "cannot be changed"):
			assignment.save(ignore_permissions=True)
		self.assertEqual(frappe.db.get_value(ASSIGNMENT, assignment.name, "created_by_user"), self.rm_user)

	def test_direct_update_row_refused(self):
		goal = self._goal()
		doc = frappe.get_doc("Goal", goal)
		doc.append("custom_updates", {"value": 8, "note": "typed in", "by": self.rm_user})
		with self.assertRaises(frappe.PermissionError):
			self._as(self.emp_user, lambda: doc.save(ignore_permissions=True))
		self.assertEqual(frappe.get_doc("Goal", goal).custom_updates, [])
		# HR may, and the row is theirs whatever "by" says
		doc = frappe.get_doc("Goal", goal)
		doc.append("custom_updates", {"value": 3, "note": "HR fix", "by": self.rm_user})
		self._as(self.hr_user, lambda: doc.save(ignore_permissions=True))
		row = frappe.get_doc("Goal", goal).custom_updates[0]
		self.assertEqual((row.value, row.by), (3, self.hr_user))

	def test_flow_update_still_records_session_user(self):
		goal = self._goal()
		self._update_as(self.rm_user, goal, 2, "by RM")
		self._update_as(self.emp_user, goal, 3, "by me")
		rows = frappe.get_doc("Goal", goal).custom_updates
		self.assertEqual([(r.value, r.by) for r in rows], [(2, self.rm_user), (3, self.emp_user)])

	def test_auto_source_achieved_written_directly(self):
		goal = self._goal(source="Admissions")
		doc = frappe.get_doc("Goal", goal)
		doc.custom_achieved_value = 7
		self._as(self.emp_user, lambda: doc.save(ignore_permissions=True))
		doc = frappe.get_doc("Goal", goal)
		self.assertEqual(doc.custom_achieved_value, 7)
		self.assertEqual(doc.progress, 70)
		self.assertEqual(doc.status, "In Progress")
