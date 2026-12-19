import json

import frappe
from frappe.utils import add_days, today

from future.hr.performance import flow
from future.hr.performance.tests.utils import (
	DEMO_QUALITATIVE,
	DEMO_QUANTITATIVE,
	SETTINGS,
	PerformanceTestCase,
	private_file,
)
from future.mobile.connect import holidays, home
from future.mobile.connect import performance as api

REPORT = "/private/files/perftest-self-report.pdf"
SELF_COMMENTS = {
	"key_achievements": "Closed 40 admissions",
	"areas_for_improvement": "CRM discipline",
	"training_required": "Negotiation",
}
APPRAISER_COMMENTS = {
	"key_achievements": "Strong conversions",
	"areas_for_improvement": "Reporting",
	"training_required": "CRM refresher",
}
DEMO = {i: (s, a) for i, _w, s, a in (*DEMO_QUANTITATIVE, *DEMO_QUALITATIVE)}


class TestConnectPerformance(PerformanceTestCase):
	def setUp(self):
		super().setUp()
		self._org()
		self.set_settings(performance_enabled=1)
		self._template("Connect")
		cycle = frappe.get_doc("Appraisal Cycle", self.cycle)
		cycle.set("appraisees", [{"employee": self.emp}])
		cycle.start_date = add_days(today(), -10)
		cycle.end_date = add_days(today(), 10)
		cycle.flags.ignore_validate = True
		cycle.db_update()
		cycle.update_children()
		frappe.db.set_value("Appraisal Cycle", self.cycle, "status", "In Progress")
		flow.create_scorecards(self.cycle)
		self.name = frappe.db.get_value("Performance Appraisal", {"employee": self.emp})
		private_file(self.emp_user, REPORT)

	# helpers

	def as_user(self, user, fn, *args, **kwargs):
		frappe.set_user(user)
		try:
			return fn(*args, **kwargs)
		finally:
			frappe.set_user("Administrator")

	def _ratings(self, which):
		col = 0 if which == "self" else 1
		rows = frappe.get_doc("Performance Appraisal", self.name).rows
		return {row.name: DEMO[row.indicator][col] for row in rows}

	def _self_submitted(self):
		self.as_user(
			self.emp_user, api.save, self.name, json.dumps(self._ratings("self")), SELF_COMMENTS, REPORT
		)
		self.as_user(self.emp_user, api.submit, self.name)

	def _appraiser_submitted(self):
		self._self_submitted()
		self.as_user(
			self.rm_user, api.evaluate, self.name, self._ratings("appraiser"), APPRAISER_COMMENTS, None
		)
		self.as_user(self.rm_user, api.submit_evaluation, self.name)

	# tests

	def test_mine_hides_appraiser_until_completed(self):
		self._appraiser_submitted()
		out = self.as_user(self.emp_user, api.mine)
		self.assertTrue(out["window_open"])
		self.assertEqual([r["value"] for r in out["ratings"]], [1, 2, 3, 4, 5])
		self.assertEqual(out["ratings"][2]["label"], "Meets Expectations")
		appraisal = out["appraisal"]
		self.assertEqual(appraisal["name"], self.name)
		self.assertEqual(appraisal["status"], "Appraiser Submitted")
		self.assertFalse(appraisal["appraiser_visible"])
		self.assertIsNone(appraisal["appraiser_review"])
		self.assertTrue(
			all(r["appraiser_rating"] is None and r["appraiser_score"] is None for r in appraisal["rows"])
		)
		self.assertTrue(all(r["self_rating"] for r in appraisal["rows"]))
		self.assertEqual(appraisal["self_review"]["key_achievements"], SELF_COMMENTS["key_achievements"])
		self.assertNotIn("Strong conversions", json.dumps(out))
		# the same through get
		self.assertIsNone(self.as_user(self.emp_user, api.get, self.name)["appraiser_review"])
		# the appraiser sees their own ratings
		seen = self.as_user(self.rm_user, api.get, self.name)
		self.assertEqual(seen["appraiser_review"]["key_achievements"], "Strong conversions")
		# the setting shows them before Completed
		self.set_settings(appraisal_show_appraiser_before_completed=1)
		shown = self.as_user(self.emp_user, api.mine)["appraisal"]
		self.assertTrue(shown["appraiser_visible"])
		self.assertEqual(
			shown["appraiser_review"]["overall"],
			frappe.db.get_value("Performance Appraisal", self.name, "appraiser_overall"),
		)
		self.set_settings(appraisal_show_appraiser_before_completed=0)
		# Completed: shown, and in the history
		self.as_user(self.hr_user, flow.complete, self.name, "Well done")
		done = self.as_user(self.emp_user, api.mine)["appraisal"]
		self.assertTrue(done["appraiser_visible"])
		self.assertTrue(all(r["appraiser_rating"] for r in done["rows"]))
		self.assertEqual(done["hr_remarks"], "Well done")
		history = self.as_user(self.emp_user, api.history)
		self.assertEqual([h["name"] for h in history], [self.name])
		self.assertEqual(history[0]["appraiser_overall"], done["appraiser_review"]["overall"])

	def test_save_submit_round_trip(self):
		empty = self.as_user(self.emp_user, api.mine)["appraisal"]
		self.assertEqual(empty["status"], "Not Started")
		self.assertTrue(empty["can_edit"])
		self.assertEqual(len(empty["rows"]), len(DEMO))
		first = empty["rows"][0]
		saved = self.as_user(
			self.emp_user, api.save, self.name, {first["name"]: 4}, {"key_achievements": "x"}, None
		)
		self.assertEqual(saved["rows"][0]["self_rating"], 4)
		self.assertEqual(saved["rows"][0]["self_score"], 4 / 5 * first["weight"])
		self.assertEqual(saved["self_review"]["key_achievements"], "x")
		self.assertEqual(saved["self_review"]["quantitative"], round(4 / 5 * first["weight"], 2))
		# submitting needs everything
		with self.assertRaises(frappe.ValidationError):
			self.as_user(self.emp_user, api.submit, self.name)
		self._self_submitted()
		after = self.as_user(self.emp_user, api.get, self.name)
		self.assertEqual(after["status"], "Self Submitted")
		self.assertFalse(after["can_edit"])
		self.assertEqual(after["self_review"]["report"], REPORT)
		with self.assertRaises(frappe.ValidationError):
			self.as_user(self.emp_user, api.save, self.name, {}, {"key_achievements": "late"}, None)

	def test_evaluations_only_mine(self):
		self.assertEqual(self.as_user(self.rm_user, api.evaluations), [])
		self._self_submitted()
		rows = self.as_user(self.rm_user, api.evaluations)
		self.assertEqual([r["name"] for r in rows], [self.name])
		self.assertEqual(rows[0]["employee"], self.emp)
		self.assertEqual(self.as_user(self.hod_user, api.evaluations), [])
		self.assertEqual(self.as_user(self.emp_user, api.evaluations), [])
		view = self.as_user(self.rm_user, api.get, self.name)
		self.assertTrue(view["can_evaluate"])
		self.assertTrue(all(r["self_rating"] for r in view["rows"]))
		self.as_user(
			self.rm_user, api.evaluate, self.name, self._ratings("appraiser"), APPRAISER_COMMENTS, None
		)
		done = self.as_user(self.rm_user, api.submit_evaluation, self.name)
		self.assertEqual(done["status"], "Appraiser Submitted")
		self.assertFalse(done["can_evaluate"])
		self.assertEqual(self.as_user(self.rm_user, api.evaluations), [])

	def test_other_employee_403(self):
		self._self_submitted()
		for fn, args in (
			(api.get, (self.name,)),
			(api.save, (self.name, {}, {}, None)),
			(api.submit, (self.name,)),
			(api.evaluate, (self.name, {}, {}, None)),
			(api.submit_evaluation, (self.name,)),
		):
			with self.assertRaises(frappe.PermissionError, msg=fn.__name__):
				self.as_user(self.other_user, fn, *args)
		# the appraisee cannot evaluate themself
		with self.assertRaises(frappe.PermissionError):
			self.as_user(self.emp_user, api.evaluate, self.name, {}, {}, None)
		self.assertIsNone(self.as_user(self.other_user, api.mine)["appraisal"])
		self.assertEqual(self.as_user(self.other_user, api.history), [])

	def test_disabled_403(self):
		self.set_settings(performance_enabled=0)
		for fn, args in (
			(api.mine, ()),
			(api.history, ()),
			(api.evaluations, ()),
			(api.get, (self.name,)),
		):
			with self.assertRaises(frappe.PermissionError, msg=fn.__name__) as caught:
				self.as_user(self.emp_user, fn, *args)
			self.assertIn("Not enabled", str(caught.exception))


