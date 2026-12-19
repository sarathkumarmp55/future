"""The `mrf` approvals kind: HR Managers approve, reject or ask about a manpower requisition from the app.
Every user, employee and requisition is the test's own. The kind's tab is Future ESS's only, so these
tests call as ESS (test_connect_ess covers Future Connect getting none)."""

from unittest import mock

import frappe
from frappe.utils import add_days, getdate, today

from future.hr.mrf import flow
from future.hr.mrf.tests.utils import JD, LOCATION, MANAGER, MrfTestCase
from future.mobile.api.v1 import approvals
from future.mobile.kinds import KINDS, kind_for_doctype

ACTIONS = [
	{"action": "approve", "label": "Approve", "is_rejection": False},
	{"action": "reject", "label": "Reject", "is_rejection": True},
	{"action": "clarify", "label": "Ask clarification", "is_rejection": False},
]


class TestApprovalsMrf(MrfTestCase):
	def setUp(self):
		super().setUp()
		# these tests decide in one step (HR approves); the Director chain: test_mrf_chain
		self.set_settings(mrf_director_approval=0)
		patcher = mock.patch("future.mobile.kinds.mrf.client_app", return_value="ess")
		patcher.start()
		self.addCleanup(patcher.stop)

	def _status(self, name):
		return frappe.db.get_value("Job Requisition", name, "status")

	def test_registered_and_routed_by_doctype(self):
		self.assertEqual(kind_for_doctype("Job Requisition"), KINDS["mrf"])
		self.assertEqual(KINDS["mrf"].decide_ptype, "write")  # HR Manager's write on Job Requisition
		# only the MRF has a decision of its own
		self.assertEqual([k for k, kind in KINDS.items() if kind.extra_decisions], ["mrf"])

	def test_queue_for_hr_only(self):
		name = self.raise_mrf()
		asked = self.raise_mrf()
		self.as_user(self.hr_manager, flow.ask_clarification, asked, "Why?")
		frappe.set_user(self.hr_manager)
		self.assertEqual(approvals.counts()["mrf"], 1)
		rows = approvals.list("mrf")
		self.assertEqual([r["name"] for r in rows], [name])
		self.assertEqual(
			rows[0],
			{
				"name": name,
				"kind": "mrf",
				"employee": self.hod_emp,
				"employee_name": frappe.db.get_value("Employee", self.hod_emp, "employee_name"),
				"title": f"{MANAGER} (2)",
				"mrf_type": "New Position",
				"from_date": today(),
				"to_date": "2027-02-01",
				"status": "Open",
				"stage": "Verification",
			},
		)
		for user in (self.hr_user, self.hod_user, self.mgmt_user, self.requester_user):
			frappe.set_user(user)
			self.assertNotIn("mrf", approvals.counts(), user)
			self.assertEqual(approvals.list("mrf"), [], user)
			with self.assertRaises(frappe.PermissionError, msg=user):
				approvals.get("mrf", name)

	def test_detail_fields(self):
		name = self.raise_mrf(custom_mrf_type="Replacement", custom_replacement_for=self.emp)
		self.as_user(self.hr_manager, flow.ask_clarification, name, "Which campus?")
		self.as_user(self.hod_user, flow.answer, name, "Kochi")
		frappe.set_user(self.hr_manager)
		detail = approvals.get("mrf", name)
		expected = {
			"name": name,
			"kind": "mrf",
			"title": f"{MANAGER} (2)",
			"status": "Open",
			"mrf_status": "Pending",
			"employee": self.hod_emp,
			"department": self.child_dept,
			"designation": MANAGER,
			"mrf_type": "Replacement",
			"replacement_for": self.emp,
			"work_location": LOCATION,
			"job_description": JD,
			"no_of_positions": 2,
			"tat_category": "Managerial",
			"tat_days": 90,
			"tat_due": None,
			"days_left": None,
			"requested_by": self.hod_emp,
			"reason": "Admissions season",
			"expected_joining": "2027-02-01",
			"remarks": "Kochi preferred",
			"positions_filled": 0,
			"reject_reason": None,
			"can_withdraw": False,
			"decidable_in_app": True,
		}
		for key, value in expected.items():
			self.assertEqual(detail[key], value, key)
		self.assertEqual(
			detail["requested_by_name"], frappe.db.get_value("Employee", self.hod_emp, "employee_name")
		)
		self.assertEqual(
			detail["replacement_for_name"], frappe.db.get_value("Employee", self.emp, "employee_name")
		)
		self.assertEqual(len(detail["clarifications"]), 1)
		row = detail["clarifications"][0]
		self.assertEqual((row["question"], row["answer"]), ("Which campus?", "Kochi"))
		self.assertTrue(row["asked_on"] and row["answered_on"])
		self.assertEqual(row["asked_by_name"], "Hrmgr")
		self.assertEqual(detail["action_details"], ACTIONS)
		self.assertEqual(detail["actions"], ["approve", "reject", "clarify"])
		self.assertEqual(len(detail["progress"]), 1)

	def test_act_approve_reject_clarify(self):
		name = self.raise_mrf()
		frappe.set_user(self.hr_manager)
		with self.assertRaises(frappe.ValidationError):
			approvals.act("mrf", name, "clarify")  # the question is required
		with self.assertRaises(frappe.ValidationError):
			approvals.act("mrf", name, "hold")
		out = approvals.act("mrf", name, "clarify", reason="Budget approved?")
		self.assertEqual(out, {"name": name, "status": "Open", "docstatus": 0})
		self.assertEqual(self._status(name), "Clarification Requested")
		self.assertEqual(approvals.list("mrf"), [])
		with self.assertRaises(frappe.ValidationError):
			approvals.act("mrf", name, "approve")  # waiting for the answer
		self.assertEqual(approvals.get("mrf", name)["action_details"], [])
		self.as_user(self.hod_user, flow.answer, name, "Yes")
		frappe.set_user(self.hr_manager)
		out = approvals.act("mrf", name, "approve")
		self.assertEqual(out["status"], "Approved")
		self.assertEqual(self._status(name), "Open & Approved")
		detail = approvals.get("mrf", name)
		self.assertEqual(getdate(detail["tat_due"]), getdate(add_days(today(), 90)))
		self.assertEqual(detail["days_left"], 90)
		self.assertEqual(detail["action_details"], [])

		other = self.raise_mrf()
		frappe.set_user(self.hr_manager)
		with self.assertRaises(frappe.ValidationError):
			approvals.act("mrf", other, "reject")
		out = approvals.act("mrf", other, "reject", reason="No budget")
		self.assertEqual(out["status"], "Rejected")
		detail = approvals.get("mrf", other)
		self.assertEqual(detail["reject_reason"], "No budget")
		self.assertEqual(detail["progress"][0]["status"], "rejected")

	def test_own_mrf_not_decided(self):
		frappe.get_doc("User", self.hr_manager).add_roles("MRF Requester")
		hr_emp = self._emp("Hrown", self.hr_manager, department=self.other_dept)
		frappe.set_user(self.hr_manager)
		name = flow.create(self.values(department=self.other_dept))
		self.assertEqual(frappe.db.get_value("Job Requisition", name, "requested_by"), hr_emp)
		self.assertEqual(approvals.get("mrf", name)["action_details"], [])
		with self.assertRaises(frappe.PermissionError):
			approvals.act("mrf", name, "approve")

	def test_disabled_hides_tab(self):
		name = self.raise_mrf()
		frappe.set_user(self.hr_manager)
		self.assertIn("mrf", approvals.counts())
		frappe.set_user("Administrator")
		self.set_settings(mrf_enabled=0)
		frappe.set_user(self.hr_manager)
		self.assertNotIn("mrf", approvals.counts())
		self.assertEqual(approvals.list("mrf"), [])
		with self.assertRaises(frappe.PermissionError):
			approvals.get("mrf", name)
		with self.assertRaises(frappe.PermissionError):
			approvals.act("mrf", name, "approve")
		self.assertEqual(self._status(name), "Pending")
