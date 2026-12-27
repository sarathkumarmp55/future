import frappe
from frappe.utils import add_days, today

from future.hr.goals import daily, flow, policy
from future.hr.performance.tests.utils import PerformanceTestCase

ASSIGNMENT = "Goal Assignment"
OLD_APP = "Please give the next step. If you are on an older app, please update the app to close goals."


class TestGoalCloseQueries(PerformanceTestCase):
	def setUp(self):
		super().setUp()
		self._org()
		self.set_settings(
			goals_enabled=1, goal_rm_hod_assign=1, goal_management_hods_only=0, goal_update_reminder_day=25
		)
		self.assignments = []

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
			frappe.db.delete("PWA Notification", {"reference_document_name": name})
			frappe.delete_doc("Goal", name, force=True, ignore_permissions=True)
		for name in self.assignments:
			frappe.delete_doc(ASSIGNMENT, name, force=True, ignore_permissions=True)
		super().tearDown()

	def _goal(self, employee=None, setter=None, **fields):
		frappe.set_user(setter or self.hr_user)
		try:
			doc = frappe.get_doc(
				{
					"doctype": ASSIGNMENT,
					"goal_name": "Admissions Q1",
					"scope": "Individual",
					"employee": employee or self.emp,
					"target_value": 20,
					"unit": "Number",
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
		return frappe.db.get_value("Goal", {"custom_assignment": doc.name}, "name")

	def _as(self, user, fn, *args, **kwargs):
		frappe.set_user(user)
		try:
			return fn(*args, **kwargs)
		finally:
			frappe.set_user("Administrator")

	def _notified(self, user, goal):
		return frappe.db.count(
			"PWA Notification",
			{"to_user": user, "reference_document_type": "Goal", "reference_document_name": goal},
		)

	def test_close_achieved(self):
		goal = self._goal()
		self._as(self.hod_user, flow.close, goal, "", 20)
		doc = frappe.get_doc("Goal", goal)
		self.assertEqual(doc.status, "Completed")
		self.assertEqual(doc.custom_result, "Achieved")

	def test_not_achieved_needs_next_step(self):
		goal = self._goal()
		with self.assertRaisesRegex(frappe.ValidationError, "older app"):
			self._as(self.hod_user, flow.close, goal, "Fell short", 15)
		with self.assertRaisesRegex(frappe.ValidationError, "Closure remarks are required."):
			self._as(self.hod_user, flow.close, goal, "", 15, "Retry in Q2")
		self.assertNotEqual(frappe.db.get_value("Goal", goal, "status"), "Completed")
		self._as(self.hod_user, flow.close, goal, "Fell short", 15, "Retry in Q2")
		doc = frappe.get_doc("Goal", goal)
		self.assertEqual(doc.custom_result, "Not Achieved")
		self.assertEqual(doc.custom_next_step, "Retry in Q2")
		self.assertEqual(doc.status, "Completed")

	def test_result_not_writable(self):
		goal = self._goal()
		for field, value in (
			("custom_result", "Achieved"),
			("custom_next_step", "x"),
			("custom_queries", [{"question": "q", "asked_by": self.hr_user}]),
		):
			frappe.set_user(self.emp_user)
			try:
				doc = frappe.get_doc("Goal", goal)
				doc.set(field, value)
				with self.assertRaises(frappe.PermissionError):
					doc.save(ignore_permissions=True)
			finally:
				frappe.set_user("Administrator")

	def test_ask_and_answer(self):
		goal = self._goal()
		self._as(self.hr_user, flow.ask, goal, "Why the dip?")
		doc = frappe.get_doc("Goal", goal)
		self.assertEqual(len(doc.custom_queries), 1)
		self.assertEqual(doc.custom_queries[0].asked_by, self.hr_user)
		self.assertEqual(self._notified(self.emp_user, goal), 1)
		self._as(self.hr_user, flow.ask, goal, "And last week?")
		self.assertEqual(len(frappe.get_doc("Goal", goal).custom_queries), 2)
		self._as(self.emp_user, flow.answer, goal, "Holiday week")
		doc = frappe.get_doc("Goal", goal)
		self.assertEqual(doc.custom_queries[1].answer, "Holiday week")
		self.assertEqual(doc.custom_queries[1].answered_by, self.emp_user)
		self.assertTrue(doc.custom_queries[1].answered_on)
		self.assertFalse(doc.custom_queries[0].answer)
		self.assertEqual(self._notified(self.hr_user, goal), 1)
		with self.assertRaises(frappe.PermissionError):
			self._as(self.other_user, flow.ask, goal, "Hello?")
		with self.assertRaises(frappe.PermissionError):
			self._as(self.other_user, flow.answer, goal, "x")
		self._as(self.hod_user, flow.answer, goal, "Earlier one")  # an HOD over them answers the open one
		self.assertEqual(frappe.get_doc("Goal", goal).custom_queries[0].answer, "Earlier one")
		with self.assertRaises(frappe.ValidationError):
			self._as(self.emp_user, flow.answer, goal, "again")  # nothing open
		self._as(self.hod_user, flow.close, goal, "Done", 20)
		with self.assertRaises(frappe.ValidationError):
			self._as(self.hr_user, flow.ask, goal, "After close")

	def test_remind_monthly(self):
		kw = {"start_date": "2027-01-01", "end_date": "2027-03-31"}
		stale = self._goal(**kw)
		fresh = self._goal(employee=self.emp2 if hasattr(self, "emp2") else self.other_emp, **kw)
		doc = frappe.get_doc("Goal", fresh)
		doc.flags.via_goals_flow = True
		doc.append("custom_updates", {"date": "2027-02-03", "value": 2, "note": "n", "by": self.hr_user})
		doc.save(ignore_permissions=True)
		self.assertEqual(daily.remind("2027-02-24"), {"reminded": 0})
		self.assertGreaterEqual(daily.remind("2027-02-25")["reminded"], 1)  # + other open goals of the site
		self.assertEqual(self._notified(self.emp_user, stale), 1)
		self.assertEqual(self._notified(self.hod_user, stale), 1)
		self.assertEqual(self._notified(self.other_user, fresh), 0)
		self.assertEqual(daily.remind("2027-02-25"), {"reminded": 0})  # not twice for the same month
		self.set_settings(goal_update_reminder_day=0)
		self.assertEqual(daily.remind("2027-03-25"), {"reminded": 0})
		self.set_settings(goal_update_reminder_day=25, goals_enabled=0)
		self.assertEqual(daily.remind("2027-03-25"), {"reminded": 0})
		# nothing stored (a fresh site, a first migrate): the reminder is off until HR sets a day
		self.set_settings(goals_enabled=1)
		frappe.db.delete("Singles", {"doctype": "Future HR Settings", "field": "goal_update_reminder_day"})
		frappe.clear_document_cache("Future HR Settings", "Future HR Settings")
		self.assertEqual(policy.base.settings().goal_update_reminder_day, 0)
		self.assertEqual(daily.remind("2027-03-25"), {"reminded": 0})
		policy.base.store_defaults()
		self.assertEqual(policy.base.settings().goal_update_reminder_day, 0)

	def test_achieved_close_without_remarks_stays_closed(self):
		goal = self._goal()
		self._as(self.hod_user, flow.close, goal, "", 20)
		with self.assertRaises(frappe.ValidationError):
			self._as(self.emp_user, flow.answer, goal, "late")
		doc = frappe.get_doc("Goal", goal)
		doc.goal_name = "Renamed"
		doc.save(ignore_permissions=True)
		self.assertEqual(frappe.db.get_value("Goal", goal, "status"), "Completed")
