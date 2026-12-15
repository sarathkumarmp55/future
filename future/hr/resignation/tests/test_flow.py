import json
from unittest import mock

import frappe
from frappe.utils import add_days, getdate, today

from future.hr.resignation import flow
from future.hr.resignation.tests.utils import ResignationTestCase


class TestResignationFlow(ResignationTestCase):
	def _status(self, name):
		return frappe.db.get_value("Resignation", name, "status")

	def _as(self, user):
		frappe.set_user(user)

	def _to_under_review(self, doc):
		self._as(self.hr_user)
		flow.start_review(doc.name)

	def _to_pending_approval(self, doc):
		self._to_under_review(doc)
		flow.send_for_recommendation(doc.name)
		flow.recommend(doc.name, self.rm_user, "approve", "")
		flow.recommend(doc.name, self.hod_user, "approve", "")

	def test_full_path_to_approved(self):
		doc = self._chain()
		self.assertEqual(self._status(doc.name), "Submitted")
		self._as(self.hr_user)
		flow.start_review(doc.name)
		self.assertEqual(self._status(doc.name), "Under Review")
		flow.send_for_recommendation(doc.name)
		self.assertIn("recommendation", " ".join(self._notes(self.rm_user, doc.name)))
		out = flow.recommend(doc.name, self.rm_user, "approve", "")
		self.assertEqual(out["rm_recommendation"], "Recommended")
		self.assertEqual(self._status(doc.name), "Under Review")
		self.assertTrue(self._notes(self.hod_user, doc.name))
		out = flow.recommend(doc.name, self.hod_user, "approve", "fine")
		self.assertEqual(out["status"], "Pending Approval")
		self.assertTrue(self._notes(self.hr_manager, doc.name))
		self._as(self.hr_manager)
		out = flow.approve(doc.name)
		self.assertEqual(out["status"], "Approved")
		expected = add_days(doc.resignation_date, 30)
		self.assertEqual(getdate(out["lwd"]), getdate(expected))
		self.assertEqual(out["notice_days"], 30)
		self.assertEqual(out["decided_by"], self.hr_manager)
		self.assertEqual(
			getdate(frappe.db.get_value("Employee", self.emp, "relieving_date")), getdate(expected)
		)
		self.assertEqual(frappe.db.get_value("Employee", self.emp, "notice_number_of_days"), 30)
		self.assertEqual(frappe.db.get_value("Employee", self.emp, "reason_for_leaving"), "Personal reasons")
		self.assertEqual(frappe.db.get_value("Employee", self.emp, "status"), "Active")
		self.assertIn(
			"Your resignation is approved. Notice: 30 days. Last working day:",
			" ".join(self._notes(self.emp_user, doc.name)),
		)

	def test_not_recommended_needs_remark(self):
		doc = self._chain()
		self._to_under_review(doc)
		flow.send_for_recommendation(doc.name)
		with self.assertRaises(frappe.ValidationError):
			flow.recommend(doc.name, self.rm_user, "reject", "")
		out = flow.recommend(doc.name, self.rm_user, "reject", "Needs a handover plan")
		self.assertEqual(out["rm_recommendation"], "Not Recommended")

	def test_wrong_recommender_refused(self):
		doc = self._chain()
		self._to_under_review(doc)
		flow.send_for_recommendation(doc.name)
		with self.assertRaises(frappe.PermissionError):
			flow.recommend(doc.name, self.hod_user, "approve", "")
		with self.assertRaises(frappe.PermissionError):
			flow.recommend(doc.name, self.emp_user, "approve", "")

	def test_both_skipped_goes_to_pending_approval(self):
		self.hr_manager = self._user("Hrmgr", ("HR Manager",))
		self.hr_user = self._user("Hruser", ("HR User",))
		emp = self._emp("Alone", self._user("Alone"))
		doc = self._resignation(emp)
		self.assertEqual((doc.rm_recommendation, doc.hod_recommendation), ("Skipped", "Skipped"))
		self._to_under_review(doc)
		out = flow.send_for_recommendation(doc.name)
		self.assertEqual(out["status"], "Pending Approval")
		self.assertTrue(self._notes(self.hr_manager, doc.name))

	def test_recommender_without_user_skipped(self):
		self.hr_manager = self._user("Hrmgr", ("HR Manager",))
		self.hr_user = self._user("Hruser", ("HR User",))
		rm = self._emp("Nouser")
		emp = self._emp("Staff", self._user("Staff"), reports_to=rm)
		doc = self._resignation(emp)
		self.assertTrue(
			frappe.db.exists(
				"Comment",
				{
					"reference_doctype": "Resignation",
					"reference_name": doc.name,
					"content": ("like", "%Reporting manager has no user account%"),
				},
			)
		)
		self._to_under_review(doc)
		out = flow.send_for_recommendation(doc.name)
		self.assertEqual(out["status"], "Pending Approval")
		notes = " ".join(self._notes(self.hr_manager, doc.name))
		self.assertIn("Reporting manager has no user account", notes)

	def test_clarification_roundtrip(self):
		doc = self._chain()
		self._to_under_review(doc)
		out = flow.request_clarification(doc.name, "Why now?")
		self.assertEqual(out["status"], "Under Review")
		self.assertEqual(len(out["clarifications"]), 1)
		self.assertTrue(self._notes(self.emp_user, doc.name))
		row = out["clarifications"][0]["name"]
		before = len(self._notes(self.hr_user, doc.name))
		self._as(self.emp_user)
		out = flow.answer_clarification(doc.name, row, "Family move")
		self.assertEqual(out["clarifications"][0]["answer"], "Family move")
		self.assertEqual(out["status"], "Under Review")
		self.assertGreater(len(self._notes(self.hr_user, doc.name)), before)

	def test_only_employee_answers_clarification(self):
		doc = self._chain()
		self._to_under_review(doc)
		row = flow.request_clarification(doc.name, "Why now?")["clarifications"][0]["name"]
		for user in (self.rm_user, self.hr_user):
			self._as(user)
			with self.assertRaises(frappe.PermissionError):
				flow.answer_clarification(doc.name, row, "x")
		self._as(self.emp_user)
		flow.answer_clarification(doc.name, row, "ok")
		with self.assertRaises(frappe.ValidationError):
			flow.answer_clarification(doc.name, row, "again")

	def test_hr_user_cannot_approve(self):
		doc = self._chain()
		self._to_pending_approval(doc)
		self._as(self.hr_user)
		with self.assertRaises(frappe.PermissionError):
			flow.approve(doc.name)
		with self.assertRaises(frappe.PermissionError):
			flow.reject(doc.name, "no")

	def test_approve_with_lwd_sets_notice(self):
		doc = self._chain()
		self._to_pending_approval(doc)
		self._as(self.hr_manager)
		lwd = add_days(doc.resignation_date, 45)
		out = flow.approve(doc.name, lwd=lwd, notice_days=10)
		self.assertEqual(out["notice_days"], 45)
		self.assertEqual(getdate(out["lwd"]), getdate(lwd))
		self.assertEqual(out["policy_notice_days"], 30)

	def test_approve_with_notice_days_sets_lwd(self):
		doc = self._chain()
		self._to_under_review(doc)
		self._as(self.hr_manager)
		out = flow.approve(doc.name, notice_days=15)
		self.assertEqual(getdate(out["lwd"]), getdate(add_days(doc.resignation_date, 15)))

	def test_preview_notice(self):
		doc = self._chain()
		out = flow.preview_notice(doc.name)
		self.assertEqual(out["policy_notice_days"], 30)
		self.assertEqual(getdate(out["lwd"]), getdate(add_days(doc.resignation_date, 30)))
		self.assertEqual(self._status(doc.name), "Submitted")

	def test_waive_notice(self):
		doc = self._chain()
		self._to_pending_approval(doc)
		self._as(self.hr_manager)
		# the clearance itself is test_exit's (it makes a separation and an interview to clean up)
		with mock.patch("future.hr.resignation.exit._begin_clearance") as begin:
			out = flow.approve(doc.name, waive=1)
		begin.assert_called_once()
		self.assertEqual(out["status"], "Approved")
		self.assertEqual(out["notice_days"], 0)
		self.assertEqual(getdate(out["lwd"]), getdate(doc.resignation_date))

	def test_reject_needs_remark_and_notifies(self):
		doc = self._chain()
		self._to_under_review(doc)
		self._as(self.hr_manager)
		with self.assertRaises(frappe.ValidationError):
			flow.reject(doc.name, "")
		out = flow.reject(doc.name, "Critical project")
		self.assertEqual(out["status"], "Rejected")
		self.assertTrue(self._notes(self.emp_user, doc.name))
		with self.assertRaises(frappe.ValidationError):
			flow.approve(doc.name)

	def test_update_lwd_resyncs_employee(self):
		doc = self._chain()
		self._to_under_review(doc)
		self._as(self.hr_manager)
		flow.approve(doc.name)
		lwd = add_days(doc.resignation_date, 20)
		out = flow.update_lwd(doc.name, lwd=lwd)
		self.assertEqual(out["notice_days"], 20)
		self.assertEqual(getdate(frappe.db.get_value("Employee", self.emp, "relieving_date")), getdate(lwd))
		self.assertEqual(frappe.db.get_value("Employee", self.emp, "notice_number_of_days"), 20)
		out = flow.update_lwd(doc.name, notice_days=25)
		self.assertEqual(getdate(out["lwd"]), getdate(add_days(doc.resignation_date, 25)))

	def test_update_lwd_before_resignation_refused(self):
		doc = self._chain()
		self._to_under_review(doc)
		self._as(self.hr_manager)
		flow.approve(doc.name)
		with self.assertRaises(frappe.ValidationError):
			flow.update_lwd(doc.name, lwd=add_days(doc.resignation_date, -1))
		self._as(self.hr_user)
		with self.assertRaises(frappe.PermissionError):
			flow.update_lwd(doc.name, lwd=add_days(doc.resignation_date, 10))

	def test_employee_sees_only_own(self):
		doc = self._chain()
		other_user = self._user("Other")
		self._emp("Other", other_user)
		self._as(other_user)
		self.assertNotIn(doc.name, frappe.get_list("Resignation", pluck="name"))
		self._as(self.emp_user)
		self.assertIn(doc.name, frappe.get_list("Resignation", pluck="name"))

	def test_rm_sees_assigned(self):
		doc = self._chain()
		for user in (self.rm_user, self.hod_user, self.hr_user):
			self._as(user)
			self.assertIn(doc.name, frappe.get_list("Resignation", pluck="name"))
			self.assertTrue(frappe.has_permission("Resignation", "read", doc.name, user=user))

	def test_outsider_has_no_permission(self):
		doc = self._chain()
		other_user = self._user("Outsider")
		self._emp("Outsider", other_user)
		self.assertFalse(frappe.has_permission("Resignation", "read", doc.name, user=other_user))
		self.assertTrue(frappe.has_permission("Resignation", "read", doc.name, user=self.emp_user))

	def test_notification_never_contains_rm_remark(self):
		doc = self._chain()
		self._to_under_review(doc)
		flow.send_for_recommendation(doc.name)
		flow.recommend(doc.name, self.rm_user, "reject", "SECRETRM remark")
		flow.recommend(doc.name, self.hod_user, "approve", "SECRETHOD remark")
		self._as(self.hr_manager)
		flow.approve(doc.name, hr_remark="Looks fine")
		names = [doc.name]
		notes = frappe.get_all(
			"PWA Notification", {"reference_document_name": ("in", names)}, pluck="message"
		)
		self.assertTrue(notes)
		for message in notes:
			self.assertNotIn("SECRET", message)
		comments = frappe.get_all(
			"Comment",
			{"reference_doctype": "Resignation", "reference_name": doc.name},
			pluck="content",
		)
		for content in comments:
			self.assertNotIn("SECRET", content or "")

	def test_recommend_before_send_refused(self):
		doc = self._chain()
		self._to_under_review(doc)
		with self.assertRaises(frappe.ValidationError):
			flow.recommend(doc.name, self.rm_user, "approve", "")

	def test_send_twice_refused(self):
		doc = self._chain()
		self._to_under_review(doc)
		flow.send_for_recommendation(doc.name)
		with self.assertRaises(frappe.ValidationError):
			flow.send_for_recommendation(doc.name)

	def test_direct_status_write_refused(self):
		doc = self._chain()
		self._as(self.hr_manager)
		raw = frappe.get_doc("Resignation", doc.name)
		raw.status = "Approved"
		with self.assertRaises(frappe.ValidationError):
			raw.save()
		raw = frappe.get_doc("Resignation", doc.name)
		raw.lwd = today()
		with self.assertRaises(frappe.ValidationError):
			raw.save()
		self.assertEqual(self._status(doc.name), "Submitted")

	def test_hr_manager_cannot_approve_own_resignation(self):
		self.hr_manager = self._user("Hrmgr", ("HR Manager",))
		other_manager = self._user("Hrmgrtwo", ("HR Manager",))
		emp = self._emp("Hrmgr", self.hr_manager)
		doc = self._resignation(emp)
		self._as(self.hr_manager)
		with self.assertRaises(frappe.PermissionError):
			flow.start_review(doc.name)
		frappe.db.set_value("Resignation", doc.name, "status", "Under Review")
		with self.assertRaises(frappe.PermissionError):
			flow.approve(doc.name)
		with self.assertRaises(frappe.PermissionError):
			flow.reject(doc.name, "no")
		self._as(other_manager)
		self.assertEqual(flow.approve(doc.name)["status"], "Approved")

	def test_answer_needs_open_status(self):
		doc = self._chain()
		self._to_under_review(doc)
		row = flow.request_clarification(doc.name, "Why?")["clarifications"][0]["name"]
		self._as(self.hr_manager)
		flow.reject(doc.name, "no")
		self._as(self.emp_user)
		with self.assertRaises(frappe.ValidationError):
			flow.answer_clarification(doc.name, row, "late")

	def test_update_lwd_clears_waived(self):
		doc = self._chain()
		self._to_under_review(doc)
		self._as(self.hr_manager)
		self.assertEqual(flow.approve(doc.name, waive=1)["notice_waived"], 1)
		out = flow.update_lwd(doc.name, lwd=add_days(doc.resignation_date, 10))
		self.assertEqual(out["notice_waived"], 0)

	def test_update_lwd_keeps_separation_date(self):
		doc = self._chain()
		self._to_under_review(doc)
		self._as(self.hr_manager)
		flow.approve(doc.name)
		sep = frappe.get_doc(
			{
				"doctype": "Employee Separation",
				"employee": self.emp,
				"company": frappe.db.get_value("Employee", self.emp, "company"),
				"boarding_begins_on": today(),
			}
		).insert(ignore_permissions=True)
		try:
			frappe.db.set_value("Resignation", doc.name, "employee_separation", sep.name)
			lwd = add_days(doc.resignation_date, 12)
			flow.update_lwd(doc.name, lwd=lwd)
			# HRMS dates the tasks from the day clearance started: a new LWD does not move it
			self.assertEqual(
				getdate(frappe.db.get_value("Employee Separation", sep.name, "boarding_begins_on")),
				getdate(today()),
			)
		finally:
			frappe.db.set_value("Resignation", doc.name, "employee_separation", None)
			frappe.delete_doc("Employee Separation", sep.name, force=True, ignore_permissions=True)

	def test_desk_style_save_of_unrelated_field_allowed(self):
		doc = self._chain()
		self._to_under_review(doc)
		self._as(self.hr_manager)
		flow.approve(doc.name)
		# a Desk form sends dates and datetimes as strings
		desk = frappe.get_doc(json.loads(frappe.as_json(frappe.get_doc("Resignation", doc.name).as_dict())))
		self.assertIsInstance(desk.lwd, str)
		desk.reason = "Personal reasons, in more words"
		desk.save()
		self.assertEqual(
			frappe.db.get_value("Resignation", doc.name, "reason"), "Personal reasons, in more words"
		)

	def test_desk_style_issued_flag_refused(self):
		doc = self._chain()
		self._to_under_review(doc)
		self._as(self.hr_manager)
		flow.approve(doc.name)
		for flag in ("relieving_letter_issued", "experience_certificate_issued"):
			with self.assertRaises(frappe.ValidationError):
				self._desk_copy(doc.name, **{flag: 1}).save()
			self.assertEqual(frappe.db.get_value("Resignation", doc.name, flag), 0)

	def test_employee_and_date_locked_after_submitted(self):
		doc = self._chain()
		other = self._emp("Otherstaff")
		# while Submitted the employee may still correct them
		self._as("Administrator")
		self._desk_copy(doc.name, resignation_date=str(add_days(today(), -1))).save()
		self._to_under_review(doc)
		self._as(self.hr_manager)
		for changes in ({"employee": other}, {"resignation_date": str(add_days(today(), -2))}):
			with self.assertRaises(frappe.ValidationError):
				self._desk_copy(doc.name, **changes).save()
		self.assertEqual(frappe.db.get_value("Resignation", doc.name, "employee"), self.emp)
		self.assertEqual(
			getdate(frappe.db.get_value("Resignation", doc.name, "resignation_date")),
			getdate(add_days(today(), -1)),
		)

	def test_recommend_comment_is_neutral(self):
		doc = self._chain()
		self._to_under_review(doc)
		flow.send_for_recommendation(doc.name)
		flow.recommend(doc.name, self.rm_user, "reject", "PRIVATE remark")
		comments = frappe.get_all(
			"Comment", {"reference_doctype": "Resignation", "reference_name": doc.name}, pluck="content"
		)
		self.assertIn("Recommendation recorded by the reporting manager.", comments)
		text = " ".join(c or "" for c in comments)
		self.assertNotIn("Not Recommended", text)
		self.assertNotIn("PRIVATE remark", text)

	def test_employee_docinfo_hides_recommendations(self):
		from frappe.desk.form.load import get_docinfo

		doc = self._chain()
		self._to_under_review(doc)
		flow.send_for_recommendation(doc.name)
		# frappe saves no Version under test: record each step's Version as a Desk save would
		for user, decision, remark in (
			(self.rm_user, "reject", "rm-PRIVATE-remark"),
			(self.hod_user, "approve", "hod-PRIVATE-remark"),
		):
			before = frappe.get_doc("Resignation", doc.name)
			flow.recommend(doc.name, user, decision, remark)
			version = frappe.new_doc("Version")
			self.assertTrue(version.update_version_info(before, frappe.get_doc("Resignation", doc.name)))
			self.assertIn("_remark", version.data)  # the diff had the remark before the hook
			version.insert(ignore_permissions=True)
		versions = frappe.get_all(
			"Version", {"ref_doctype": "Resignation", "docname": doc.name}, pluck="data"
		)
		self.assertEqual(len(versions), 2)
		self.assertTrue(any('"status"' in v for v in versions))  # status changes are still recorded
		self._as(self.emp_user)
		frappe.response.pop("docinfo", None)
		get_docinfo(doctype="Resignation", name=doc.name)
		text = json.dumps(frappe.response.pop("docinfo"), default=str)
		for secret in (
			"rm-PRIVATE-remark",
			"hod-PRIVATE-remark",
			"rm_remark",
			"hod_remark",
			"rm_recommendation",
			"hod_recommendation",
			"Not Recommended",
		):
			self.assertNotIn(secret, text)
		self.assertIn("Pending Approval", text)

	def _desk_copy(self, name, **changes):
		desk = frappe.get_doc(json.loads(frappe.as_json(frappe.get_doc("Resignation", name).as_dict())))
		for key, value in changes.items():
			desk.set(key, value)
		return desk

	def test_desk_style_clear_lwd_refused(self):
		doc = self._chain()
		self._to_under_review(doc)
		self._as(self.hr_manager)
		flow.approve(doc.name, waive=1)  # lwd = resignation_date = today
		self.assertEqual(getdate(frappe.db.get_value("Resignation", doc.name, "lwd")), getdate(today()))
		with self.assertRaises(frappe.ValidationError):
			self._desk_copy(doc.name, lwd="").save()

	def test_desk_style_lwd_change_refused(self):
		doc = self._chain()
		self._to_under_review(doc)
		self._as(self.hr_manager)
		flow.approve(doc.name)
		other = str(add_days(doc.resignation_date, 5))
		with self.assertRaises(frappe.ValidationError):
			self._desk_copy(doc.name, lwd=other).save()

	def test_employee_get_list_hides_remarks(self):
		doc = self._chain()
		self._to_under_review(doc)
		flow.send_for_recommendation(doc.name)
		flow.recommend(doc.name, self.rm_user, "reject", "PRIVATE remark")
		self._as(self.emp_user)
		try:
			rows = frappe.get_list("Resignation", fields=["name", "rm_remark", "hod_remark"])
		except frappe.PermissionError:
			return
		for row in rows:
			self.assertFalse(row.get("rm_remark"))
			self.assertFalse(row.get("hod_remark"))
