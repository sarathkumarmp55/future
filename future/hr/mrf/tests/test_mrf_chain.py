"""MRF reason, who raises, and the chain HR verify -> Director approval (2026-12-18 client answers)."""

from unittest import mock

import frappe
from frappe.utils import add_days, getdate, today

from future.hr.mrf import flow, permissions, policy
from future.hr.mrf.tests.utils import MANAGER, MrfTestCase
from future.mobile.api.v1 import approvals
from future.mobile.connect import mrf as api
from future.mobile.kinds.mrf import MrfKind

DOCTYPE = "Job Requisition"
VERIFICATION = "Verification"
DIRECTOR = "Director Approval"
TALENT = "Talent Manager"


class TestMrfChain(MrfTestCase):
	def setUp(self):
		super().setUp()
		self.set_settings(mrf_director_approval=1, mrf_verifier_role="HR Manager", mrf_hr_department=None)
		self.hr_emp = self._emp("Hrmgr", self.hr_manager, department=self.other_dept)
		# a director needs no role of their own: the department names them
		self.director = self._user("Director", ("Employee",))
		frappe.db.set_value("Department", self.parent_dept, "custom_director", self.director)

	def _doc(self, name):
		return frappe.get_doc(DOCTYPE, name)

	def _verified(self, **overrides):
		name = self.raise_mrf(**overrides)
		self.as_user(self.hr_manager, flow.verify, name)
		return name

	def test_reason_required(self):
		for reason in ("", "   ", None):
			with self.assertRaisesRegex(frappe.ValidationError, "Reason for Recruitment is required."):
				self.raise_mrf(reason_for_requesting=reason)
		name = self.raise_mrf()
		doc = self._doc(name)
		doc.reason_for_requesting = ""
		with self.assertRaisesRegex(frappe.ValidationError, "Reason for Recruitment is required."):
			doc.save(ignore_permissions=True)
		# switched off: Job Requisition is HRMS's again
		self.set_settings(mrf_enabled=0)
		doc = self._doc(name)
		doc.reason_for_requesting = ""
		doc.save(ignore_permissions=True)

	def test_raise_rules(self):
		self.assertTrue(policy.can_raise(self.hod_user, self.child_dept))
		self.assertFalse(policy.can_raise(self.hod_user, self.other_dept))
		self.assertTrue(policy.can_raise(self.mgmt_user, self.other_dept))
		self.assertTrue(policy.can_raise(self.mgmt_user, self.child_dept))
		# the verifier role: HR's own department only, once it is set
		self.assertFalse(policy.can_raise(self.hr_manager, self.other_dept))
		self.set_settings(mrf_hr_department=self.other_dept)
		self.assertTrue(policy.can_raise(self.hr_manager, self.other_dept))
		self.assertFalse(policy.can_raise(self.hr_manager, self.child_dept))
		self.assertFalse(policy.can_raise(self.hr_user, self.other_dept))  # HR User is not the verifier
		departments = self.as_user(self.hr_manager, api.options)["departments"]
		self.assertEqual([d["name"] for d in departments], [self.other_dept])
		with self.assertRaises(frappe.PermissionError):
			self.raise_mrf(self.hr_manager, department=self.child_dept)

	def test_verify_then_director(self):
		name = self.raise_mrf()
		doc = self._doc(name)
		self.assertEqual((doc.status, doc.custom_stage), ("Pending", VERIFICATION))
		self.assertEqual(permissions.stage(doc), VERIFICATION)
		self.assertEqual(self.notified(self.hr_manager, f"New MRF: {MANAGER} (2)", name), 1)
		self.assertEqual(self.notified(self.director, f"New MRF: {MANAGER} (2)", name), 0)
		# the director cannot act before HR verifies
		with self.assertRaises(frappe.PermissionError):
			self.as_user(self.director, flow.approve, name)
		self.as_user(self.hr_manager, flow.verify, name)
		doc = self._doc(name)
		self.assertEqual((doc.status, doc.custom_stage), ("Pending", DIRECTOR))
		self.assertEqual(doc.custom_verified_by, self.hr_manager)
		self.assertTrue(doc.custom_verified_on)
		self.assertEqual(doc.custom_director, self.director)
		self.assertIsNone(doc.custom_tat_due)
		self.assertEqual(self.notified(self.director, f"MRF to approve: {MANAGER} (2)", name), 1)
		# HR cannot approve for the director, nor verify twice
		with self.assertRaises(frappe.PermissionError):
			self.as_user(self.hr_manager, flow.approve, name)
		with self.assertRaises(frappe.ValidationError):
			self.as_user(self.hr_manager, flow.verify, name)
		self.assertTrue(permissions.can_approve(doc, self.director))
		self.assertFalse(permissions.can_verify(doc, self.director))
		self.as_user(self.director, flow.approve, name)
		doc = self._doc(name)
		self.assertEqual(doc.status, "Open & Approved")
		self.assertEqual(getdate(doc.custom_tat_due), getdate(add_days(today(), 90)))
		self.assertEqual(doc.custom_decided_by, self.director)
		self.assertEqual(self.notified(self.hod_user, "Your MRF was approved", name), 1)
		# the requester's app shows the stage and the people
		out = self.as_user(self.hod_user, api.get, name)
		self.assertEqual(out["stage"], DIRECTOR)
		self.assertEqual(out["verified_by_name"], "Hrmgr Perftest")  # the HR Manager's employee name
		self.assertEqual(out["director_name"], "Director")
		self.assertFalse(out["can_verify"] or out["can_approve"])

	def test_old_approve_is_stage_action(self):
		"""ESS 1.0.1 calls approve: at Verification it verifies."""
		name = self.raise_mrf()
		self.as_user(self.hr_manager, flow.approve, name)
		doc = self._doc(name)
		self.assertEqual((doc.status, doc.custom_stage), ("Pending", DIRECTOR))
		self.assertEqual(doc.custom_verified_by, self.hr_manager)

	def test_blank_stage_is_verification(self):
		name = self.raise_mrf()
		frappe.db.set_value(DOCTYPE, name, {"custom_stage": None, "custom_director": None})
		doc = self._doc(name)
		self.assertEqual(permissions.stage(doc), VERIFICATION)
		for user in (self.director, self.mgmt_user):
			self.assertFalse(permissions.can_approve(doc, user), user)
			for fn, args in ((flow.approve, ()), (flow.reject, ("No",)), (flow.ask_clarification, ("Q?",))):
				with self.assertRaises(frappe.PermissionError, msg=f"{user} {fn.__name__}"):
					self.as_user(user, fn, name, *args)
		self.assertTrue(permissions.can_verify(doc, self.hr_manager))
		self.as_user(self.hr_manager, flow.verify, name)
		doc = self._doc(name)
		self.assertEqual(
			(doc.status, doc.custom_stage, doc.custom_director), ("Pending", DIRECTOR, self.director)
		)

	def test_director_resolution(self):
		# the parent department's director serves its children
		self.assertEqual(policy.director_for(self.child_dept, None), self.director)
		self.assertEqual(policy.director_for(self.parent_dept, None), self.director)
		frappe.db.set_value("Department", self.parent_dept, "custom_director", None)
		# none: the HOD's reporting manager, when they hold the management role
		boss_user = self._user("Boss", ("Management",))
		boss = self._emp("Boss", boss_user)
		frappe.db.set_value("Employee", self.hod_emp, "reports_to", boss)
		self.assertEqual(policy.director_for(self.child_dept, None), boss_user)
		frappe.db.set_value("Employee", self.hod_emp, "reports_to", self.rm_emp)  # no management role
		self.assertIsNone(policy.director_for(self.child_dept, None))
		# set directly (no nested-set update): taken back before tearDown deletes the employees
		frappe.db.set_value("Employee", self.hod_emp, "reports_to", None)
		# none at all: any management holder approves, never anyone else
		name = self._verified()
		doc = self._doc(name)
		self.assertEqual(doc.custom_stage, DIRECTOR)
		self.assertFalse(doc.custom_director)
		self.assertTrue(permissions.can_approve(doc, self.mgmt_user))
		for user in (self.hr_manager, self.director, self.rm_user):
			self.assertFalse(permissions.can_approve(doc, user), user)
		self.assertEqual(self.notified(self.mgmt_user, f"MRF to approve: {MANAGER} (2)", name), 1)
		self.as_user(self.mgmt_user, flow.approve, name)
		self.assertEqual(self._doc(name).status, "Open & Approved")

	def test_director_re_resolved_on_entry(self):
		name = self._verified()
		self.as_user(self.director, flow.ask_clarification, name, "Budget?")
		new_director = self._user("Newdir", ("Employee",))
		frappe.db.set_value("Department", self.parent_dept, "custom_director", new_director)
		self.as_user(self.hod_user, flow.answer, name, "Approved by board")
		self.assertEqual(self._doc(name).custom_director, new_director)
		with self.assertRaises(frappe.PermissionError):
			self.as_user(self.director, flow.approve, name)
		self.as_user(new_director, flow.approve, name)
		self.assertEqual(self._doc(name).status, "Open & Approved")

	def test_director_setting_off(self):
		self.set_settings(mrf_director_approval=0)
		name = self.raise_mrf()
		self.as_user(self.hr_manager, flow.verify, name)
		doc = self._doc(name)
		self.assertEqual(doc.status, "Open & Approved")
		self.assertEqual(doc.custom_verified_by, self.hr_manager)
		self.assertEqual(doc.custom_decided_by, self.hr_manager)
		self.assertEqual(getdate(doc.custom_tat_due), getdate(add_days(today(), 90)))
		self.assertEqual(self.notified(self.hod_user, "Your MRF was approved", name), 1)

	def test_verifier_raiser_starts_at_director(self):
		self.set_settings(mrf_hr_department=self.other_dept)
		frappe.db.set_value("Department", self.other_dept, "custom_director", self.director)
		name = self.raise_mrf(self.hr_manager, department=self.other_dept)
		doc = self._doc(name)
		self.assertEqual((doc.status, doc.custom_stage), ("Pending", DIRECTOR))
		self.assertEqual(doc.custom_director, self.director)
		self.assertFalse(doc.custom_verified_by)
		self.assertEqual(self.notified(self.director, f"New MRF: {MANAGER} (2)", name), 1)
		# the raiser decides nothing of their own
		for fn, args in (
			(flow.approve, ()),
			(flow.verify, ()),
			(flow.reject, ("No",)),
			(flow.ask_clarification, ("Q?",)),
		):
			with self.assertRaises(frappe.PermissionError, msg=fn.__name__):
				self.as_user(self.hr_manager, fn, name, *args)
		self.as_user(self.director, flow.approve, name)
		self.assertEqual(self._doc(name).status, "Open & Approved")

	def test_director_cannot_decide_own(self):
		frappe.get_doc("User", self.director).add_roles("Management")
		self._emp("Director", self.director, department=self.other_dept)
		name = self.raise_mrf(self.director)  # the director raises for their own department
		self.as_user(self.hr_manager, flow.verify, name)
		doc = self._doc(name)
		self.assertEqual(doc.custom_stage, DIRECTOR)
		self.assertNotEqual(doc.custom_director, self.director)
		self.assertFalse(permissions.can_approve(doc, self.director))
		for fn, args in ((flow.approve, ()), (flow.reject, ("No",)), (flow.ask_clarification, ("Q?",))):
			with self.assertRaises(frappe.PermissionError, msg=fn.__name__):
				self.as_user(self.director, fn, name, *args)
		self.assertEqual(self._doc(name).status, "Pending")

	def test_clarification_returns_to_stage(self):
		# asked at Verification: back to Verification
		name = self.raise_mrf()
		self.as_user(self.hr_manager, flow.ask_clarification, name, "Why two?")
		self.as_user(self.hod_user, flow.answer, name, "Two campuses")
		doc = self._doc(name)
		self.assertEqual((doc.status, doc.custom_stage), ("Pending", VERIFICATION))
		self.assertEqual(doc.custom_clarification[0].stage, VERIFICATION)
		# asked by the director: back to the director, not to HR
		self.as_user(self.hr_manager, flow.verify, name)
		self.as_user(self.director, flow.ask_clarification, name, "Budget?")
		doc = self._doc(name)
		self.assertEqual(doc.status, "Clarification Requested")
		self.assertEqual(doc.custom_clarification[-1].stage, DIRECTOR)
		self.assertEqual(self.notified(self.hod_user, "Clarification needed on your MRF", name), 2)
		self.as_user(self.hod_user, flow.answer, name, "Yes")
		doc = self._doc(name)
		self.assertEqual((doc.status, doc.custom_stage), ("Pending", DIRECTOR))
		self.assertEqual(self.notified(self.director, "MRF clarification answered", name), 1)
		with self.assertRaises(frappe.PermissionError):
			self.as_user(self.hr_manager, flow.approve, name)
		self.as_user(self.director, flow.approve, name)
		self.assertEqual(self._doc(name).status, "Open & Approved")

	def test_verifier_role_setting(self):
		if not frappe.db.exists("Role", TALENT):
			frappe.get_doc({"doctype": "Role", "role_name": TALENT}).insert(ignore_permissions=True)
			self.roles.append(TALENT)
		talent = self._user("Talent", (TALENT,))
		self.set_settings(mrf_verifier_role=TALENT)
		name = self.raise_mrf()
		self.assertEqual(self.notified(talent, f"New MRF: {MANAGER} (2)", name), 1)
		for fn in (flow.verify, flow.approve):
			with self.assertRaises(frappe.PermissionError, msg=fn.__name__):
				self.as_user(self.hr_manager, fn, name)
		self.as_user(talent, flow.verify, name)
		doc = self._doc(name)
		self.assertEqual((doc.custom_stage, doc.custom_verified_by), (DIRECTOR, talent))

	def test_queue_by_stage(self):
		at_verification = self.raise_mrf()
		at_director = self._verified()
		# another department, no director: any management holder
		elsewhere = self.raise_mrf(self.requester_user, department=self.other_dept)
		self.as_user(self.hr_manager, flow.verify, elsewhere)
		kind = MrfKind()
		with mock.patch("future.mobile.kinds.mrf.client_app", return_value="ess"):
			self.assertEqual([r.name for r in kind.queue(self.hr_manager)], [at_verification])
			self.assertEqual([r.name for r in kind.queue(self.director)], [at_director])
			self.assertEqual([r.name for r in kind.queue(self.mgmt_user)], [elsewhere])
			self.assertEqual(kind.count(self.director), 1)
			self.assertEqual(kind.queue(self.hod_user), [])

	def test_director_decides_in_app(self):
		name = self._verified()
		with mock.patch("future.mobile.kinds.mrf.client_app", return_value="ess"):
			frappe.set_user(self.hr_manager)
			self.assertEqual(approvals.get("mrf", name)["action_details"], [])  # not HR's stage
			with self.assertRaises(frappe.PermissionError):
				approvals.act("mrf", name, "approve")
			frappe.set_user(self.director)
			self.assertEqual(approvals.counts()["mrf"], 1)
			detail = approvals.get("mrf", name)
			self.assertEqual(detail["actions"], ["approve", "reject", "clarify"])
			self.assertEqual(
				(detail["stage"], detail["can_approve"], detail["can_verify"]), (DIRECTOR, True, False)
			)
			out = approvals.act("mrf", name, "approve")
			frappe.set_user("Administrator")
		self.assertEqual(out["status"], "Approved")
		self.assertEqual(self._doc(name).custom_decided_by, self.director)

	def test_stage_changes_only_through_flow(self):
		name = self.raise_mrf()
		for field, value in (
			("custom_stage", DIRECTOR),
			("custom_verified_by", self.hr_manager),
			("custom_director", self.director),
		):
			doc = self._doc(name)
			doc.set(field, value)
			with self.assertRaisesRegex(frappe.ValidationError, "Use the MRF buttons", msg=field):
				doc.save(ignore_permissions=True)
		# a Desk-made requisition starts at Verification whatever it was given
		doc = frappe.get_doc(
			{
				"doctype": DOCTYPE,
				"designation": MANAGER,
				"department": self.child_dept,
				"no_of_positions": 1,
				"expected_compensation": 0,
				"company": frappe.db.get_value("Employee", self.hod_emp, "company"),
				"requested_by": self.hod_emp,
				"description": "Desk",
				"reason_for_requesting": "Desk",
				"custom_work_location": self.values()["custom_work_location"],
				"custom_mrf_type": "New Position",
				"custom_stage": DIRECTOR,
				"custom_verified_by": self.hr_manager,
			}
		).insert(ignore_permissions=True)
		self.assertEqual((doc.custom_stage, doc.custom_verified_by), (VERIFICATION, None))
		# a decided requisition is not put back to Pending by hand
		self.as_user(self.hr_manager, flow.reject, name, "No budget")
		doc = self._doc(name)
		doc.status = "Pending"
		with self.assertRaisesRegex(frappe.ValidationError, "Use the MRF buttons"):
			doc.save(ignore_permissions=True)
