import json

import frappe
from frappe.utils import add_days, getdate, today

from future.hr.tenure import policy
from future.hr.tenure.tests.utils import SETTINGS, TenureTestCase


class TestTenurePolicy(TenureTestCase):
	def _due(self, employee, review_type):
		return [m.milestone_date for m in policy.milestones(employee) if m.review_type == review_type]

	def _close(self, employee, review_type, decision, milestone, new_date=None):
		doc = self._review(employee, review_type, milestone_date=milestone)
		doc.flags.from_flow = True
		doc.status = "Closed"
		doc.decision = decision
		doc.new_date = new_date
		doc.save(ignore_permissions=True)
		return doc

	def test_settings_defaults_when_unset(self):
		frappe.db.delete("Tenure Employment Type", {"parent": SETTINGS, "parenttype": SETTINGS})
		frappe.db.sql(
			"delete from tabSingles where doctype=%s and (field like 'tenure%%' or field in "
			"('probation_months','trainee_default_months','contract_review_lead_days'))",
			SETTINGS,
		)
		frappe.clear_document_cache(SETTINGS, SETTINGS)
		policy.seed_default_types()
		conf = policy.settings()
		self.assertEqual(conf.probation_months, 6)
		self.assertEqual(conf.tenure_review_lead_days, 15)
		self.assertEqual(conf.contract_review_lead_days, 30)
		self.assertEqual(str(conf.trainee_default_months), "6")
		self.assertEqual(conf.tenure_enabled, 0)
		self.assertEqual(conf.probation_types, ["Employee", "Faculty"])
		self.assertEqual(conf.trainee_types, ["Trainee"])
		self.assertEqual(policy.lead_days("Contract"), 30)
		self.assertEqual(policy.lead_days("Probation"), 15)
		self.assertEqual(policy.lead_days("Trainee"), 15)

	def test_form_saved_zeros_fall_back_to_defaults(self):
		doc = frappe.get_single(SETTINGS)
		doc.tenure_enabled = 1
		doc.probation_months = doc.tenure_review_lead_days = doc.contract_review_lead_days = 0
		doc.save(ignore_permissions=True)
		conf = policy.settings()
		self.assertEqual(conf.probation_months, 6)
		self.assertEqual(conf.tenure_review_lead_days, 15)
		self.assertEqual(conf.contract_review_lead_days, 30)
		self.assertEqual(conf.tenure_enabled, 1)
		emp = self._emp("Zero", date_of_joining="2026-03-10")
		self.assertEqual(self._due(emp, "Probation"), [getdate("2026-09-10")])

	def test_seed_writes_missing_defaults_only(self):
		frappe.db.sql(
			"delete from tabSingles where doctype=%s and field in ('probation_months','tenure_review_lead_days',"
			"'contract_review_lead_days','trainee_default_months')",
			SETTINGS,
		)
		frappe.db.set_single_value(SETTINGS, "tenure_enabled", 1)
		policy.seed_default_types()
		stored = frappe.db.get_singles_dict(SETTINGS)
		self.assertEqual(
			[stored[k] for k in ("probation_months", "tenure_review_lead_days", "contract_review_lead_days")],
			["6", "15", "30"],
		)
		self.assertEqual(stored["trainee_default_months"], "6")
		self.assertEqual(stored["tenure_enabled"], "1")  # a stored value is not overwritten

	def test_terminal_decision_closes_only_its_milestone(self):
		emp = self._emp("Later", contract_end_date="2027-01-31")
		self._close(emp, "Contract", "Do not renew", "2027-01-31")
		self.assertEqual(self._due(emp, "Contract"), [])
		frappe.db.set_value("Employee", emp, "contract_end_date", "2027-12-31")
		self.assertEqual(self._due(emp, "Contract"), [getdate("2027-12-31")])
		# a corrected earlier date is a different milestone, so it is not closed either
		frappe.db.set_value("Employee", emp, "contract_end_date", "2026-06-30")
		self.assertEqual(self._due(emp, "Contract"), [getdate("2026-06-30")])
		# an extended probation closed by a decision at the extended date is excluded
		prob = self._emp("ExtThenConfirm", date_of_joining="2026-03-10")
		self._close(prob, "Probation", "Extend probation", "2026-09-10", new_date="2026-12-10")
		self._close(prob, "Probation", "Confirm", "2026-12-10")
		self.assertEqual(self._due(prob, "Probation"), [])

	def test_seed_leaves_filled_tables_alone(self):
		self.set_types(["Faculty"], [])
		policy.seed_default_types()
		conf = policy.settings()
		self.assertEqual(conf.probation_types, ["Faculty"])
		self.assertEqual(conf.trainee_types, ["Trainee"])  # the empty one was filled

	def test_probation_milestone_is_joining_plus_months(self):
		emp = self._emp("Prob", date_of_joining="2026-03-10")
		self.assertEqual(self._due(emp, "Probation"), [getdate("2026-09-10")])
		self.set_types(["Employee"], ["Trainee"], probation_months=3)
		self.assertEqual(self._due(emp, "Probation"), [getdate("2026-06-10")])

	def test_confirmed_employee_has_no_probation_milestone(self):
		emp = self._emp("Conf", date_of_joining="2026-03-10", final_confirmation_date=add_days(today(), -1))
		self.assertEqual(self._due(emp, "Probation"), [])
		later = self._emp("Later", date_of_joining="2026-03-10", final_confirmation_date=add_days(today(), 5))
		self.assertEqual(self._due(later, "Probation"), [getdate("2026-09-10")])

	def test_trainee_period_3_and_6_and_blank_default(self):
		three = self._emp("Tr3", employment_type="Trainee", custom_trainee_period_months="3")
		six = self._emp("Tr6", employment_type="Trainee", custom_trainee_period_months="6")
		blank = self._emp("Trb", employment_type="Trainee")
		self.assertEqual(self._due(three, "Trainee"), [getdate("2020-04-01")])
		self.assertEqual(self._due(six, "Trainee"), [getdate("2020-07-01")])
		self.assertEqual(self._due(blank, "Trainee"), [getdate("2020-07-01")])
		self.set_types(["Employee"], ["Trainee"], trainee_default_months="3")
		self.assertEqual(self._due(blank, "Trainee"), [getdate("2020-04-01")])
		self.assertEqual(self._due(blank, "Probation"), [])

	def test_contract_milestone_from_contract_end_date(self):
		emp = self._emp("Con", contract_end_date="2027-02-28")
		self.assertEqual(self._due(emp, "Contract"), [getdate("2027-02-28")])
		self.assertEqual(self._due(self._emp("None"), "Contract"), [])

	def test_extension_new_date_replaces_milestone(self):
		emp = self._emp("Ext", date_of_joining="2026-03-10", contract_end_date="2027-02-28")
		self._close(emp, "Probation", "Extend probation", "2026-09-10", new_date="2026-12-10")
		self.assertEqual(self._due(emp, "Probation"), [getdate("2026-12-10")])
		# a renewal replaces the contract end only when it is later
		self._close(emp, "Contract", "Renew", "2027-02-28", new_date="2028-02-28")
		self.assertEqual(self._due(emp, "Contract"), [getdate("2028-02-28")])
		trainee = self._emp("TrExt", employment_type="Trainee")
		self._close(trainee, "Trainee", "Extend training", "2020-07-01", new_date="2020-10-01")
		self.assertEqual(self._due(trainee, "Trainee"), [getdate("2020-10-01")])

	def test_terminal_decision_closes_milestone(self):
		emp = self._emp("Term", date_of_joining="2026-03-10", contract_end_date="2027-02-28")
		trainee = self._emp("TrTerm", employment_type="Trainee")
		self._close(emp, "Probation", "Not confirmed", "2026-09-10")
		self._close(emp, "Contract", "Do not renew", "2027-02-28")
		self._close(trainee, "Trainee", "Complete training", "2020-07-01")
		self.assertEqual(policy.milestones(emp), [])
		self.assertEqual(policy.milestones(trainee), [])
		confirmed = self._emp("Confirmed", date_of_joining="2026-03-10")
		self._close(confirmed, "Probation", "Confirm", "2026-09-10")
		self.assertEqual(policy.milestones(confirmed), [])

	def test_director_type_has_no_milestone(self):
		emp = self._emp("Dir", employment_type="Director", date_of_joining="2026-03-10")
		self.assertEqual(policy.milestones(emp), [])

	def test_open_review_ignores_closed_and_cancelled(self):
		emp = self._emp("Open")
		self.assertIsNone(policy.open_review(emp, "Probation"))
		review = self._review(emp, "Probation", milestone_date="2026-09-10")
		self.assertEqual(policy.open_review(emp, "Probation"), review.name)
		self.assertIsNone(policy.open_review(emp, "Contract"))
		review.status = "Closed"
		review.save(ignore_permissions=True)
		self.assertIsNone(policy.open_review(emp, "Probation"))

	def test_duplicate_review_refused(self):
		emp = self._emp("Dup")
		first = self._review(emp, milestone_date="2026-09-10")
		with self.assertRaises(frappe.ValidationError):
			self._review(emp, milestone_date="2026-09-10")
		self._review(emp, milestone_date="2026-10-10")  # another milestone
		self._review(emp, "Contract", milestone_date="2026-09-10")  # another type
		first.status = "Cancelled"
		first.save(ignore_permissions=True)
		self._review(emp, milestone_date="2026-09-10")  # a cancelled one does not count

	def test_raw_status_write_refused_without_flow(self):
		emp = self._emp("Raw")
		review = self._review(emp)
		for field, value in (
			("status", "Closed"),
			("decision", "Confirm"),
			("rm_recommendation", "Recommended"),
		):
			doc = frappe.get_doc("Tenure Review", review.name)
			doc.set(field, value)
			with self.assertRaises(frappe.ValidationError):
				doc.save(ignore_permissions=True)
		doc = frappe.get_doc("Tenure Review", review.name)
		doc.milestone_date = add_days(today(), 3)
		with self.assertRaises(frappe.ValidationError):
			doc.save(ignore_permissions=True)
		doc = frappe.get_doc("Tenure Review", review.name)
		doc.flags.from_flow = True
		doc.status = "Pending HR Decision"
		doc.save(ignore_permissions=True)
		self.assertEqual(frappe.db.get_value("Tenure Review", review.name, "status"), "Pending HR Decision")

	def test_rm_reads_own_reviews_only_and_employee_none(self):
		self._org()
		other_rm = self._user("Otherrm")
		other_emp = self._emp("Other", reports_to=self._emp("Otherrmemp", other_rm))
		mine = self._review(self.emp, rm_user=self.rm_user, hod_user=self.hod_user)
		theirs = self._review(other_emp, rm_user=other_rm)
		# a review of the RM's own record, where they are also the assigned RM, is not theirs to read
		own = self._review(self.rm_emp, rm_user=self.rm_user)

		def can(user, doc, ptype="read"):
			return frappe.has_permission("Tenure Review", ptype, doc=doc, user=user)

		self.assertTrue(can(self.rm_user, mine))
		self.assertTrue(can(self.hod_user, mine))
		self.assertFalse(can(self.rm_user, mine, "write"))
		self.assertFalse(can(self.rm_user, theirs))
		self.assertFalse(can(self.rm_user, own))
		self.assertFalse(can(self.emp_user, mine))
		self.assertTrue(can(self.hr_manager, mine, "write"))
		self.assertTrue(can(self.hr_user, theirs))
		self.assertFalse(can(self.hr_user, theirs, "write"))

		def listed(user):
			frappe.set_user(user)
			try:
				return set(frappe.get_list("Tenure Review", pluck="name", limit_page_length=0))
			finally:
				frappe.set_user("Administrator")

		self.assertEqual(listed(self.rm_user) & {mine.name, theirs.name, own.name}, {mine.name})
		self.assertEqual(listed(self.hod_user) & {mine.name, theirs.name, own.name}, {mine.name})
		self.assertEqual(listed(self.emp_user) & {mine.name, theirs.name, own.name}, set())
		self.assertLessEqual({mine.name, theirs.name, own.name}, listed(self.hr_user))

	def test_version_rows_strip_recommender_fields(self):
		from frappe.desk.form.load import get_docinfo

		self._org()
		review = self._review(self.emp, rm_user=self.rm_user, hod_user=self.hod_user)
		before = frappe.get_doc("Tenure Review", review.name)
		after = frappe.get_doc("Tenure Review", review.name)
		after.flags.from_flow = True
		after.rm_remark = "rm-PRIVATE-remark"
		after.hod_remark = "hod-PRIVATE-remark"
		after.rm_recommendation = "Not Recommended"
		after.status = "Pending HR Decision"
		after.save(ignore_permissions=True)
		# frappe saves no Version under test: record the step's Version as a Desk save would
		version = frappe.new_doc("Version")
		self.assertTrue(version.update_version_info(before, frappe.get_doc("Tenure Review", review.name)))
		self.assertIn("rm_remark", version.data)  # the diff had it before the hook
		version.insert(ignore_permissions=True)
		stored = frappe.get_all(
			"Version", {"ref_doctype": "Tenure Review", "docname": review.name}, pluck="data"
		)
		self.assertEqual(len(stored), 1)
		self.assertIn('"status"', stored[0])  # status stays
		for user in (self.rm_user, self.hr_user, self.hr_manager):
			frappe.set_user(user)
			frappe.response.pop("docinfo", None)
			get_docinfo(doctype="Tenure Review", name=review.name)
			text = json.dumps(frappe.response.pop("docinfo"), default=str)
			frappe.set_user("Administrator")
			for secret in (
				"rm-PRIVATE-remark",
				"hod-PRIVATE-remark",
				"rm_remark",
				"hod_remark",
				"rm_recommendation",
				"Not Recommended",
			):
				self.assertNotIn(secret, text, user)
			self.assertIn("Pending HR Decision", text)

	def test_resignation_notify_still_references_resignation(self):
		from future.hr.resignation import notify

		self._org()
		resignation = frappe.get_doc(
			{
				"doctype": "Resignation",
				"employee": self.emp,
				"resignation_date": today(),
				"proposed_lwd": add_days(today(), 30),
				"reason": "Personal reasons",
			}
		).insert(ignore_permissions=True)
		review = self._review(self.emp)
		try:
			notify.notify([self.hr_manager, self.hr_manager, "Administrator", None], "Hello", resignation)
			notify.notify([self.hr_manager], "Review", review)
			rows = frappe.get_all(
				"PWA Notification",
				{"to_user": self.hr_manager},
				["reference_document_type", "reference_document_name", "message"],
			)
			by_message = {r.message: r for r in rows}
			self.assertEqual(len(rows), 2)  # a repeated user and Administrator add nothing
			self.assertEqual(by_message["Hello"].reference_document_type, "Resignation")
			self.assertEqual(by_message["Hello"].reference_document_name, resignation.name)
			self.assertEqual(by_message["Review"].reference_document_type, "Tenure Review")
			self.assertEqual(by_message["Review"].reference_document_name, review.name)
		finally:
			frappe.db.delete("PWA Notification", {"reference_document_name": resignation.name})
			frappe.db.delete("Version", {"ref_doctype": "Resignation", "docname": resignation.name})
			frappe.delete_doc("Resignation", resignation.name, force=True, ignore_permissions=True)
