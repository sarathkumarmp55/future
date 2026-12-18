import frappe
from frappe.utils import add_days, today

from future.hr.performance.tests.utils import PerformanceTestCase
from future.mobile.connect import goals as api

ASSIGNMENT = "Goal Assignment"


class TestConnectGoals(PerformanceTestCase):
	def setUp(self):
		super().setUp()
		self._org()
		self.set_settings(goals_enabled=1, goal_rm_hod_assign=1, goal_management_hods_only=0)
		# a second member of the HOD's department (not the RM's reportee)
		self.emp2_user = self._user("Second")
		self.emp2 = self._emp("Second", self.emp2_user, department=self.parent_dept)
		self._emp("Hruser", self.hr_user, department=self.other_dept)

	def tearDown(self):
		frappe.set_user("Administrator")
		assignments = frappe.get_all(ASSIGNMENT, {"created_by_user": ("in", self.users)}, pluck="name")
		goals = frappe.get_all(
			"Goal",
			or_filters={
				"employee": ("in", self.employees or [""]),
				"custom_assignment": ("in", assignments or [""]),
			},
			pluck="name",
		)
		for name in goals:
			frappe.delete_doc("Goal", name, force=True, ignore_permissions=True)
		for name in assignments:
			frappe.delete_doc(ASSIGNMENT, name, force=True, ignore_permissions=True)
		super().tearDown()

	# helpers

	def as_user(self, user, fn, *args, **kwargs):
		frappe.set_user(user)
		try:
			return fn(*args, **kwargs)
		finally:
			frappe.set_user("Administrator")

	def assign(self, user, scope, target=10, **fields):
		values = {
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
		return self.as_user(user, api.assign, values)

	def goal_of(self, result, employee):
		return frappe.db.get_value("Goal", {"custom_assignment": result["assignment"], "employee": employee})

	# tests

	def test_mine_and_update(self):
		result = self.assign(self.hod_user, "Individual", employee=self.emp)
		self.assertEqual(result["count"], 1)
		name = self.goal_of(result, self.emp)
		mine = self.as_user(self.emp_user, api.mine)
		self.assertEqual([g["name"] for g in mine], [name])
		self.assertEqual(mine[0]["target_value"], 10)
		self.assertEqual(mine[0]["source"], "Manual")
		self.assertTrue(mine[0]["can_update"])
		self.assertFalse(mine[0]["can_close"])
		out = self.as_user(self.emp_user, api.update, name, 4, "Four so far")
		self.assertEqual(out["achieved_value"], 4)
		self.assertEqual(out["progress"], 40)
		self.assertEqual(out["status"], "In Progress")
		self.assertEqual(len(out["updates"]), 1)
		self.assertEqual(out["updates"][0]["note"], "Four so far")
		self.assertEqual(out["updates"][0]["by"], self.emp_user)
		self.assertIsNone(out["calculated_from"])
		# the RM corrects it
		self.as_user(self.rm_user, api.update, name, 5, "Corrected")
		self.assertEqual(self.as_user(self.emp_user, api.get, name)["achieved_value"], 5)
		# someone else cannot read or update it
		with self.assertRaises(frappe.PermissionError):
			self.as_user(self.other_user, api.get, name)
		with self.assertRaises(frappe.PermissionError):
			self.as_user(self.other_user, api.update, name, 9, "")
		self.assertEqual(self.as_user(self.other_user, api.mine), [])

	def test_team_scope(self):
		result = self.assign(self.hod_user, "Department", department=self.parent_dept)
		emp_goal, emp2_goal = self.goal_of(result, self.emp), self.goal_of(result, self.emp2)
		self.assertTrue(emp_goal and emp2_goal)
		# the HOD (not the RM of either) lists the department's goals
		hod = {g["name"] for g in self.as_user(self.hod_user, api.team)}
		self.assertEqual(hod, {emp_goal, emp2_goal})
		# the RM only their reportee's
		self.assertEqual({g["name"] for g in self.as_user(self.rm_user, api.team)}, {emp_goal})
		# HR all of them; a department filter covers its subtree
		self.assertTrue({emp_goal, emp2_goal} <= {g["name"] for g in self.as_user(self.hr_user, api.team)})
		child = self.as_user(self.hod_user, api.team, department=self.child_dept)
		self.assertEqual([g["name"] for g in child], [emp_goal])
		self.assertEqual(
			child[0]["employee_name"], frappe.db.get_value("Employee", self.emp, "employee_name")
		)
		# status filter and paging
		self.assertEqual(self.as_user(self.hod_user, api.team, status="Completed"), [])
		self.assertEqual(len(self.as_user(self.hod_user, api.team, start=0, page_length=1)), 1)
		# the HOD reads a goal of their department through get
		self.assertEqual(self.as_user(self.hod_user, api.get, emp2_goal)["name"], emp2_goal)
		# no team: 403
		with self.assertRaises(frappe.PermissionError):
			self.as_user(self.emp_user, api.team)

	def test_dashboard_totals(self):
		result = self.assign(self.hod_user, "Department", department=self.parent_dept, target=10)
		emp_goal, emp2_goal = self.goal_of(result, self.emp), self.goal_of(result, self.emp2)
		self.as_user(self.emp_user, api.update, emp_goal, 6, "")
		self.as_user(self.hod_user, api.close, emp2_goal, "Done", 10)
		late = self.assign(
			self.hod_user,
			"Individual",
			target=500,
			unit="Amount (₹)",
			employee=self.emp,
			start_date=add_days(today(), -40),
			end_date=add_days(today(), -1),
		)
		late_goal = self.goal_of(late, self.emp)
		self.as_user(self.emp_user, api.update, late_goal, 200, "")
		out = self.as_user(self.hod_user, api.dashboard)
		totals = out["totals"]
		self.assertEqual(totals["count"], 3)
		self.assertEqual(totals["completed"], 1)
		self.assertEqual(totals["pending"], 2)
		self.assertEqual(totals["overdue"], 1)
		self.assertEqual(totals["target_sum"], {"Number": 20, "Amount (₹)": 500})
		self.assertEqual(totals["achieved_sum"], {"Number": 16, "Amount (₹)": 200})
		rows = {r["employee"]: r for r in out["by_employee"]}
		self.assertEqual(set(rows), {self.emp, self.emp2})
		self.assertEqual(rows[self.emp]["count"], 2)
		self.assertEqual(rows[self.emp]["overdue"], 1)
		self.assertEqual(rows[self.emp2]["completed"], 1)
		self.assertEqual(rows[self.emp]["target_sum"], {"Number": 10, "Amount (₹)": 500})
		# a period after the late goal's deadline leaves the department's two
		period = self.as_user(
			self.hod_user, api.dashboard, from_date=add_days(today(), 1), to_date=add_days(today(), 2)
		)
		self.assertEqual(period["totals"]["count"], 2)
		# the RM sees their reportee only
		self.assertEqual(self.as_user(self.rm_user, api.dashboard)["totals"]["count"], 2)
		with self.assertRaises(frappe.PermissionError):
			self.as_user(self.emp_user, api.dashboard)

	def test_assign_and_close_permissions(self):
		# a plain employee assigns nothing
		with self.assertRaises(frappe.PermissionError):
			self.assign(self.emp_user, "Individual", employee=self.emp2)
		# the RM: not someone outside their team, but their team
		with self.assertRaises(frappe.PermissionError):
			self.assign(self.rm_user, "Individual", employee=self.other_emp)
		team = self.assign(self.rm_user, "Team")
		self.assertEqual(team["count"], 1)
		goal = self.goal_of(team, self.emp)
		self.assertEqual(frappe.db.get_value("Goal", goal, "custom_assigned_by"), self.rm_user)
		# the RM cannot close; the HOD can, with remarks
		with self.assertRaises(frappe.PermissionError):
			self.as_user(self.rm_user, api.close, goal, "Done")
		with self.assertRaises(frappe.ValidationError):
			self.as_user(self.hod_user, api.close, goal, "")
		closed = self.as_user(self.hod_user, api.close, goal, "Target met", 12)
		self.assertEqual(closed["status"], "Completed")
		self.assertEqual(closed["closure_remarks"], "Target met")
		self.assertEqual(closed["achieved_value"], 12)
		self.assertFalse(closed["can_update"])
		# scopes
		plain = self.as_user(self.emp_user, api.scopes)
		self.assertFalse(plain["can_assign"])
		self.assertEqual(plain["scopes"], [])
		rm = self.as_user(self.rm_user, api.scopes)
		self.assertEqual(rm["scopes"], ["Individual", "Team"])
		self.assertEqual([e["name"] for e in rm["employees"]], [self.emp])
		self.assertEqual(rm["departments"], [])
		hod = self.as_user(self.hod_user, api.scopes)
		self.assertEqual(hod["scopes"], ["Individual", "Department", "Designation"])
		self.assertEqual({d["name"] for d in hod["departments"]}, {self.parent_dept, self.child_dept})
		self.assertEqual({e["name"] for e in hod["employees"]}, {self.emp, self.emp2})
		self.assertIn("Number", hod["units"])
		self.assertEqual(hod["sources"], ["Manual", "Admissions", "Fee Revenue"])
		hr = self.as_user(self.hr_user, api.scopes)
		self.assertEqual(hr["scopes"], ["Individual", "Team", "Department", "Designation"])
		# off: 403
		self.set_settings(goals_enabled=0)
		with self.assertRaises(frappe.PermissionError):
			self.as_user(self.emp_user, api.mine)

	def test_close_result_ask_answer(self):
		team = self.assign(self.hr_user, "Individual", employee=self.emp, target=20)
		goal = self.goal_of(team, self.emp)
		with self.assertRaisesRegex(frappe.ValidationError, "older app"):
			self.as_user(self.hod_user, api.close, goal, "r", 15)
		asked = self.as_user(self.hr_user, api.ask, goal, "Why?")
		self.assertEqual(asked["queries"][0]["question"], "Why?")
		answered = self.as_user(self.emp_user, api.answer, goal, "Because")
		self.assertEqual(answered["queries"][0]["answer"], "Because")
		closed = self.as_user(self.hod_user, api.close, goal, "r", 15, "Try again")
		self.assertEqual(closed["status"], "Completed")
		self.assertEqual(closed["result"], "Not Achieved")
		self.assertEqual(closed["next_step"], "Try again")
