import frappe
from frappe.utils import add_days, today

from future.future.report.goal_achievement import goal_achievement as report
from future.hr.goals import flow
from future.hr.performance.tests.utils import PerformanceTestCase
from future.mobile.connect import goals as api

ASSIGNMENT = "Goal Assignment"


class TestConnectGoalsScoring(PerformanceTestCase):
	def setUp(self):
		super().setUp()
		self._org()
		self.set_settings(goals_enabled=1, goal_rm_hod_assign=1, goal_management_hods_only=0)
		self.emp2 = self._emp("Second", self._user("Second"), department=self.parent_dept)
		self._emp("Hruser", self.hr_user, department=self.other_dept)
		self.assignments = []

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.local.request = None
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

	def as_user(self, user, fn, *args, **kwargs):
		frappe.set_user(user)
		try:
			return fn(*args, **kwargs)
		finally:
			frappe.set_user("Administrator")

	def _goal(self, name="Goal A", weight=0, achieved=0, target=10, setter=None):
		result = self.as_user(
			setter or self.hod_user,
			api.assign,
			{
				"goal_name": name,
				"scope": "Individual",
				"employee": self.emp,
				"target_value": target,
				"unit": "Number",
				"measurement": "Count",
				"source": "Manual",
				"start_date": add_days(today(), -5),
				"end_date": add_days(today(), 30),
			},
		)
		self.assignments.append(result["assignment"])
		goal = result["goals"][0]
		frappe.db.set_value(
			"Goal",
			goal,
			{"custom_weight": weight, "custom_achieved_value": achieved, "progress": achieved * 100 / target},
		)
		return goal

	def _pair(self):
		a = self._goal("Goal A", 30, 10)
		b = self._goal("Goal B", 70, 5)
		return a, b

	def test_goal_row_new_keys(self):
		a = self._goal("Goal A", 30, 10)
		self.as_user(self.hod_user, flow.ask, a, "Why this target?")
		row = self.as_user(self.hod_user, api.get, a)
		self.assertEqual(row["weight"], 30)
		self.assertIn(row["rag"], ("Green", "Amber", "Red"))
		self.assertIn("result", row)
		self.assertEqual(len(row["queries"]), 1)
		self.assertTrue(row["can_ask"])
		self.assertTrue(row["can_answer"])  # the HOD over the owner may answer too
		owner = self.as_user(self.emp_user, api.get, a)
		self.assertTrue(owner["can_answer"])
		self.assertFalse(owner["can_ask"])
		self.as_user(self.emp_user, flow.answer, a, "Last year's figure")
		out = self.as_user(self.emp_user, api.get, a)
		self.assertEqual(
			out["queries"][0]["answered_by_name"], frappe.db.get_value("User", self.emp_user, "full_name")
		)
		# a list row carries them too
		team = self.as_user(self.hod_user, api.team)
		self.assertEqual(team[0]["queries"][0]["question"], "Why this target?")
		self.assertEqual(team[0]["weight"], 30)

	def test_mine_old_shape_without_header(self):
		self._pair()
		out = self.as_user(self.emp_user, api.mine)
		self.assertIsInstance(out, list)
		self.assertEqual(len(out), 2)

	def test_mine_with_period(self):
		self._pair()
		out = self.as_user(
			self.emp_user, api.mine, from_date=add_days(today(), -30), to_date=add_days(today(), 60)
		)
		self.assertIsInstance(out, dict)
		self.assertEqual(len(out["goals"]), 2)
		self.assertEqual(out["score"], 65.0)
		self.assertEqual(out["weight_total"], 100)
		# the new app's header alone also gives the dict
		frappe.local.request = frappe._dict(headers={"X-Future-ESS-Version": "1.0.2"})
		self.assertIsInstance(self.as_user(self.emp_user, api.mine), dict)

	def test_mine_lists_every_goal_scores_the_period(self):
		"""All the caller's goals are listed whatever the period (none dated, overdue from last quarter);
		the score is over the goals meeting the period (an undated one counts), Archived left out."""
		from future.hr.goals import scoring

		a, b = self._pair()  # 30 x 100% and 70 x 50%, inside the quarter
		first, last = scoring.quarter_bounds(today())
		undated = self._goal("Undated", 20, 0)
		frappe.db.set_value("Goal", undated, {"start_date": None, "end_date": None})
		old = self._goal("Last quarter", 50, 0)
		frappe.db.set_value(
			"Goal", old, {"start_date": add_days(first, -60), "end_date": add_days(first, -10)}
		)
		archived = self._goal("Archived", 40, 0)
		frappe.db.set_value("Goal", archived, "status", "Archived")
		out = self.as_user(self.emp_user, api.mine, from_date=str(first), to_date=str(last))
		self.assertEqual({g["name"] for g in out["goals"]}, {a, b, undated, old, archived})
		# (30 x 100 + 70 x 50 + 20 x 0) / 120
		self.assertEqual(out["weight_total"], 120)
		self.assertEqual(out["score"], round(6500 / 120, 2))
		# the header without a period: the current quarter
		frappe.local.request = frappe._dict(headers={"X-Future-ESS-Version": "1.0.2"})
		out = self.as_user(self.emp_user, api.mine)
		self.assertEqual(len(out["goals"]), 5)
		self.assertEqual((out["score"], out["weight_total"]), (round(6500 / 120, 2), 120))
		# an old build (no header, no period): the plain list of them all
		frappe.local.request = None
		self.assertEqual(len(self.as_user(self.emp_user, api.mine)), 5)

	def test_dashboard_score_leaves_out_archived(self):
		self._pair()
		archived = self._goal("Archived", 40, 0)
		frappe.db.set_value("Goal", archived, "status", "Archived")
		out = self.as_user(self.hod_user, api.dashboard)
		self.assertEqual((out["totals"]["score"], out["totals"]["weight_total"]), (65.0, 100))
		person = next(p for p in out["by_employee"] if p["employee"] == self.emp)
		self.assertEqual((person["score"], person["weight_total"]), (65.0, 100))

	def test_dashboard_rag_counts_and_score(self):
		self._pair()
		out = self.as_user(self.hod_user, api.dashboard)
		totals = out["totals"]
		self.assertEqual(totals["green"] + totals["amber"] + totals["red"], totals["count"])
		self.assertEqual(totals["score"], 65.0)
		self.assertEqual(totals["weight_total"], 100)
		person = next(p for p in out["by_employee"] if p["employee"] == self.emp)
		self.assertEqual(person["score"], 65.0)
		self.assertEqual(person["green"] + person["amber"] + person["red"], 2)

	def test_report_columns(self):
		self._pair()
		frappe.set_user(self.hr_user)
		try:
			columns, data = report.execute({})
		finally:
			frappe.set_user("Administrator")
		labels = [c["label"] for c in columns]
		self.assertIn("Colour", labels)
		self.assertIn("Employee Score", labels)
		mine = [d for d in data if d["employee"] == self.emp]
		self.assertEqual({d["employee_score"] for d in mine}, {65.0})
		self.assertTrue(all(d["colour"] for d in mine))

	def _count(self, user, fn, *args, **kwargs):
		frappe.set_user(user)
		before = frappe.db.sql("show session status like 'Questions'")[0][1]
		try:
			fn(*args, **kwargs)
		finally:
			frappe.set_user("Administrator")
		return int(frappe.db.sql("show session status like 'Questions'")[0][1]) - int(before)

	def test_query_count_does_not_grow_per_goal(self):
		for i in range(2):
			self._goal(f"Goal {i}", 10, 1)
		few = {
			"team": self._count(self.hod_user, api.team),
			"mine": self._count(self.emp_user, api.mine),
			"dashboard": self._count(self.hod_user, api.dashboard),
		}
		for i in range(2, 6):
			self._goal(f"Goal {i}", 10, 1)
		many = {
			"team": self._count(self.hod_user, api.team),
			"mine": self._count(self.emp_user, api.mine),
			"dashboard": self._count(self.hod_user, api.dashboard),
		}
		for key in few:
			self.assertLessEqual(many[key], few[key] + 2, f"{key}: {few[key]} -> {many[key]}")
