from unittest import mock

import frappe
from frappe.utils import add_days, getdate, today

from future.hr.mrf import daily, flow, policy
from future.hr.mrf.tests.utils import EXECUTIVE, JD, MANAGER, MrfTestCase
from future.hr.performance.tests.utils import SETTINGS

DOCTYPE = "Job Requisition"


class TestMrf(MrfTestCase):
	def setUp(self):
		super().setUp()
		# these tests decide in one step (HR approves); the Director chain: test_mrf_chain
		self.set_settings(mrf_director_approval=0)

	def _doc(self, name):
		return frappe.get_doc(DOCTYPE, name)

	def test_hod_can_raise_for_own_department_only(self):
		self.assertTrue(policy.can_raise(self.hod_user, self.parent_dept))
		self.assertTrue(policy.can_raise(self.hod_user, self.child_dept))  # the subtree
		self.assertFalse(policy.can_raise(self.hod_user, self.other_dept))
		self.assertFalse(policy.can_raise(self.rm_user, self.child_dept))  # an RM is not an HOD
		self.assertFalse(policy.can_raise(self.emp_user, self.child_dept))
		with self.assertRaises(frappe.PermissionError):
			self.raise_mrf(self.hod_user, department=self.other_dept)
		name = self.raise_mrf(self.hod_user)
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "department"), self.child_dept)
		with self.assertRaises(frappe.PermissionError):
			self.raise_mrf(self.emp_user)

	def test_requester_role_and_management_can_raise(self):
		for user in (self.requester_user, self.mgmt_user):
			self.assertTrue(policy.can_raise(user, self.parent_dept), user)
			self.assertTrue(policy.can_raise(user, self.other_dept), user)
		name = self.raise_mrf(self.requester_user, department=self.parent_dept)
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "requested_by"), self.requester_emp)
		name = self.raise_mrf(self.mgmt_user, department=self.other_dept)
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "requested_by"), self.mgmt_emp)
		# the role named in settings, not a fixed one
		self.set_settings(mrf_requester_role="Mrftest Nobody")
		self.assertFalse(policy.can_raise(self.requester_user, self.other_dept))

	def test_jd_and_tat_filled_from_designation_rules(self):
		self.assertEqual(policy.tat_for(MANAGER), ("Managerial", 90))
		name = self.raise_mrf()
		doc = self._doc(name)
		self.assertEqual(doc.status, "Pending")
		self.assertEqual(doc.requested_by, self.hod_emp)
		self.assertEqual(doc.custom_jd, JD)
		self.assertEqual(doc.description, JD)  # HRMS's own (mandatory) description too
		self.assertEqual((doc.custom_tat_category, doc.custom_tat_days), ("Managerial", 90))
		self.assertIsNone(doc.custom_tat_due)  # the clock starts at approval
		self.assertEqual(doc.custom_mrf_type, "New Position")
		self.assertEqual(doc.no_of_positions, 2)
		self.assertEqual(doc.reason_for_requesting, "Admissions season")
		self.assertEqual(str(doc.custom_expected_joining), "2027-02-01")
		self.assertEqual(doc.custom_remarks, "Kochi preferred")
		# HR is told
		self.assertEqual(self.notified(self.hr_manager, f"New MRF: {MANAGER} (2)", name), 1)
		# a designation with no JD still saves (HRMS needs a description)
		name = self.raise_mrf(designation=EXECUTIVE)
		doc = self._doc(name)
		self.assertFalse(doc.custom_jd)
		self.assertTrue(doc.description)
		self.assertEqual((doc.custom_tat_category, doc.custom_tat_days), ("Executive", 30))

	def test_default_tat_row_used(self):
		# 1. the designation's row; 2. the blank Executive row
		self.set_tat([(MANAGER, "Managerial", 90), (None, "Managerial", 90), (None, "Executive", 45)])
		self.assertEqual(policy.tat_for(MANAGER), ("Managerial", 90))
		self.assertEqual(policy.tat_for(EXECUTIVE), ("Executive", 45))
		self.assertEqual(policy.tat_for(None), ("Executive", 45))
		# 3. the first blank row when there is no blank Executive one
		self.set_tat([(MANAGER, "Managerial", 90), (None, "Associate Manager", 20), (None, "Managerial", 60)])
		self.assertEqual(policy.tat_for(EXECUTIVE), ("Associate Manager", 20))
		# 4. nothing applies
		self.set_tat([(MANAGER, "Managerial", 90)])
		self.assertEqual(policy.tat_for(EXECUTIVE), ("Executive", 30))
		self.set_tat([])
		self.assertEqual(policy.tat_for(MANAGER), ("Executive", 30))

	def _save_rules(self, *rows):
		settings = frappe.get_single(SETTINGS)
		settings.set("mrf_tat_rules", [dict(zip(("designation", "category", "days"), r)) for r in rows])
		settings.save(ignore_permissions=True)

	def test_tat_rules_validated_in_settings(self):
		for rows in (
			((None, "Executive", 30), (None, "Executive", 40)),  # two defaults for one category
			((MANAGER, "Managerial", 90), (MANAGER, "Managerial", 60)),
			((MANAGER, "Managerial", 90), (MANAGER, "Executive", 30)),  # a designation listed twice
			((None, "Executive", 0),),
		):
			with self.assertRaises(frappe.ValidationError, msg=str(rows)):
				self._save_rules(*rows)
		# a designation row and blank rows of other categories
		self._save_rules((MANAGER, "Managerial", 90), (None, "Managerial", 90), (None, "Executive", 30))
		self.assertEqual(policy.tat_for(EXECUTIVE), ("Executive", 30))

	def test_replacement_needs_employee(self):
		with self.assertRaises(frappe.ValidationError):
			self.raise_mrf(custom_mrf_type="Replacement")
		name = self.raise_mrf(custom_mrf_type="Replacement", custom_replacement_for=self.emp)
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "custom_replacement_for"), self.emp)
		# a New Position carries no one to replace
		name = self.raise_mrf(custom_replacement_for=self.emp)
		self.assertFalse(frappe.db.get_value(DOCTYPE, name, "custom_replacement_for"))
		with self.assertRaises(frappe.ValidationError):
			self.raise_mrf(custom_mrf_type="Promotion")

	def test_approve_fixes_tat_due_once(self):
		name = self.raise_mrf(designation=EXECUTIVE)
		self.as_user(self.hr_manager, flow.approve, name)
		doc = self._doc(name)
		self.assertEqual(doc.status, "Open & Approved")
		self.assertEqual(getdate(doc.custom_tat_due), getdate(add_days(today(), 30)))
		self.assertEqual(doc.custom_decided_by, self.hr_manager)
		self.assertEqual(self.notified(self.hod_user, "Your MRF was approved", name), 1)
		# the rule changes, HR asks again, the requester answers, HR approves later: same due date
		self.set_tat([(EXECUTIVE, "Managerial", 90), (None, "Executive", 60)])
		self.as_user(self.hr_manager, flow.ask_clarification, name, "Which campus exactly?")
		self.assertEqual(self._doc(name).status, "Clarification Requested")
		self.as_user(self.hod_user, flow.answer, name, "Kochi")
		self.assertEqual(self._doc(name).status, "Pending")
		with mock.patch("future.hr.mrf.flow.today", return_value=add_days(today(), 10)):
			self.as_user(self.hr_manager, flow.approve, name)
		doc = self._doc(name)
		self.assertEqual(doc.status, "Open & Approved")
		self.assertEqual(getdate(doc.custom_tat_due), getdate(add_days(today(), 30)))
		self.assertEqual((doc.custom_tat_category, doc.custom_tat_days), ("Executive", 30))
		# a desk save of the approved MRF does not recompute either
		doc.custom_remarks = "edited"
		doc.save(ignore_permissions=True)
		self.assertEqual((doc.custom_tat_category, doc.custom_tat_days), ("Executive", 30))

	def test_clarification_round_trip(self):
		name = self.raise_mrf()
		with self.assertRaises(frappe.ValidationError):
			self.as_user(self.hr_manager, flow.ask_clarification, name, "  ")
		self.as_user(self.hr_manager, flow.ask_clarification, name, "Budget approved?")
		doc = self._doc(name)
		self.assertEqual(doc.status, "Clarification Requested")
		rows = doc.custom_clarification
		self.assertEqual(len(rows), 1)
		self.assertEqual((rows[0].question, rows[0].asked_by), ("Budget approved?", self.hr_manager))
		self.assertTrue(rows[0].asked_on)
		self.assertEqual(self.notified(self.hod_user, "Clarification needed on your MRF", name), 1)
		# not decidable while waiting for the answer
		with self.assertRaises(frappe.ValidationError):
			self.as_user(self.hr_manager, flow.approve, name)
		# only the requester answers, with an answer
		with self.assertRaises(frappe.PermissionError):
			self.as_user(self.emp_user, flow.answer, name, "Yes")
		with self.assertRaises(frappe.ValidationError):
			self.as_user(self.hod_user, flow.answer, name, "")
		self.as_user(self.hod_user, flow.answer, name, "Yes, by the board")
		doc = self._doc(name)
		self.assertEqual(doc.status, "Pending")
		self.assertEqual(doc.custom_clarification[0].answer, "Yes, by the board")
		self.assertTrue(doc.custom_clarification[0].answered_on)
		self.assertEqual(self.notified(self.hr_manager, "MRF clarification answered", name), 1)
		# nothing to answer now
		with self.assertRaises(frappe.ValidationError):
			self.as_user(self.hod_user, flow.answer, name, "Again")
		# a second round adds a row
		self.as_user(self.hr_manager, flow.ask_clarification, name, "Start date?")
		self.as_user(self.hod_user, flow.answer, name, "March")
		rows = self._doc(name).custom_clarification
		self.assertEqual(
			[(r.question, r.answer) for r in rows],
			[("Budget approved?", "Yes, by the board"), ("Start date?", "March")],
		)

	def test_reject_needs_reason(self):
		name = self.raise_mrf()
		with self.assertRaises(frappe.ValidationError):
			self.as_user(self.hr_manager, flow.reject, name, "")
		self.assertEqual(self._doc(name).status, "Pending")
		self.as_user(self.hr_manager, flow.reject, name, "No budget")
		doc = self._doc(name)
		self.assertEqual(doc.status, "Rejected")
		self.assertEqual(doc.custom_reject_reason, "No budget")
		self.assertEqual(doc.custom_decided_by, self.hr_manager)
		self.assertEqual(self.notified(self.hod_user, "Your MRF was rejected: No budget", name), 1)
		with self.assertRaises(frappe.ValidationError):
			self.as_user(self.hr_manager, flow.approve, name)

	def test_only_hr_manager_decides(self):
		name = self.raise_mrf()
		for user in (self.hr_user, self.hod_user, self.mgmt_user, self.emp_user):
			for fn, args in ((flow.approve, ()), (flow.reject, ("No",)), (flow.ask_clarification, ("Q?",))):
				with self.assertRaises(frappe.PermissionError, msg=f"{user} {fn.__name__}"):
					self.as_user(user, fn, name, *args)
		self.assertEqual(self._doc(name).status, "Pending")
		# switched off: every entry point refuses
		self.set_settings(mrf_enabled=0)
		with self.assertRaises(frappe.PermissionError):
			self.as_user(self.hr_manager, flow.approve, name)
		with self.assertRaises(frappe.PermissionError):
			self.raise_mrf()
		self.set_settings(mrf_enabled=1)
		self.as_user(self.hr_manager, flow.approve, name)
		self.assertEqual(self._doc(name).status, "Open & Approved")

	def test_positions_filled_count(self):
		name = self.raise_mrf()
		self.as_user(self.hr_manager, flow.approve, name)
		self.assertEqual(flow.positions_filled(name), 0)
		opening = frappe.get_doc(
			{
				"doctype": "Job Opening",
				"job_title": "Mrftest Opening",
				"designation": MANAGER,
				"company": frappe.db.get_value("Employee", self.hod_emp, "company"),
				"status": "Open",
				"job_requisition": name,
			}
		).insert(ignore_permissions=True)
		applicant = frappe.get_doc(
			{
				"doctype": "Job Applicant",
				"applicant_name": "Mrftest Applicant",
				"email_id": "applicant@mrftest.test",
				"job_title": opening.name,
			}
		).insert(ignore_permissions=True)
		other = frappe.get_doc(
			{"doctype": "Job Applicant", "applicant_name": "Mrftest Other", "email_id": "other@mrftest.test"}
		).insert(ignore_permissions=True)
		self._emp("Joined", job_applicant=applicant.name)
		self._emp("Elsewhere", job_applicant=other.name)  # not from this MRF's opening
		self.assertEqual(flow.positions_filled(name), 1)
		frappe.db.set_value(DOCTYPE, name, "custom_positions_filled", 2)
		self.assertEqual(flow.positions_filled(name), 3)

	def test_overdue_alert_once(self):
		late = self.raise_mrf()
		on_time = self.raise_mrf(designation=EXECUTIVE)
		pending = self.raise_mrf()
		for name in (late, on_time):
			self.as_user(self.hr_manager, flow.approve, name)
		frappe.db.set_value(DOCTYPE, late, "custom_tat_due", add_days(today(), -1))
		frappe.db.set_value(DOCTYPE, pending, "custom_tat_due", add_days(today(), -5))  # not approved
		subject = f"MRF past TAT: {MANAGER}"
		self.set_settings(mrf_enabled=0)
		self.assertEqual(daily.run(), {"alerted": 0})
		self.set_settings(mrf_enabled=1)
		self.assertEqual(daily.run(), {"alerted": 1})
		self.assertEqual(self.notified(self.hr_manager, subject, late), 1)
		self.assertEqual(self.notified(self.hr_manager, subject, pending), 0)
		self.assertEqual(self.notified(self.hr_manager, f"MRF past TAT: {EXECUTIVE}", on_time), 0)
		self.assertEqual(daily.run(add_days(today(), 1)), {"alerted": 0})  # once, not every day
		self.assertEqual(self.notified(self.hr_manager, subject, late), 1)
		# a filled requisition is not chased
		frappe.db.set_value(DOCTYPE, on_time, {"status": "Filled", "custom_tat_due": add_days(today(), -3)})
		self.assertEqual(daily.run(), {"alerted": 0})

	def test_desk_onload_banner(self):
		name = self.raise_mrf()
		self.as_user(self.hr_manager, flow.approve, name)
		frappe.set_user(self.hr_manager)
		doc = frappe.get_doc(DOCTYPE, name)
		doc.run_method("onload")
		info = doc.get_onload().get("mrf")
		frappe.set_user("Administrator")
		self.assertEqual(info["positions_filled"], 0)
		self.assertEqual(info["days_left"], 90)
		self.assertFalse(info["can_decide"])  # approved: only a clarification can be asked
		self.assertTrue(info["can_ask"])

	# fix round 1: Desk keeps HRMS's behaviour while MRF is off; decision statuses only through the flow

	def _desk(self, **fields):
		"""A Job Requisition as Desk saves it (no MRF flow)."""
		return frappe.get_doc(
			{
				"doctype": DOCTYPE,
				"designation": MANAGER,
				"no_of_positions": 1,
				"expected_compensation": 0,
				"company": frappe.db.get_value("Employee", self.hod_emp, "company"),
				"requested_by": self.hod_emp,
				"description": "Desk",
				**fields,
			}
		).insert(ignore_permissions=True)

	def test_mrf_fields_required_only_when_on(self):
		self.set_settings(mrf_enabled=0)
		doc = self._desk(custom_mrf_type=None)  # no location, no type: HRMS as before
		self.assertFalse(doc.custom_work_location)
		self.set_settings(mrf_enabled=1)
		with self.assertRaisesRegex(frappe.ValidationError, "Work Location is required"):
			self._desk()
		with self.assertRaisesRegex(frappe.ValidationError, "Replacement For"):
			self._desk(
				custom_work_location=self.values()["custom_work_location"], custom_mrf_type="Replacement"
			)
		# an existing, already decided requisition without a location still re-saves
		name = self.raise_mrf()
		self.as_user(self.hr_manager, flow.approve, name)
		frappe.db.set_value(DOCTYPE, name, "custom_work_location", None)
		approved = self._doc(name)
		approved.custom_remarks = "re-saved"
		approved.save(ignore_permissions=True)
		self.assertEqual(self._doc(name).custom_remarks, "re-saved")

	def test_status_changes_only_through_mrf_actions(self):
		name = self.raise_mrf()
		for status in ("Open & Approved", "Rejected", "Clarification Requested"):
			doc = self._doc(name)
			doc.status = status
			with self.assertRaisesRegex(frappe.ValidationError, "Use the MRF buttons", msg=status):
				doc.save(ignore_permissions=True)
		self.assertEqual(self._doc(name).status, "Pending")
		self.as_user(self.hr_manager, flow.approve, name)
		self.assertEqual(self._doc(name).status, "Open & Approved")
		# HRMS's own path: closing the Job Opening marks the requisition Filled
		opening = frappe.get_doc(
			{
				"doctype": "Job Opening",
				"job_title": "Mrftest Opening",
				"designation": MANAGER,
				"company": frappe.db.get_value("Employee", self.hod_emp, "company"),
				"status": "Open",
				"job_requisition": name,
			}
		).insert(ignore_permissions=True)
		opening.status = "Closed"
		opening.save(ignore_permissions=True)
		self.assertEqual(self._doc(name).status, "Filled")
		# and a Filled requisition may be re-opened
		doc = self._doc(name)
		doc.status = "Open & Approved"
		doc.save(ignore_permissions=True)
		self.assertEqual(self._doc(name).status, "Open & Approved")
		# switched off: Desk sets the status as HRMS allows
		other = self.raise_mrf()
		self.set_settings(mrf_enabled=0)
		doc = self._doc(other)
		doc.status = "Rejected"
		doc.save(ignore_permissions=True)
		self.assertEqual(self._doc(other).status, "Rejected")
