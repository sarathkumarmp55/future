from unittest import mock

import frappe
from frappe.utils import add_days, add_months, getdate, today

from future.hr.tenure import daily, policy
from future.hr.tenure.tests.utils import DOMAIN, TenureTestCase


class TestTenureDaily(TenureTestCase):
	def setUp(self):
		super().setUp()
		self.set_types(
			["Employee", "Faculty"],
			["Trainee"],
			probation_months=6,
			trainee_default_months="6",
			tenure_enabled=1,
			tenure_start_from=add_days(today(), -60),
			tenure_review_lead_days=15,
			contract_review_lead_days=30,
		)
		self._org()
		# the site's own employees are not part of these tests
		self._real_employees = daily._employees
		patch = mock.patch.object(daily, "_employees", lambda: list(self.employees))
		patch.start()
		self.addCleanup(patch.stop)

	def tearDown(self):
		frappe.db.delete(
			"PWA Notification", {"message": ("like", "Tenure reviews:%"), "to_user": ("like", f"%{DOMAIN}")}
		)
		frappe.db.delete("PWA Notification", {"to_user": ("in", self.users)})
		# a reporting manager must outlive the people who report to them, or the tree delete fails
		frappe.db.set_value("Employee", {"name": ("in", self.employees)}, "reports_to", None)
		super().tearDown()
		frappe.db.commit()  # the job commits as it goes, so the clean-up must be committed too

	def _joined(self, first, milestone, **fields):
		"""An employee on probation whose milestone is the given date."""
		doj = add_months(getdate(milestone), -6)
		emp = self._emp(first, date_of_joining=doj, reports_to=self.rm_emp, **fields)
		self.assertEqual(policy.milestones(emp)[0].milestone_date, getdate(milestone))
		return emp

	def _reviews(self, employee, **filters):
		return frappe.get_all("Tenure Review", {"employee": employee, **filters}, pluck="name")

	def _notes(self, user, like="%"):
		return frappe.get_all(
			"PWA Notification", {"to_user": user, "message": ("like", like)}, pluck="message"
		)

	def test_review_created_lead_days_before(self):
		near = self._joined("Near", add_days(today(), 14))
		far = self._joined("Far", add_days(today(), 16))
		counts = daily.run()
		self.assertEqual(len(self._reviews(near)), 1)
		self.assertEqual(self._reviews(far), [])
		self.assertEqual(counts["created"], 1)

	def test_no_review_before_start_from(self):
		self.set_types(["Employee"], ["Trainee"], tenure_enabled=1, tenure_start_from=today())
		old = self._joined("Old", add_days(today(), -30))
		self.assertEqual(daily.run()["created"], 0)
		self.assertEqual(self._reviews(old), [])

	def test_daily_is_idempotent(self):
		emp = self._joined("Late", add_days(today(), -1))
		daily.create_review(emp, "Probation", add_days(today(), -1), day=add_days(today(), -1))
		first = daily.run()
		second = daily.run()
		self.assertEqual((first["created"], first["reminded"]), (0, 1))
		self.assertEqual(second, dict.fromkeys(second, 0))
		self.assertEqual(len(self._reviews(emp)), 1)
		self.assertEqual(len(self._notes(self.rm_user, "Reminder:%")), 1)
		self.assertEqual(len(self._notes(self.hr_manager, "Tenure reviews:%")), 1)

	def test_both_recommenders_missing_goes_to_hr(self):
		emp = self._emp("Nomgr", date_of_joining=add_months(add_days(today(), 5), -6))
		daily.run()
		review = frappe.get_doc("Tenure Review", self._reviews(emp)[0])
		self.assertEqual(review.status, "Pending HR Decision")
		self.assertEqual((review.rm_recommendation, review.hod_recommendation), ("Skipped", "Skipped"))
		self.assertEqual(
			self._notes(self.hr_manager, "No manager%"),
			["No manager could be reached for Nomgr Tenure's Probation review."],
		)

	def test_rm_notified_on_create(self):
		emp = self._joined("Rmnote", add_days(today(), 5))
		daily.run()
		review = frappe.get_doc("Tenure Review", self._reviews(emp)[0])
		self.assertEqual((review.rm_user, review.rm_recommendation), (self.rm_user, "Pending"))
		self.assertEqual(review.hod_recommendation, "Skipped")  # this employee has no department
		self.assertEqual(
			self._notes(self.rm_user),
			[f"Rmnote Tenure's Probation review is due on {frappe.utils.formatdate(review.milestone_date)}."],
		)

	def test_late_rm_reopens_rm_step(self):
		emp = self._emp("Late", date_of_joining=add_months(add_days(today(), 5), -6))
		daily.run()
		name = self._reviews(emp)[0]
		self.assertEqual(frappe.db.get_value("Tenure Review", name, "status"), "Pending HR Decision")
		frappe.db.set_value("Employee", emp, "reports_to", self.rm_emp)
		counts = daily.run()
		review = frappe.get_doc("Tenure Review", name)
		self.assertEqual(counts["reopened"], 1)
		self.assertEqual(
			(review.status, review.rm_user, review.rm_recommendation),
			("Open", self.rm_user, "Pending"),
		)
		self.assertEqual(len(self._notes(self.rm_user)), 1)

	def test_recommenders_frozen_after_first_recommendation(self):
		emp = self._joined("Frozen", add_days(today(), 5))
		daily.run()
		name = self._reviews(emp)[0]
		doc = frappe.get_doc("Tenure Review", name)
		doc.flags.from_flow = True
		doc.rm_recommendation = "Recommended"
		doc.save(ignore_permissions=True)
		other_user = self._user("Other")
		other = self._emp("Other", other_user)
		frappe.db.set_value("Employee", emp, "reports_to", other)
		daily.run()
		review = frappe.get_doc("Tenure Review", name)
		self.assertEqual((review.rm_user, review.rm_recommendation), (self.rm_user, "Recommended"))

	def test_changed_trainee_period_replaces_review(self):
		emp = self._emp(
			"Trainee",
			date_of_joining=add_months(add_days(today(), 5), -6),
			employment_type="Trainee",
			reports_to=self.rm_emp,
		)
		daily.run()
		old = self._reviews(emp)[0]
		frappe.db.set_value("Employee", emp, "custom_trainee_period_months", "3")
		frappe.db.set_value("Employee", emp, "date_of_joining", add_months(add_days(today(), 6), -3))
		counts = daily.run()
		self.assertEqual((counts["cancelled"], counts["replaced"], counts["created"]), (1, 1, 0))
		self.assertEqual(frappe.db.get_value("Tenure Review", old, "status"), "Cancelled")
		self.assertIn("Milestone date changed", frappe.db.get_value("Tenure Review", old, "cancel_reason"))
		live = self._reviews(emp, status=("!=", "Cancelled"))
		self.assertEqual(len(live), 1)
		self.assertEqual(
			frappe.db.get_value("Tenure Review", live[0], "milestone_date"), getdate(add_days(today(), 6))
		)

	def test_left_employee_review_cancelled(self):
		emp = self._joined("Leaver", add_days(today(), 5))
		daily.run()
		frappe.db.set_value("Employee", emp, "status", "Left")
		counts = daily.run()
		name = self._reviews(emp)[0]
		self.assertEqual(counts["cancelled"], 1)
		self.assertEqual(
			frappe.db.get_value("Tenure Review", name, ["status", "cancel_reason"]),
			("Cancelled", "Employee is no longer active"),
		)

	def test_reminder_once_on_milestone_date(self):
		early = self._joined("Early", add_days(today(), 5))
		due = self._joined("Due", today())
		daily.create_review(early, "Probation", add_days(today(), 5), day=add_days(today(), -1))
		daily.create_review(due, "Probation", today(), day=add_days(today(), -1))
		first = daily.run()
		self.assertEqual(first["reminded"], 1)
		self.assertIsNone(frappe.db.get_value("Tenure Review", self._reviews(early)[0], "reminded_on"))
		self.assertEqual(
			frappe.db.get_value("Tenure Review", self._reviews(due)[0], "reminded_on"), getdate(today())
		)
		self.assertEqual(daily.run()["reminded"], 0)
		self.assertEqual(len(self._notes(self.rm_user, "Reminder:%")), 1)

	def test_disabled_does_nothing(self):
		self.set_types(["Employee"], ["Trainee"], tenure_enabled=0)
		emp = self._joined("Off", add_days(today(), 5))
		self.assertEqual(daily.run(), dict.fromkeys(daily.COUNTS, 0))
		self.assertEqual(self._reviews(emp), [])

	def test_one_bad_employee_does_not_stop_run(self):
		bad = self._joined("Bad", add_days(today(), 5))
		good = self._joined("Good", add_days(today(), 6))
		real = daily._process

		def flaky(employee, day, counts):
			if employee == bad:
				frappe.throw("boom")
			real(employee, day, counts)

		with mock.patch.object(daily, "_process", flaky):
			counts = daily.run()
		self.assertEqual(counts["created"], 1)
		self.assertEqual(self._reviews(bad), [])
		self.assertEqual(len(self._reviews(good)), 1)
		self.assertTrue(frappe.db.exists("Error Log", {"method": ("like", f"%{bad}%")}))

	def test_due_on_is_the_day_the_review_opened(self):
		emp = self._joined("Dueon", add_days(today(), 5))
		daily.run()
		self.assertEqual(
			frappe.db.get_value("Tenure Review", self._reviews(emp)[0], "due_on"), getdate(today())
		)
		past = self._joined("Past", add_days(today(), -3))
		name = daily.create_review(past, "Probation", add_days(today(), -3))
		self.assertEqual(frappe.db.get_value("Tenure Review", name, "due_on"), getdate(today()))
		tomorrow = add_days(today(), 1)
		later = self._joined("Later", add_days(today(), 16))
		daily.run(today=tomorrow)
		self.assertEqual(
			frappe.db.get_value("Tenure Review", self._reviews(later)[0], "due_on"), getdate(tomorrow)
		)

	def test_no_reminder_in_the_run_that_creates_the_review(self):
		emp = self._joined("Fresh", add_days(today(), -1))
		counts = daily.run()
		self.assertEqual((counts["created"], counts["reminded"]), (1, 0))
		self.assertEqual(self._notes(self.rm_user, "Reminder:%"), [])
		self.assertEqual(daily.run(today=add_days(today(), 1))["reminded"], 1)
		self.assertEqual(len(self._reviews(emp)), 1)

	def test_refresh_notifies_only_the_recommender_whose_turn_it_is(self):
		self.hod_user2 = self._user("Hodtwo")
		hod2 = self._emp("Hodtwo", self.hod_user2)
		dept = self._dept("Late", hod=None)
		emp = self._emp("Both", date_of_joining=add_months(add_days(today(), 5), -6), department=dept)
		daily.run()
		name = self._reviews(emp)[0]
		self.assertEqual(frappe.db.get_value("Tenure Review", name, "status"), "Pending HR Decision")
		frappe.db.set_value("Employee", emp, "reports_to", self.rm_emp)
		frappe.db.set_value("Department", dept, "custom_hod", hod2)
		daily.run()
		self.assertEqual(len(self._notes(self.rm_user)), 1)
		self.assertEqual(self._notes(self.hod_user2), [])

	def test_left_employee_found_by_real_discovery(self):
		emp = self._joined("Gone", add_days(today(), 5))
		daily.run()
		frappe.db.set_value("Employee", emp, "status", "Left")
		real_get_all = frappe.get_all

		def only_mine(doctype, *args, **kwargs):
			if doctype == "Employee":  # the active query: keep the site's other employees out
				return [e for e in real_get_all(doctype, *args, **kwargs) if e in self.employees]
			return real_get_all(doctype, *args, **kwargs)

		with (
			mock.patch.object(daily, "_employees", self._real_employees),
			mock.patch("future.hr.tenure.daily.frappe.get_all", only_mine),
		):
			counts = daily.run()
		self.assertEqual(counts["cancelled"], 1)
		self.assertEqual(frappe.db.get_value("Tenure Review", self._reviews(emp)[0], "status"), "Cancelled")

	# C1: an empty "Start Reviews From" must never mean "no cut-off"

	def test_enabling_without_start_date_stores_today(self):
		self.set_types(["Employee"], ["Trainee"], tenure_enabled=1, tenure_start_from=None)
		self.assertEqual(
			getdate(frappe.db.get_single_value("Future HR Settings", "tenure_start_from")), getdate(today())
		)

	def test_start_date_is_mandatory_when_enabled(self):
		fields = {f.fieldname: f for f in frappe.get_meta("Future HR Settings").fields}
		self.assertEqual(fields["tenure_start_from"].mandatory_depends_on, "eval:doc.tenure_enabled")

	def test_no_start_date_means_nothing_happens(self):
		emp = self._joined("Flood", add_days(today(), -90))
		old = self._joined("Soon", add_days(today(), 5))
		# bypass validate: the field is empty although the feature is on
		frappe.db.set_single_value("Future HR Settings", "tenure_start_from", None)
		frappe.clear_document_cache("Future HR Settings", "Future HR Settings")
		self.assertEqual(daily.run(), dict.fromkeys(daily.COUNTS, 0))
		self.assertEqual(self._reviews(emp) + self._reviews(old), [])

	# I3: the digest also lists the reviews opened in the run

	def test_digest_has_one_line_per_opened_review(self):
		a = self._joined("Opena", add_days(today(), 5))
		b = self._joined("Openb", add_days(today(), 6))
		daily.run()
		notes = self._notes(self.hr_manager, "Tenure reviews:%")
		self.assertEqual(len(notes), 1)
		lines = notes[0].split("\n")
		self.assertIn("2 need attention", lines[0])
		self.assertEqual(len([line for line in lines if line.startswith("New:")]), 2)
		self.assertTrue(any("Opena" in line for line in lines))
		self.assertTrue(any("Openb" in line for line in lines))
		self.assertEqual(len(self._reviews(a)) + len(self._reviews(b)), 2)

	def test_no_digest_when_nothing_to_report(self):
		self._joined("Quiet", add_days(today(), 100))
		daily.run()
		self.assertEqual(self._notes(self.hr_manager, "Tenure reviews:%"), [])

	def test_digest_lists_a_review_once_when_new_and_overdue(self):
		emp = self._joined("Both", add_days(today(), -1))
		daily.run()
		lines = self._notes(self.hr_manager, "Tenure reviews:%")[0].split("\n")
		self.assertEqual(len([line for line in lines if "Both" in line]), 1)
