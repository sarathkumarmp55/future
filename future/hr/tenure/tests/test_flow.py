from unittest import mock

import frappe
from frappe.utils import add_days, add_months, getdate, today

from future.hr.tenure import daily, flow, policy
from future.hr.tenure.tests.utils import TenureTestCase


class TestTenureFlow(TenureTestCase):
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
		patch = mock.patch.object(daily, "_employees", lambda: list(self.employees))
		patch.start()
		self.addCleanup(patch.stop)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.delete("PWA Notification", {"to_user": ("in", self.users)})
		frappe.db.set_value("Employee", {"name": ("in", self.employees)}, "reports_to", None)
		super().tearDown()
		frappe.db.commit()  # daily.run commits as it goes

	def _probation(self, first="Prob", milestone=None, **fields):
		milestone = getdate(milestone or add_days(today(), 5))
		fields.setdefault("department", frappe.db.get_value("Employee", self.emp, "department"))
		return self._emp(first, date_of_joining=add_months(milestone, -6), reports_to=self.rm_emp, **fields)

	def _open(self, employee, review_type="Probation"):
		milestone = next(m for m in policy.milestones(employee) if m.review_type == review_type)
		return daily.create_review(employee, review_type, milestone.milestone_date)

	def _get(self, name):
		return frappe.get_doc("Tenure Review", name)

	def _notes(self, user, like="%"):
		return frappe.get_all(
			"PWA Notification", {"to_user": user, "message": ("like", like)}, pluck="message"
		)

	def _as_hr(self):
		frappe.set_user(self.hr_manager)

	def test_rm_then_hod_then_hr(self):
		name = self._open(self._probation())
		flow.recommend(name, self.rm_user, "approve", "good")
		doc = self._get(name)
		self.assertEqual((doc.rm_recommendation, doc.status), ("Recommended", "Open"))
		self.assertEqual(len(self._notes(self.hod_user, "%review is due%")), 1)
		flow.recommend(name, self.hod_user, "reject", "not yet")
		doc = self._get(name)
		self.assertEqual((doc.hod_recommendation, doc.status), ("Not Recommended", "Pending HR Decision"))
		self.assertEqual(len(self._notes(self.hr_manager, "%ready for HR decision.")), 1)
		comments = frappe.get_all(
			"Comment", {"reference_doctype": "Tenure Review", "reference_name": name}, pluck="content"
		)
		self.assertIn("Recommendation recorded by the reporting manager.", comments)
		self.assertIn("Recommendation recorded by the HOD.", comments)
		self.assertFalse([c for c in comments if "not yet" in c or "good" in c])

	def test_reject_requires_remark(self):
		name = self._open(self._probation())
		with self.assertRaises(frappe.ValidationError):
			flow.recommend(name, self.rm_user, "reject", "  ")
		self.assertEqual(self._get(name).rm_recommendation, "Pending")

	def test_wrong_user_refused(self):
		name = self._open(self._probation())
		for user in (self.hod_user, self.emp_user, None):
			with self.assertRaises(frappe.PermissionError):
				flow.recommend(name, user, "approve")
		flow.recommend(name, self.rm_user, "approve")
		with self.assertRaises(frappe.PermissionError):
			flow.recommend(name, self.rm_user, "approve")

	def test_hod_skipped_goes_to_hr_after_rm(self):
		# no department: no HOD, so that step is skipped
		emp = self._emp("Nohod", date_of_joining=add_months(add_days(today(), 5), -6), reports_to=self.rm_emp)
		name = self._open(emp)
		self.assertEqual(self._get(name).hod_recommendation, "Skipped")
		flow.recommend(name, self.rm_user, "approve")
		self.assertEqual(self._get(name).status, "Pending HR Decision")

	def test_hr_decides_early_skips_pending(self):
		name = self._open(self._probation())
		self._as_hr()
		flow.hr_decide(name, "Confirm", remark="ok")
		doc = self._get(name)
		self.assertEqual((doc.status, doc.decision), ("Closed", "Confirm"))
		self.assertEqual((doc.rm_recommendation, doc.hod_recommendation), ("Skipped", "Skipped"))
		self.assertEqual(getdate(doc.decision_date), getdate(today()))
		frappe.set_user("Administrator")
		with self.assertRaises(frappe.ValidationError):
			flow.recommend(name, self.rm_user, "approve")

	def test_confirm_sets_final_confirmation_date(self):
		emp = self._probation()
		name = self._open(emp)
		self._as_hr()
		flow.hr_decide(name, "Confirm")
		self.assertEqual(
			getdate(frappe.db.get_value("Employee", emp, "final_confirmation_date")),
			getdate(self._get(name).milestone_date),
		)

	def test_complete_training_changes_employment_type(self):
		emp = self._emp(
			"Trainee",
			employment_type="Trainee",
			date_of_joining=add_months(add_days(today(), 5), -6),
			reports_to=self.rm_emp,
		)
		name = self._open(emp, "Trainee")
		self._as_hr()
		flow.hr_decide(name, "Complete training", new_employment_type="Employee")
		values = frappe.db.get_value("Employee", emp, ["employment_type", "final_confirmation_date"])
		self.assertEqual(values[0], "Employee")
		self.assertEqual(getdate(values[1]), getdate(self._get(name).milestone_date))

	def _contract(self, first="Contract", end=None):
		return self._emp(
			first,
			employment_type="Director",
			contract_end_date=end or add_days(today(), 10),
			reports_to=self.rm_emp,
		)

	def test_renew_sets_contract_end_and_next_review_from_it(self):
		emp = self._contract()
		name = self._open(emp, "Contract")
		new_end = add_days(today(), 400)
		self._as_hr()
		flow.hr_decide(name, "Renew", new_date=new_end)
		frappe.set_user("Administrator")
		self.assertEqual(getdate(frappe.db.get_value("Employee", emp, "contract_end_date")), getdate(new_end))
		self.assertEqual(policy.milestones(emp)[0].milestone_date, getdate(new_end))
		daily.run(today=add_days(new_end, -31))
		self.assertEqual(frappe.get_all("Tenure Review", {"employee": emp, "status": "Open"}), [])
		daily.run(today=add_days(new_end, -30))
		rows = frappe.get_all(
			"Tenure Review", {"employee": emp, "status": "Open"}, ["review_type", "milestone_date"]
		)
		self.assertEqual(
			[(r.review_type, getdate(r.milestone_date)) for r in rows], [("Contract", getdate(new_end))]
		)

	def test_extend_requires_later_date(self):
		name = self._open(self._probation())
		milestone = self._get(name).milestone_date
		self._as_hr()
		for bad in (None, milestone, add_days(milestone, -1)):
			with self.assertRaises(frappe.ValidationError):
				flow.hr_decide(name, "Extend probation", new_date=bad)
		self.assertEqual(self._get(name).status, "Open")

	def test_extend_next_review_on_new_date(self):
		emp = self._probation()
		name = self._open(emp)
		new = add_days(today(), 90)
		self._as_hr()
		flow.hr_decide(name, "Extend probation", new_date=new)
		frappe.set_user("Administrator")
		self.assertEqual(getdate(self._get(name).new_date), getdate(new))
		self.assertEqual(policy.milestones(emp)[0].milestone_date, getdate(new))
		daily.run(today=add_days(new, -16))
		self.assertEqual(frappe.get_all("Tenure Review", {"employee": emp, "status": "Open"}), [])
		daily.run(today=add_days(new, -15))
		rows = frappe.get_all("Tenure Review", {"employee": emp, "status": "Open"}, ["milestone_date"])
		self.assertEqual([getdate(r.milestone_date) for r in rows], [getdate(new)])

	def test_terminal_decision_no_employee_change(self):
		emp = self._probation()
		before = frappe.db.get_value(
			"Employee", emp, ["final_confirmation_date", "status", "employment_type"]
		)
		name = self._open(emp)
		self._as_hr()
		flow.hr_decide(name, "Not confirmed")
		self.assertEqual(
			frappe.db.get_value("Employee", emp, ["final_confirmation_date", "status", "employment_type"]),
			before,
		)
		notes = frappe.get_all(
			"Comment", {"reference_doctype": "Tenure Review", "reference_name": name}, pluck="content"
		)
		self.assertIn("Start a separation from the Employee if needed.", notes)

	def test_decision_must_match_type(self):
		name = self._open(self._probation())
		self._as_hr()
		for bad in ("Renew", "Complete training", "", "Nonsense"):
			with self.assertRaises(frappe.ValidationError):
				flow.hr_decide(name, bad, new_date=add_days(today(), 99))
		self.assertEqual(self._get(name).status, "Open")

	def test_hr_user_cannot_decide(self):
		name = self._open(self._probation())
		for user in (self.hr_user, self.rm_user):
			frappe.set_user(user)
			with self.assertRaises(frappe.PermissionError):
				flow.hr_decide(name, "Confirm")
			with self.assertRaises(frappe.PermissionError):
				flow.cancel(name, "x")
			with self.assertRaises(frappe.PermissionError):
				flow.start_review(self.emp, "Probation")

	def test_hr_cannot_decide_own_review(self):
		emp = self._emp(
			"Hrself",
			self.hr_manager,
			date_of_joining=add_months(add_days(today(), 5), -6),
			reports_to=self.rm_emp,
		)
		name = self._open(emp)
		self._as_hr()
		with self.assertRaises(frappe.PermissionError):
			flow.hr_decide(name, "Confirm")
		self.assertEqual(self._get(name).status, "Open")

	def test_start_review_backlog_and_duplicate_refused(self):
		old = self._probation("Old", milestone=add_days(today(), -90))
		self.assertEqual(daily.run()["created"], 0)  # before tenure_start_from: no review
		self._as_hr()
		name = flow.start_review(old, "Probation")
		doc = self._get(name)
		self.assertEqual((doc.status, getdate(doc.milestone_date)), ("Open", getdate(add_days(today(), -90))))
		with self.assertRaises(frappe.ValidationError):
			flow.start_review(old, "Probation")
		with self.assertRaises(frappe.ValidationError):
			flow.start_review(old, "Contract")  # no contract milestone applies

	def test_cancel_open_only(self):
		name = self._open(self._probation())
		self._as_hr()
		with self.assertRaises(frappe.ValidationError):
			flow.cancel(name, " ")
		flow.cancel(name, "Left the company")
		doc = self._get(name)
		self.assertEqual((doc.status, doc.cancel_reason), ("Cancelled", "Left the company"))
		with self.assertRaises(frappe.ValidationError):
			flow.cancel(name, "again")
		with self.assertRaises(frappe.ValidationError):
			flow.hr_decide(name, "Confirm")

	# I1: HR completes training early into a probation type: no probation review follows
	def test_early_complete_training_raises_no_probation_review(self):
		emp = self._emp(
			"Early",
			employment_type="Trainee",
			date_of_joining=add_months(add_days(today(), 5), -6),
			reports_to=self.rm_emp,
		)
		name = self._open(emp, "Trainee")
		self._as_hr()
		flow.hr_decide(name, "Complete training", new_employment_type="Employee")
		self.assertEqual([m.review_type for m in policy.milestones(emp)], [])
		frappe.set_user("Administrator")
		daily.run()
		self.assertEqual(frappe.get_all("Tenure Review", {"employee": emp, "review_type": "Probation"}), [])

	def test_later_confirmation_date_still_means_probation_review(self):
		emp = self._probation(
			"Later", milestone=add_days(today(), 5), final_confirmation_date=add_days(today(), 40)
		)
		self.assertEqual([m.review_type for m in policy.milestones(emp)], ["Probation"])

	# I2: start_review refuses while the feature is off
	def test_start_review_refused_when_switched_off(self):
		emp = self._probation("Off")
		frappe.db.set_single_value("Future HR Settings", "tenure_enabled", 0)
		frappe.clear_document_cache("Future HR Settings", "Future HR Settings")
		self._as_hr()
		with self.assertRaises(frappe.ValidationError) as ctx:
			flow.start_review(emp, "Probation")
		self.assertIn("switched off", str(ctx.exception))
		self.assertEqual(frappe.get_all("Tenure Review", {"employee": emp}), [])
