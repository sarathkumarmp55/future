import datetime

import frappe
from frappe.tests import IntegrationTestCase

from future.hr.goals import scoring
from future.hr.performance import policy

D = datetime.date
NINE = (
	"goal_setter_roles",
	"goal_rm_hod_assign",
	"goal_management_hods_only",
	"goal_weight_rule",
	"goal_amber_gap",
	"goal_update_reminder_day",
	"mrf_verifier_role",
	"mrf_director_approval",
	"mrf_hr_department",
)


def goal(**kw):
	return frappe._dict(
		{
			"status": "Pending",
			"progress": 0,
			"custom_target_value": 100,
			"custom_achieved_value": 0,
			"custom_weight": 0,
			"custom_result": "",
			"start_date": D(2027, 1, 1),
			"end_date": D(2027, 3, 31),
			**kw,
		}
	)


class TestScoring(IntegrationTestCase):
	def test_achievement_caps_at_100(self):
		self.assertEqual(scoring.achievement(goal(custom_target_value=20, custom_achieved_value=30)), 100.0)
		self.assertEqual(scoring.achievement(goal(custom_target_value=20, custom_achieved_value=15)), 75.0)

	def test_rag_closed(self):
		self.assertEqual(scoring.rag(goal(status="Completed", custom_result="Achieved")), "Green")
		self.assertEqual(scoring.rag(goal(status="Completed", custom_result="Not Achieved")), "Red")

	def test_rag_closed_hrms_status(self):
		"""HRMS's "Closed" is closed too: never Red for its deadline, the result when one is set."""
		late = D(2027, 5, 1)
		self.assertEqual(scoring.rag(goal(status="Closed"), late), "Green")
		self.assertEqual(scoring.rag(goal(status="Closed", custom_result="Achieved"), late), "Green")
		self.assertEqual(scoring.rag(goal(status="Closed", custom_result="Not Achieved"), late), "Red")
		self.assertEqual(scoring.rag(goal(status="Archived"), late), "Green")
		self.assertEqual(set(scoring.CLOSED), {"Completed", "Archived", "Closed"})

	def test_rag_cases_mirrored_in_list_view(self):
		"""The cases future/public/js/goal_list.js (get_indicator) mirrors: change both together."""
		today = D(2027, 2, 15)
		cases = [
			(goal(status="Completed", custom_result="Achieved"), "Green"),
			(goal(status="Completed", custom_result="Not Achieved"), "Red"),
			(goal(status="Closed"), "Green"),
			(goal(status="Archived"), "Green"),
			(goal(status="In Progress", custom_result="Not Achieved"), "Red"),
			(goal(end_date=None), "Green"),
			(goal(custom_target_value=0), "Green"),
			(goal(end_date=D(2027, 2, 14), progress=99), "Red"),
			(goal(start_date=None, progress=0), "Green"),
			(goal(progress=50), "Green"),
			(goal(progress=35), "Amber"),
			(goal(progress=29), "Red"),
		]
		for row, colour in cases:
			self.assertEqual(scoring.rag(row, today, amber=20), colour, dict(row))

	def test_reminder_day_capped(self):
		from future.hr.performance.policy import SETTINGS

		doc = frappe.get_single(SETTINGS)
		for day in (0, 1, 28):
			doc.goal_update_reminder_day = day
			doc.validate_goal_reminder_day()
		for day in (29, 31, -1):
			doc.goal_update_reminder_day = day
			with self.assertRaises(frappe.ValidationError, msg=day):
				doc.validate_goal_reminder_day()

	def test_rag_open_by_time(self):
		today = D(2027, 2, 15)
		self.assertEqual(scoring.rag(goal(progress=50), today), "Green")
		self.assertEqual(scoring.rag(goal(progress=35), today), "Amber")
		self.assertEqual(scoring.rag(goal(progress=29), today), "Red")
		frappe.db.set_single_value(policy.SETTINGS, "goal_amber_gap", 10)
		self.addCleanup(frappe.db.set_single_value, policy.SETTINGS, "goal_amber_gap", 20)
		self.assertEqual(scoring.rag(goal(progress=35), today), "Red")

	def test_rag_past_deadline(self):
		yesterday = D(2027, 4, 1)
		self.assertEqual(scoring.rag(goal(progress=99), yesterday), "Red")

	def test_rag_without_target_or_dates(self):
		today = D(2027, 2, 15)
		self.assertEqual(scoring.rag(goal(custom_target_value=0), today), "Green")
		self.assertEqual(scoring.rag(goal(end_date=None), today), "Green")
		self.assertEqual(scoring.achievement(goal(custom_target_value=0)), 0.0)

	def test_score_weighted(self):
		goals = [
			goal(custom_weight=30, custom_achieved_value=100),
			goal(custom_weight=70, custom_achieved_value=50),
		]
		self.assertEqual(scoring.score(goals), {"score": 65.0, "weight_total": 100, "count": 2})

	def test_score_unweighted_average(self):
		goals = [goal(custom_achieved_value=100), goal(custom_achieved_value=50)]
		self.assertEqual(scoring.score(goals)["score"], 75.0)
		mixed = [goal(custom_weight=40, custom_achieved_value=80), goal(custom_achieved_value=10)]
		self.assertEqual(scoring.score(mixed)["score"], 80.0)
		self.assertIsNone(scoring.score([])["score"])

	def test_result_for(self):
		self.assertEqual(scoring.result_for(20, 20), "Achieved")
		self.assertEqual(scoring.result_for(19.99, 20), "Not Achieved")
		self.assertEqual(scoring.result_for(0, 0), "Achieved")

	def test_quarter_bounds(self):
		self.assertEqual(scoring.quarter_bounds(D(2027, 2, 15)), (D(2027, 1, 1), D(2027, 3, 31)))
		self.assertEqual(scoring.quarter_bounds(D(2027, 12, 31)), (D(2027, 10, 1), D(2027, 12, 31)))

	def test_settings_defaults(self):
		originals = {f: frappe.db.get_single_value(policy.SETTINGS, f) for f in NINE}

		def restore():
			for field, value in originals.items():
				frappe.db.set_single_value(policy.SETTINGS, field, value)
			frappe.clear_document_cache(policy.SETTINGS, policy.SETTINGS)

		self.addCleanup(restore)
		for field in NINE:
			frappe.db.set_single_value(policy.SETTINGS, field, "")
		policy.store_defaults()
		s = policy.settings()
		self.assertEqual(s.goal_setter_roles, f"HR Manager\n{s.performance_management_role}")
		self.assertEqual(s.goal_rm_hod_assign, 0)
		self.assertEqual(s.goal_management_hods_only, 1)
		self.assertEqual(s.goal_weight_rule, "Warn")
		self.assertEqual(s.goal_amber_gap, 20)
		self.assertEqual(s.goal_update_reminder_day, 0)  # off until HR sets a day (2026-12-19)
		self.assertEqual(s.mrf_verifier_role, "HR Manager")
		self.assertEqual(s.mrf_director_approval, 1)
		self.assertFalse(s.mrf_hr_department)
