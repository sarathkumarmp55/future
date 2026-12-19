import frappe
from frappe.utils import add_days, today

from future.hr.goals import appraisal
from future.hr.performance import flow
from future.hr.performance.tests.utils import PerformanceTestCase
from future.mobile.connect import performance as api

ASSIGNMENT = "Goal Assignment"


class TestGoalAppraisal(PerformanceTestCase):
	def setUp(self):
		super().setUp()
		self._org()
		self.set_settings(performance_enabled=1, goals_enabled=1, goal_rm_hod_assign=1)
		self.template = self._template("GoalAppraisal")
		cycle = frappe.get_doc("Appraisal Cycle", self.cycle)
		cycle.set("appraisees", [{"employee": self.emp}])
		cycle.start_date = add_days(today(), -30)
		cycle.end_date = add_days(today(), 30)
		cycle.flags.ignore_validate = True
		cycle.db_update()
		cycle.update_children()
		frappe.db.set_value("Appraisal Cycle", self.cycle, "status", "In Progress")
		flow.create_scorecards(self.cycle)
		self.name = frappe.db.get_value(
			"Performance Appraisal", {"employee": self.emp, "appraisal_cycle": self.cycle}
		)
		self.assignments = []

	def tearDown(self):
		frappe.set_user("Administrator")
		for name in frappe.get_all(
			"Goal", {"custom_assignment": ("in", self.assignments or [""])}, pluck="name"
		):
			frappe.delete_doc("Goal", name, force=True, ignore_permissions=True)
		for name in self.assignments:
			frappe.delete_doc(ASSIGNMENT, name, force=True, ignore_permissions=True)
		super().tearDown()

	def _goal(self, goal_name, end, target=10, weight=None, achieved=0):
		doc = frappe.get_doc(
			{
				"doctype": ASSIGNMENT,
				"goal_name": goal_name,
				"scope": "Individual",
				"employee": self.emp,
				"target_value": target,
				"unit": "Number",
				"source": "Manual",
				"start_date": add_days(today(), -40),
				"end_date": end,
				"weight": weight,
			}
		)
		doc.insert(ignore_permissions=True)
		self.assignments.append(doc.name)
		name = frappe.db.get_value("Goal", {"custom_assignment": doc.name}, "name")
		frappe.db.set_value(
			"Goal",
			name,
			{"custom_achieved_value": achieved, "custom_weight": weight or 0},
			update_modified=False,
		)
		return name

	def test_goals_in_cycle(self):
		a = self._goal("In A", add_days(today(), 10), weight=60, achieved=10)
		self._goal("In B", add_days(today(), 20), weight=40, achieved=5)
		self._goal("Out", add_days(today(), 90), weight=50, achieved=10)
		result = appraisal.goals_for(frappe.get_doc("Performance Appraisal", self.name))
		self.assertEqual({g["goal_name"] for g in result["goals"]}, {"In A", "In B"})
		self.assertEqual(result["score"], 80.0)  # (60*100 + 40*50) / 100
		self.assertEqual(result["weight_total"], 100)
		self.assertEqual(result["from"], str(add_days(today(), -30)))
		row = next(g for g in result["goals"] if g["name"] == a)
		self.assertEqual(row["weight"], 60)
		self.assertIn(row["rag"], ("Green", "Amber", "Red"))

	def test_archived_excluded(self):
		name = self._goal("Gone", add_days(today(), 10), weight=10)
		frappe.db.set_value("Goal", name, "status", "Archived")
		result = appraisal.goals_for(frappe.get_doc("Performance Appraisal", self.name))
		self.assertEqual(result["goals"], [])
		self.assertIsNone(result["score"])

	def test_goals_off_empty(self):
		self._goal("In A", add_days(today(), 10), weight=60)
		self.set_settings(goals_enabled=0)
		result = appraisal.goals_for(frappe.get_doc("Performance Appraisal", self.name))
		self.assertEqual(result["goals"], [])
		self.assertIsNone(result["score"])

	def test_api_includes_goals(self):
		self._goal("In A", add_days(today(), 10), weight=60, achieved=10)
		doc = frappe.get_doc("Performance Appraisal", self.name)
		data = api.appraisal_dict(doc)
		self.assertEqual([g["goal_name"] for g in data["goals"]["goals"]], ["In A"])
		self.assertEqual(data["goals"]["score"], 100.0)
