import json
import unittest.mock

import frappe
from frappe.utils import add_days, formatdate, getdate, today

from future.hr.performance import daily, desk, flow
from future.hr.performance.tests.utils import (
	DEMO_QUALITATIVE,
	DEMO_QUANTITATIVE,
	PerformanceTestCase,
	demo_rows,
	private_file,
)

REPORT = "/private/files/perftest-self-report.pdf"
APPRAISER_DOC = "/private/files/perftest-appraiser.pdf"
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
# indicator -> (self rating, appraiser rating), the client's demo
DEMO = {i: (s, a) for i, _w, s, a in (*DEMO_QUANTITATIVE, *DEMO_QUALITATIVE)}


class TestFlow(PerformanceTestCase):
	def setUp(self):
		super().setUp()
		self._org()
		self.set_settings(performance_enabled=1, appraisal_reminder_days=3)
		self.template = self._template("Flow")
		self._open_cycle(self.emp, self.rm_emp)
		# the reports each one uploads (the flow takes only the caller's own private files)
		for user in (self.emp_user, self.other_user):
			private_file(user, REPORT)
		private_file(self.rm_user, APPRAISER_DOC)

	# helpers

	def _open_cycle(self, *employees, status="In Progress", start=-10, end=10):
		"""The cycle's appraisees and window, written directly (no on_update hook)."""
		cycle = frappe.get_doc("Appraisal Cycle", self.cycle)
		cycle.set("appraisees", [{"employee": e} for e in employees])
		cycle.start_date = add_days(today(), start)
		cycle.end_date = add_days(today(), end)
		cycle.flags.ignore_validate = True
		cycle.db_update()
		cycle.update_children()
		frappe.db.set_value("Appraisal Cycle", self.cycle, "status", status)

	def _scorecard(self, employee=None):
		flow.create_scorecards(self.cycle)
		return frappe.db.get_value(
			"Performance Appraisal", {"employee": employee or self.emp, "appraisal_cycle": self.cycle}
		)

	def _doc(self, name):
		return frappe.get_doc("Performance Appraisal", name)

	def _ratings(self, name, which):
		col = 0 if which == "self" else 1
		return {row.name: DEMO[row.indicator][col] for row in self._doc(name).rows}

	def _self_submitted(self, name):
		frappe.set_user(self.emp_user)
		flow.save_self(name, self._ratings(name, "self"), SELF_COMMENTS, REPORT)
		flow.submit_self(name)
		frappe.set_user("Administrator")

	def _appraiser_submitted(self, name):
		self._self_submitted(name)
		frappe.set_user(self.rm_user)
		flow.save_appraiser(name, self._ratings(name, "appraiser"), APPRAISER_COMMENTS, None)
		flow.submit_appraiser(name)
		frappe.set_user("Administrator")

	def _messages(self, user, name=None):
		filters = {"to_user": user}
		if name:
			filters["reference_document_name"] = name
		return frappe.get_all("PWA Notification", filters, pluck="message", order_by="creation")

	def _reminders(self, user, name, subject):
		return [m for m in self._messages(user, name) if m == subject]

	# tests

	def test_create_scorecards_from_cycle_idempotent(self):
		result = flow.create_scorecards(self.cycle)
		self.assertEqual(len(result["created"]), 2)
		self.assertEqual(result["no_template"], [])
		name = frappe.db.get_value("Performance Appraisal", {"employee": self.emp})
		doc = self._doc(name)
		self.assertEqual(doc.status, "Not Started")
		self.assertEqual(doc.template, self.template.name)
		self.assertEqual(doc.appraiser, self.rm_emp)
		self.assertEqual(doc.appraiser_user, self.rm_user)
		self.assertEqual(
			[(r.section, r.indicator, r.weight) for r in doc.rows],
			[(r.section, r.indicator, r.weight) for r in self.template.rows],
		)
		self.assertTrue(all(not r.self_rating and not r.appraiser_rating for r in doc.rows))
		# a second run creates nothing more
		again = flow.create_scorecards(self.cycle)
		self.assertEqual(again["created"], [])
		self.assertEqual(frappe.db.count("Performance Appraisal", {"appraisal_cycle": self.cycle}), 2)
		# the cycle going In Progress creates the scorecards of new appraisees
		frappe.db.set_value("Appraisal Cycle", self.cycle, "status", "Not Started")
		cycle = frappe.get_doc("Appraisal Cycle", self.cycle)
		cycle.append("appraisees", {"employee": self.hod_emp})
		cycle.status = "In Progress"
		cycle.save(ignore_permissions=True)
		self.assertTrue(frappe.db.exists("Performance Appraisal", {"employee": self.hod_emp}))
		self.assertEqual(frappe.db.count("Performance Appraisal", {"appraisal_cycle": self.cycle}), 3)

	def test_desk_create_scorecards_queued_for_hr_only(self):
		frappe.set_user(self.rm_user)
		with self.assertRaises(frappe.PermissionError):
			desk.create_scorecards(self.cycle)
		frappe.set_user(self.hr_user)
		frappe.local.message_log = []
		with unittest.mock.patch("frappe.publish_realtime") as realtime:
			desk.create_scorecards(self.cycle)  # the job runs at once in tests
		frappe.set_user("Administrator")
		self.assertIn("being created", json.dumps(frappe.local.message_log))
		self.assertEqual(frappe.db.count("Performance Appraisal", {"appraisal_cycle": self.cycle}), 2)
		# the result goes to the HR user's open Desk
		shown = [c for c in realtime.call_args_list if c.args[0] == "msgprint"]
		self.assertEqual(len(shown), 1)
		self.assertEqual(shown[0].kwargs["user"], self.hr_user)
		self.assertIn("2 scorecard(s) created", shown[0].args[1]["message"])

	def test_boot_carries_feature_switches(self):
		for performance, goals in ((1, 0), (0, 1)):
			self.set_settings(performance_enabled=performance, goals_enabled=goals)
			boot = frappe._dict()
			desk.boot_session(boot)
			self.assertEqual((boot.performance_enabled, boot.goals_enabled), (performance, goals))

	def test_employee_without_template_reported(self):
		frappe.db.set_value("Employee", self.rm_emp, "designation", None)
		result = flow.create_scorecards(self.cycle)
		self.assertEqual(result["no_template"], [self.rm_emp])
		self.assertEqual(len(result["created"]), 1)
		self.assertFalse(frappe.db.exists("Performance Appraisal", {"employee": self.rm_emp}))

	def test_no_rm_no_hod_creates_without_appraiser_and_hr_sets_it(self):
		self._open_cycle(self.other_emp)
		result = flow.create_scorecards(self.cycle)
		self.assertEqual(result["no_appraiser"], [self.other_emp])
		name = result["created"][0]
		self.assertFalse(self._doc(name).appraiser)
		# only HR sets it, never to the appraisee
		frappe.set_user(self.rm_user)
		with self.assertRaises(frappe.PermissionError):
			flow.set_appraiser(name, self.rm_emp)
		frappe.set_user(self.hr_user)
		with self.assertRaises(frappe.ValidationError):
			flow.set_appraiser(name, self.other_emp)
		# not one who has left or has no user to sign in with
		no_user = self._emp("Nouser")
		frappe.db.set_value("Employee", self.hod_emp, "status", "Left")
		for employee in (self.hod_emp, no_user):
			with self.assertRaises(frappe.ValidationError, msg=employee):
				flow.set_appraiser(name, employee)
		self.assertFalse(self._doc(name).appraiser)
		flow.set_appraiser(name, self.rm_emp)
		doc = self._doc(name)
		self.assertEqual(doc.appraiser, self.rm_emp)
		self.assertEqual(doc.appraiser_user, self.rm_user)

	def test_self_submit_requires_all_rows_comments_and_report(self):
		name = self._scorecard()
		ratings = self._ratings(name, "self")
		first = next(iter(ratings))
		frappe.set_user(self.emp_user)
		flow.save_self(name, {first: ratings[first]}, {}, None)
		with self.assertRaisesRegex(frappe.ValidationError, "[Rr]ate every"):
			flow.submit_self(name)
		flow.save_self(name, ratings, {}, None)
		with self.assertRaisesRegex(frappe.ValidationError, "Key Achievements"):
			flow.submit_self(name)
		flow.save_self(name, {}, SELF_COMMENTS, None)
		with self.assertRaisesRegex(frappe.ValidationError, "[Rr]eport"):
			flow.submit_self(name)
		# a rating outside 1-5 and an unknown row are refused
		with self.assertRaises(frappe.ValidationError):
			flow.save_self(name, {first: 6}, {}, None)
		# a fraction is refused, not cut down to a whole number
		before = self._doc(name).rows[0].self_rating
		for bad in (3.7, "3.7", "x"):
			with self.assertRaises(frappe.ValidationError, msg=bad):
				flow.save_self(name, {first: bad}, {}, None)
		self.assertEqual(self._doc(name).rows[0].self_rating, before)
		flow.save_self(name, {first: "4"}, {}, None)
		flow.save_self(name, {first: 4.0}, {}, None)
		self.assertEqual(self._doc(name).rows[0].self_rating, 4)
		with self.assertRaises(frappe.ValidationError):
			flow.save_self(name, {"no-such-row": 3}, {}, None)
		flow.save_self(name, {}, {}, REPORT)
		flow.submit_self(name)
		doc = self._doc(name)
		self.assertEqual(doc.status, "Self Submitted")
		self.assertTrue(doc.self_submitted_on)
		self.assertEqual(doc.self_key_achievements, SELF_COMMENTS["key_achievements"])
		self.assertEqual(doc.self_report, REPORT)
		# no more edits after submitting
		with self.assertRaises(frappe.ValidationError):
			flow.save_self(name, ratings, {}, None)
		with self.assertRaises(frappe.ValidationError):
			flow.submit_self(name)

	def test_report_must_be_callers_own_private_file(self):
		name = self._scorecard()
		mine = "/private/files/perftest-mine.pdf"
		theirs = "/private/files/perftest-theirs.pdf"
		public = "/files/perftest-public.pdf"
		elsewhere = "/private/files/perftest-elsewhere.pdf"
		private_file(self.emp_user, mine)
		private_file(self.other_user, theirs)
		private_file(self.emp_user, elsewhere, ("Employee", self.emp))
		frappe.db.set_value("File", private_file(self.emp_user, public), "is_private", 0)
		frappe.set_user(self.emp_user)
		for url in (theirs, public, elsewhere, "/private/files/perftest-none.pdf"):
			with self.assertRaises(frappe.ValidationError, msg=url):
				flow.save_self(name, {}, {}, url)
		self.assertFalse(self._doc(name).self_report)
		flow.save_self(name, {}, {}, mine)
		self.assertEqual(self._doc(name).self_report, mine)
		# attached to the appraisal on save, so its other readers (the appraiser, HR) can open it
		file = frappe.get_doc("File", {"file_url": mine, "owner": self.emp_user})
		self.assertEqual((file.attached_to_doctype, file.attached_to_name), ("Performance Appraisal", name))
		# one already on this appraisal, and the stored value resent, are fine
		on_this = "/private/files/perftest-on-this.pdf"
		private_file(self.emp_user, on_this, ("Performance Appraisal", name))
		flow.save_self(name, {}, {}, on_this)
		flow.save_self(name, {}, {}, on_this)
		self.assertEqual(self._doc(name).self_report, on_this)
		self._self_submitted(name)
		# the appraiser cannot attach the appraisee's file either
		frappe.set_user(self.rm_user)
		with self.assertRaises(frappe.ValidationError):
			flow.save_appraiser(name, {}, {}, mine)
		flow.save_appraiser(name, {}, {}, APPRAISER_DOC)
		frappe.set_user("Administrator")
		self.assertEqual(self._doc(name).appraiser_document, APPRAISER_DOC)
		self.assertTrue(frappe.has_permission("File", "read", doc=file, user=self.rm_user))

	def test_window_closed_refuses_save(self):
		name = self._scorecard()
		ratings = self._ratings(name, "self")
		self.assertTrue(flow.window_open(self._doc(name)))
		for status, start, end in (
			("In Progress", -10, -1),  # ended
			("In Progress", 1, 10),  # not yet started
			("Not Started", -10, 10),
			("Completed", -10, 10),
		):
			self._open_cycle(self.emp, self.rm_emp, status=status, start=start, end=end)
			self.assertFalse(flow.window_open(self._doc(name)))
			frappe.set_user(self.emp_user)
			with self.assertRaisesRegex(frappe.ValidationError, "[Ww]indow"):
				flow.save_self(name, ratings, SELF_COMMENTS, REPORT)
			frappe.set_user("Administrator")
		# the last day still counts
		self._open_cycle(self.emp, self.rm_emp, start=-10, end=0)
		self.assertTrue(flow.window_open(self._doc(name)))

	def test_appraiser_only_after_self_submit_and_only_the_appraiser(self):
		name = self._scorecard()
		ratings = self._ratings(name, "appraiser")
		frappe.set_user(self.rm_user)
		with self.assertRaisesRegex(frappe.ValidationError, "Self Submitted"):
			flow.save_appraiser(name, ratings, APPRAISER_COMMENTS, None)
		self._self_submitted(name)
		for user in (self.emp_user, self.other_user, self.hod_user):
			frappe.set_user(user)
			with self.assertRaises(frappe.PermissionError):
				flow.save_appraiser(name, ratings, APPRAISER_COMMENTS, None)
			with self.assertRaises(frappe.PermissionError):
				flow.submit_appraiser(name)
		frappe.set_user(self.rm_user)
		first = next(iter(ratings))
		flow.save_appraiser(name, {first: ratings[first]}, {}, APPRAISER_DOC)
		with self.assertRaisesRegex(frappe.ValidationError, "[Rr]ate every"):
			flow.submit_appraiser(name)
		flow.save_appraiser(name, ratings, {}, None)
		with self.assertRaisesRegex(frappe.ValidationError, "Key Achievements"):
			flow.submit_appraiser(name)
		flow.save_appraiser(name, {}, APPRAISER_COMMENTS, None)
		flow.submit_appraiser(name)
		doc = self._doc(name)
		self.assertEqual(doc.status, "Appraiser Submitted")
		self.assertTrue(doc.appraiser_submitted_on)
		self.assertEqual(doc.appraiser_document, APPRAISER_DOC)
		self.assertEqual(doc.appraiser_training_required, APPRAISER_COMMENTS["training_required"])
		# the self ratings are untouched by the appraiser
		self.assertEqual({r.name: r.self_rating for r in doc.rows}, self._ratings(name, "self"))
		with self.assertRaises(frappe.ValidationError):
			flow.save_appraiser(name, ratings, {}, None)

	def test_other_employee_refused(self):
		name = self._scorecard()
		ratings = self._ratings(name, "self")
		for user in (self.other_user, self.rm_user, self.hr_user):
			frappe.set_user(user)
			with self.assertRaises(frappe.PermissionError):
				flow.save_self(name, ratings, SELF_COMMENTS, REPORT)
			with self.assertRaises(frappe.PermissionError):
				flow.submit_self(name)
		self.assertTrue(all(not r.self_rating for r in self._doc(name).rows))

	def test_totals_saved_match_scoring(self):
		name = self._scorecard()
		self._appraiser_submitted(name)
		doc = self._doc(name)
		self.assertEqual((doc.self_quantitative, doc.self_qualitative, doc.self_overall), (84.0, 88.0, 86.0))
		self.assertEqual(
			(doc.appraiser_quantitative, doc.appraiser_qualitative, doc.appraiser_overall),
			(72.0, 75.0, 73.5),
		)
		self.assertEqual(doc.rows[0].self_score, 12.0)
		self.assertEqual(doc.rows[0].appraiser_score, 9.0)
		# the same numbers as the demo rows through scoring
		self.assertEqual(sum(r.self_score for r in doc.rows if r.section == "Quantitative"), 84.0)
		self.assertEqual(len(doc.rows), len(demo_rows()))

	def test_send_back_to_employee_and_appraiser_needs_reason(self):
		name = self._scorecard()
		self._appraiser_submitted(name)
		frappe.set_user(self.rm_user)
		with self.assertRaises(frappe.PermissionError):
			flow.send_back(name, "appraiser", "Recheck")
		frappe.set_user(self.hr_user)
		with self.assertRaisesRegex(frappe.ValidationError, "[Rr]eason"):
			flow.send_back(name, "appraiser", "  ")
		with self.assertRaises(frappe.ValidationError):
			flow.send_back(name, "manager", "Recheck")
		flow.send_back(name, "appraiser", "Recheck row 3")
		doc = self._doc(name)
		self.assertEqual(doc.status, "Self Submitted")
		self.assertEqual(doc.sent_back_reason, "Recheck row 3")
		# the appraiser can rate again
		frappe.set_user(self.rm_user)
		flow.save_appraiser(name, self._ratings(name, "appraiser"), {}, None)
		# back to the employee, who can edit again
		frappe.set_user(self.hr_user)
		flow.send_back(name, "employee", "Attach the full report")
		self.assertEqual(self._doc(name).status, "Not Started")
		frappe.set_user(self.emp_user)
		flow.save_self(name, {}, {"training_required": "Excel"}, REPORT)
		flow.submit_self(name)
		self.assertEqual(self._doc(name).status, "Self Submitted")
		# nothing to send back before the employee submits
		frappe.set_user(self.hr_user)
		flow.send_back(name, "employee", "Again")
		with self.assertRaises(frappe.ValidationError):
			flow.send_back(name, "employee", "Again")
		with self.assertRaises(frappe.ValidationError):
			flow.send_back(name, "appraiser", "Again")

	def test_complete_by_hr_only(self):
		name = self._scorecard()
		self._self_submitted(name)
		frappe.set_user(self.hr_user)
		with self.assertRaisesRegex(frappe.ValidationError, "Appraiser Submitted"):
			flow.complete(name, "Good year")
		self._appraiser_submitted_from_self(name)
		for user in (self.rm_user, self.emp_user, self.mgmt_user):
			frappe.set_user(user)
			with self.assertRaises(frappe.PermissionError):
				flow.complete(name, "Good year")
		frappe.set_user(self.hr_user)
		with self.assertRaisesRegex(frappe.ValidationError, "[Rr]emarks"):
			flow.complete(name, "")
		flow.complete(name, "Good year")
		doc = self._doc(name)
		self.assertEqual(doc.status, "Completed")
		self.assertEqual(doc.hr_remarks, "Good year")
		self.assertTrue(doc.completed_on)
		with self.assertRaises(frappe.ValidationError):
			flow.complete(name, "Again")
		with self.assertRaises(frappe.ValidationError):
			flow.send_back(name, "employee", "Late")
		with self.assertRaises(frappe.ValidationError):
			flow.set_appraiser(name, self.hod_emp)

	def _appraiser_submitted_from_self(self, name):
		frappe.set_user(self.rm_user)
		flow.save_appraiser(name, self._ratings(name, "appraiser"), APPRAISER_COMMENTS, None)
		flow.submit_appraiser(name)
		frappe.set_user("Administrator")

	def test_hr_desk_save_after_flow_timestamps(self):
		"""Task 1 review: a Datetime set by the flow must not read as changed in a plain Desk save."""
		name = self._scorecard()
		self._self_submitted(name)
		frappe.set_user(self.hr_user)
		# what the Desk form sends back: the document as JSON
		sent = json.loads(frappe.as_json(self._doc(name).as_dict()))
		sent["hr_remarks"] = "Seen"
		doc = frappe.get_doc(sent)
		doc.save()
		self.assertEqual(self._doc(name).hr_remarks, "Seen")
		self.assertEqual(self._doc(name).status, "Self Submitted")

	def test_notifications_sent_at_each_step(self):
		# the cycle going In Progress opens the window for every appraisee
		frappe.db.set_value("Appraisal Cycle", self.cycle, "status", "Not Started")
		cycle = frappe.get_doc("Appraisal Cycle", self.cycle)
		cycle.status = "In Progress"
		cycle.save(ignore_permissions=True)
		name = frappe.db.get_value("Performance Appraisal", {"employee": self.emp})
		self.assertEqual(self._messages(self.emp_user, name), [f"Your appraisal is open: {self.cycle}"])
		self.assertEqual(self._messages(self.rm_user, name), [])
		self._self_submitted(name)
		emp_name = self._doc(name).employee_name
		self.assertEqual(
			self._messages(self.rm_user, name), [f"Appraisal ready for your evaluation: {emp_name}"]
		)
		self._appraiser_submitted_from_self(name)
		self.assertIn(f"Appraisal evaluated: {emp_name}", self._messages(self.hr_user, name))
		frappe.set_user(self.hr_user)
		flow.send_back(name, "appraiser", "Recheck")
		self.assertEqual(self._messages(self.rm_user, name)[-1], "Appraisal sent back: Recheck")
		self._appraiser_submitted_from_self(name)
		frappe.set_user(self.hr_user)
		flow.send_back(name, "employee", "Add report")
		self.assertEqual(self._messages(self.emp_user, name)[-1], "Appraisal sent back: Add report")
		self._appraiser_submitted(name)
		frappe.set_user(self.hr_user)
		flow.complete(name, "Done")
		self.assertEqual(self._messages(self.emp_user, name)[-1], "Your appraisal is complete")
		# the appraisee never hears the appraiser's or HR's steps beyond these
		self.assertEqual(
			self._messages(self.emp_user, name),
			[
				f"Your appraisal is open: {self.cycle}",
				"Appraisal sent back: Add report",
				"Your appraisal is complete",
			],
		)

	def test_daily_reminder_once(self):
		self._open_cycle(self.emp, self.rm_emp, self.other_emp, end=3)
		flow.create_scorecards(self.cycle)
		mine = frappe.db.get_value("Performance Appraisal", {"employee": self.emp})
		other = frappe.db.get_value("Performance Appraisal", {"employee": self.other_emp})
		frappe.set_user(self.hr_user)
		flow.set_appraiser(other, self.hod_emp)
		frappe.set_user(self.other_user)
		flow.save_self(other, self._ratings(other, "self"), SELF_COMMENTS, REPORT)
		flow.submit_self(other)
		frappe.set_user("Administrator")
		subject = f"Appraisal due by {formatdate(add_days(today(), 3))}"
		daily.run()
		daily.run()  # the same day again: nothing new
		self.assertEqual(self._reminders(self.emp_user, mine, subject), [subject])
		self.assertEqual(self._reminders(self.hod_user, other, subject), [subject])
		# the submitted employee is not reminded; neither is an appraiser with nothing pending
		self.assertNotIn(subject, self._messages(self.other_user, other))
		self.assertNotIn(subject, self._messages(self.rm_user, mine))
		# another day, not N days before the end: no reminder
		frappe.db.delete("PWA Notification", {"reference_document_name": ("in", [mine, other])})
		self.assertEqual(daily.run(add_days(today(), 1)), {"reminded": 0})
		self.assertEqual(self._messages(self.emp_user, mine), [])
		# with that notification gone, a run on the reminder day sends it again
		self.assertEqual(daily.run(getdate(today())), {"reminded": 2})
		self.assertEqual(self._messages(self.emp_user, mine), [subject])

	def test_disabled_feature_refuses(self):
		name = self._scorecard()
		self.set_settings(performance_enabled=0)
		frappe.set_user(self.emp_user)
		for call in (
			lambda: flow.save_self(name, {}, {}, None),
			lambda: flow.submit_self(name),
		):
			with self.assertRaisesRegex(frappe.PermissionError, "Not enabled"):
				call()
		frappe.set_user(self.rm_user)
		for call in (
			lambda: flow.save_appraiser(name, {}, {}, None),
			lambda: flow.submit_appraiser(name),
		):
			with self.assertRaisesRegex(frappe.PermissionError, "Not enabled"):
				call()
		frappe.set_user(self.hr_user)
		for call in (
			lambda: flow.create_scorecards(self.cycle),
			lambda: flow.send_back(name, "employee", "x"),
			lambda: flow.complete(name, "x"),
			lambda: flow.set_appraiser(name, self.hod_emp),
		):
			with self.assertRaisesRegex(frappe.PermissionError, "Not enabled"):
				call()
		frappe.set_user("Administrator")
		# the cycle still saves; it creates nothing and the daily job does nothing
		self._open_cycle(self.emp, self.rm_emp, self.hod_emp, status="Not Started", end=3)
		cycle = frappe.get_doc("Appraisal Cycle", self.cycle)
		cycle.status = "In Progress"
		cycle.save(ignore_permissions=True)
		self.assertFalse(frappe.db.exists("Performance Appraisal", {"employee": self.hod_emp}))
		self.assertEqual(daily.run(), {"reminded": 0})
		self.assertFalse([m for m in self._messages(self.emp_user, name) if m.startswith("Appraisal due")])