class TestServicesFlags(PerformanceTestCase):
	def setUp(self):
		super().setUp()
		self._org()
		self.requester_user = self._user("Requester", ("Employee", "MRF Requester"))
		self._emp("Requester", self.requester_user, department=self.other_dept)
		self.set_settings(mrf_requester_role="MRF Requester")

	def flags(self, user):
		frappe.set_user(user)
		try:
			return home.services(user)
		finally:
			frappe.set_user("Administrator")

	def test_services_flags_by_role_and_setting(self):
		keys = {
			"performance",
			"team_performance",
			"goals",
			"team_goals",
			"mrf",
			"mrf_approve",
			"jobs",
			"referral",
		}
		# jobs, referrals and holidays have their own switches: pinned here, so only the three move
		stored = {f: frappe.db.get_single_value(SETTINGS, f) for f in ("jobs_enabled", "referrals_enabled")}
		self.addCleanup(self.set_settings, **stored)  # the base class restores every value as well
		self.set_settings(jobs_enabled=0, referrals_enabled=0)
		off = {**dict.fromkeys(keys, False), "holidays": holidays.enabled()}
		self.set_settings(performance_enabled=0, goals_enabled=0, mrf_enabled=0)
		for user in (self.emp_user, self.rm_user, self.hod_user, self.hr_user):
			self.assertEqual(self.flags(user), off, user)
		self.set_settings(performance_enabled=1, goals_enabled=1, mrf_enabled=1)
		mine_only = {**off, "performance": True, "goals": True}
		team = {**mine_only, "team_performance": True, "team_goals": True}
		self.assertEqual(self.flags(self.emp_user), mine_only)
		self.assertEqual(self.flags(self.other_user), mine_only)
		self.assertEqual(self.flags(self.rm_user), team)  # reportees
		self.assertEqual(self.flags(self.hod_user), {**team, "mrf": True})  # HOD scope, raises MRFs
		self.assertEqual(self.flags(self.hr_user), team)
		self.assertEqual(self.flags(self.requester_user), {**mine_only, "mrf": True})
		# one feature off leaves the others
		self.set_settings(goals_enabled=0)
		self.assertEqual(
			self.flags(self.hod_user), {**team, "goals": False, "team_goals": False, "mrf": True}
		)
		# home.bootstrap carries them
		frappe.set_user(self.emp_user)
		try:
			self.assertEqual(home.bootstrap()["services"], {**off, "performance": True})
		finally:
			frappe.set_user("Administrator")
