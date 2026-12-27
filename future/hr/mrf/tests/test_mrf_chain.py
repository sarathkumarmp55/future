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
		mine = {at_verification, at_director, elsewhere}  # the site may hold other MRFs (demo data)

		def queue(user):
			return [r.name for r in kind.queue(user) if r.name in mine]

		with mock.patch("future.mobile.kinds.mrf.client_app", return_value="ess"):
			self.assertEqual(queue(self.hr_manager), [at_verification])
			self.assertEqual(queue(self.director), [at_director])
			self.assertEqual(queue(self.mgmt_user), [elsewhere])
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

	# fix round 1

	def _share(self, name, user):
		return frappe.db.get_value(
			"DocShare",
			{"share_doctype": DOCTYPE, "share_name": name, "user": user},
			["read", "write"],
			as_dict=True,
		)

	def _opening(self, name):
		return frappe.get_doc(
			{
				"doctype": "Job Opening",
				"job_title": "Mrftest Chain Opening",
				"designation": MANAGER,
				"company": frappe.db.get_value("Employee", self.hod_emp, "company"),
				"status": "Open",
				"job_requisition": name,
			}
		).insert(ignore_permissions=True)

	def test_filled_path_cannot_skip_director(self):
		name = self.raise_mrf()
		for status in ("Filled", "On Hold", "Cancelled"):
			doc = self._doc(name)
			doc.status = status
			with self.assertRaisesRegex(frappe.ValidationError, "Use the MRF buttons", msg=status):
				doc.save(ignore_permissions=True)
		# nor by setting the approval's own fields by hand
		doc = self._doc(name)
		doc.custom_tat_due = today()
		with self.assertRaisesRegex(frappe.ValidationError, "Use the MRF buttons"):
			doc.save(ignore_permissions=True)
		# waiting for an answer: no manual status either
		self.as_user(self.hr_manager, flow.ask_clarification, name, "Why?")
		doc = self._doc(name)
		doc.status = "Filled"
		with self.assertRaisesRegex(frappe.ValidationError, "Use the MRF buttons"):
			doc.save(ignore_permissions=True)
		self.assertEqual(self._doc(name).status, "Clarification Requested")
		# approved through the chain: Filled and back, On Hold and back, as HRMS allows
		self.as_user(self.hod_user, flow.answer, name, "Two campuses")
		self.as_user(self.hr_manager, flow.verify, name)
		self.as_user(self.director, flow.approve, name)
		for status in ("Filled", "Open & Approved", "On Hold", "Open & Approved"):
			doc = self._doc(name)
			doc.status = status
			doc.save(ignore_permissions=True)
			self.assertEqual(self._doc(name).status, status)

	def test_job_opening_close_skips_unapproved(self):
		"""HRMS's Job Opening close saves its requisition as Filled; one never approved stays as it was
		and the opening still closes (the daily close of expired openings must not fail)."""
		pending = self.raise_mrf()
		opening = self._opening(pending)
		opening.status = "Closed"
		opening.save(ignore_permissions=True)
		self.assertEqual(frappe.db.get_value("Job Opening", opening.name, "status"), "Closed")
		self.assertEqual(self._doc(pending).status, "Pending")
		frappe.delete_doc("Job Opening", opening.name, force=True, ignore_permissions=True)

	def test_requester_change_cannot_self_decide(self):
		both = self._user("Both", ("HR Manager", "Management"))
		self._emp("Both", both, department=self.other_dept)
		name = self.raise_mrf(both)
		self.assertEqual(self._doc(name).custom_stage, DIRECTOR)  # a verifier raised it
		for field, value in (("requested_by", self.emp), ("department", self.other_dept)):
			doc = self._doc(name)
			doc.set(field, value)
			with self.assertRaisesRegex(frappe.ValidationError, "cannot be changed", msg=field):
				doc.save(ignore_permissions=True)
		# even when it is changed behind the flow's back, the raiser (owner) does not approve it at
		# Director Approval (fix round 2: at Verification "own" is requested_by only)
		frappe.db.set_value(DOCTYPE, name, {"requested_by": self.emp, "custom_director": None})
		self.assertFalse(permissions.can_approve(self._doc(name), both))
		with self.assertRaises(frappe.PermissionError):
			self.as_user(both, flow.approve, name)
		frappe.db.set_value(DOCTYPE, name, "requested_by", self.hod_emp)  # tearDown finds it

	def test_share_follows_director(self):
		name = self._verified()
		self.assertEqual(self._share(name, self.director), {"read": 1, "write": 1})
		self.as_user(self.director, flow.ask_clarification, name, "Budget?")
		new_director = self._user("Newdir", ("Employee",))
		frappe.db.set_value("Department", self.parent_dept, "custom_director", new_director)
		self.as_user(self.hod_user, flow.answer, name, "Yes")
		self.assertIsNone(self._share(name, self.director))  # replaced: no access left through us
		self.assertEqual(self._share(name, new_director), {"read": 1, "write": 1})
		self.as_user(new_director, flow.approve, name)
		self.assertEqual(self._share(name, new_director), {"read": 1, "write": 0})  # still reads it
		# no director: the management holders' shares go once it is decided
		frappe.db.set_value("Department", self.parent_dept, "custom_director", None)
		other = self._verified()
		self.assertEqual(self._share(other, self.mgmt_user), {"read": 1, "write": 1})
		self.as_user(self.mgmt_user, flow.reject, other, "No budget")
		self.assertIsNone(self._share(other, self.mgmt_user))

	def test_queue_needs_access(self):
		"""A management holder given the role after the requisition reached the Director has no share:
		the app would refuse their decision, so it is not in their queue."""
		frappe.db.set_value("Department", self.parent_dept, "custom_director", None)
		name = self._verified()
		late = self._user("Latemgmt", ("Management",))
		kind = MrfKind()
		with mock.patch("future.mobile.kinds.mrf.client_app", return_value="ess"):
			self.assertEqual([r.name for r in kind.queue(self.mgmt_user)], [name])
			self.assertEqual(kind.queue(late), [])
			self.assertEqual(kind.count(late), 0)

	def test_answer_after_director_switched_off(self):
		name = self._verified()
		self.as_user(self.director, flow.ask_clarification, name, "Budget?")
		self.set_settings(mrf_director_approval=0)
		self.as_user(self.hod_user, flow.answer, name, "Yes")
		doc = self._doc(name)
		# back to the verifier (whose Verify now approves), never approved by the requester's answer
		self.assertEqual((doc.status, doc.custom_stage), ("Pending", VERIFICATION))
		self.as_user(self.hr_manager, flow.verify, name)
		self.assertEqual(self._doc(name).status, "Open & Approved")

	def test_is_decider_ignores_own(self):
		own = self.raise_mrf(self.mgmt_user, department=self.other_dept)  # no director there
		self.as_user(self.hr_manager, flow.verify, own)
		self.assertFalse(self._doc(own).custom_director)
		self.assertFalse(permissions.is_decider(self.mgmt_user))
		other = self.raise_mrf(self.requester_user, department=self.other_dept)
		self.as_user(self.hr_manager, flow.verify, other)
		self.assertTrue(permissions.is_decider(self.mgmt_user))

	# fix round 2

	def _legacy(self, status):
		"""A requisition HR approved under plain HRMS: no stage marks, no TAT due, not marked approved."""
		name = self.raise_mrf()
		frappe.db.set_value(
			DOCTYPE,
			name,
			{
				"status": status,
				"custom_stage": None,
				"custom_tat_due": None,
				"custom_was_approved": 0,
				"custom_decided_by": None,
			},
		)
		return name

	def test_legacy_approved_patched(self):
		from future.hr.mrf import daily
		from future.patches import mrf_mark_legacy_approved

		approved = self._legacy("Open & Approved")
		held = self._legacy("On Hold")
		filled = self._legacy("Filled")
		pending = self.raise_mrf()
		mrf_mark_legacy_approved.execute()
		for name in (approved, held, filled):
			self.assertEqual(frappe.db.get_value(DOCTYPE, name, "custom_was_approved"), 1, name)
			self.assertIsNone(frappe.db.get_value(DOCTYPE, name, "custom_tat_due"), name)
		self.assertEqual(frappe.db.get_value(DOCTYPE, pending, "custom_was_approved"), 0)
		# no TAT alert for the old rows (they have no TAT due)
		daily.run()
		self.assertEqual(
			frappe.db.count(
				"PWA Notification",
				{
					"reference_document_name": ("in", [approved, held, filled]),
					"message": ("like", "MRF past TAT%"),
				},
			),
			0,
		)
		# HRMS's own statuses work for them again
		doc = self._doc(held)
		doc.status = "Open & Approved"
		doc.save(ignore_permissions=True)
		self.assertEqual(self._doc(held).status, "Open & Approved")
		doc = self._doc(held)
		doc.status = "Filled"
		doc.save(ignore_permissions=True)
		self.assertEqual(self._doc(held).status, "Filled")
		opening = self._opening(approved)
		opening.status = "Closed"
		opening.save(ignore_permissions=True)
		self.assertEqual(self._doc(approved).status, "Filled")
		frappe.delete_doc("Job Opening", opening.name, force=True, ignore_permissions=True)
		# a requisition approved through the flow is marked too, and the mark is flow-only
		self.set_settings(mrf_director_approval=0)
		self.as_user(self.hr_manager, flow.verify, pending)
		self.assertEqual(self._doc(pending).custom_was_approved, 1)
		doc = self._doc(filled)
		doc.custom_was_approved = 0
		with self.assertRaisesRegex(frappe.ValidationError, "Use the MRF buttons"):
			doc.save(ignore_permissions=True)

	def test_hr_enters_for_hod_and_verifies(self):
		"""HR makes the requisition in Desk for the HOD (owner HR, requested_by the HOD): HR verifies it."""
		frappe.set_user(self.hr_manager)
		try:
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
					"reason_for_requesting": "Entered by HR",
					"custom_work_location": self.values()["custom_work_location"],
					"custom_mrf_type": "New Position",
				}
			).insert(ignore_permissions=True)  # the owner is the session user, HR
		finally:
			frappe.set_user("Administrator")
		self.assertEqual((doc.owner, doc.custom_stage), (self.hr_manager, VERIFICATION))
		self.assertTrue(permissions.can_verify(doc, self.hr_manager))
		self.as_user(self.hr_manager, flow.verify, doc.name)
		self.assertEqual(self._doc(doc.name).custom_stage, DIRECTOR)

	def test_owner_never_approves_at_director(self):
		"""M (HR Manager and Management) enters the requisition for the HOD in Desk and verifies it; with no
		director, management approves, but never M."""
		frappe.db.set_value("Department", self.parent_dept, "custom_director", None)
		both = self._user("Both", ("HR Manager", "Management"))
		frappe.set_user(both)
		try:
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
					"reason_for_requesting": "Entered by M",
					"custom_work_location": self.values()["custom_work_location"],
					"custom_mrf_type": "New Position",
				}
			).insert(ignore_permissions=True)
		finally:
			frappe.set_user("Administrator")
		self.as_user(both, flow.verify, doc.name)
		doc = self._doc(doc.name)
		self.assertEqual((doc.custom_stage, doc.custom_director), (DIRECTOR, None))
		self.assertFalse(permissions.can_approve(doc, both))
		self.assertTrue(permissions.can_approve(doc, self.mgmt_user))
		for fn, args in ((flow.approve, ()), (flow.reject, ("No",)), (flow.ask_clarification, ("Q?",))):
			with self.assertRaises(frappe.PermissionError, msg=fn.__name__):
				self.as_user(both, fn, doc.name, *args)
		self.assertNotIn(both, permissions.director_users(doc))

	# fix round 3

	def test_forged_insert_flags_cleared(self):
		doc = frappe.get_doc(
			{
				"doctype": DOCTYPE,
				"designation": MANAGER,
				"department": self.child_dept,
				"no_of_positions": 1,
				"expected_compensation": 0,
				"company": frappe.db.get_value("Employee", self.hod_emp, "company"),
				"requested_by": self.hod_emp,
				"description": "Import",
				"reason_for_requesting": "Import",
				"custom_work_location": self.values()["custom_work_location"],
				"custom_mrf_type": "New Position",
				"custom_was_approved": 1,
				"custom_tat_due": today(),
				"custom_decided_by": self.hr_manager,
			}
		).insert(ignore_permissions=True)
		doc = self._doc(doc.name)
		self.assertEqual(
			(doc.custom_was_approved, doc.custom_tat_due, doc.custom_decided_by), (0, None, None)
		)
		self.as_user(self.hr_manager, flow.reject, doc.name, "No budget")
		for status in ("Open & Approved", "Filled"):
			doc = self._doc(doc.name)
			doc.status = status
			with self.assertRaisesRegex(frappe.ValidationError, "Use the MRF buttons", msg=status):
				doc.save(ignore_permissions=True)

	def test_rejected_after_approval_cannot_reopen(self):
		"""Approved, asked about, then rejected: the approval no longer counts (On Hold is no way round)."""
		name = self._verified()
		self.as_user(self.director, flow.approve, name)
		self.as_user(self.director, flow.ask_clarification, name, "Still needed?")
		self.as_user(self.director, flow.reject, name, "Not needed")
		doc = self._doc(name)
		self.assertEqual((doc.status, doc.custom_was_approved, doc.custom_tat_due), ("Rejected", 0, None))
		doc.status = "Open & Approved"
		with self.assertRaisesRegex(frappe.ValidationError, "Use the MRF buttons"):
			doc.save(ignore_permissions=True)
		doc = self._doc(name)
		doc.status = "On Hold"
		doc.save(ignore_permissions=True)
		doc = self._doc(name)
		doc.status = "Open & Approved"
		with self.assertRaisesRegex(frappe.ValidationError, "Use the MRF buttons"):
			doc.save(ignore_permissions=True)

	def test_verifier_requester_refused_at_verification(self):
		# a verifier's own MRF starts at Verification when there is no Director step
		self.set_settings(mrf_director_approval=0, mrf_hr_department=self.other_dept)
		name = self.raise_mrf(self.hr_manager, department=self.other_dept)
		self.assertEqual(self._doc(name).custom_stage, VERIFICATION)
		for fn in (flow.verify, flow.approve):
			with self.assertRaises(frappe.PermissionError, msg=fn.__name__):
				self.as_user(self.hr_manager, fn, name)
		self.assertEqual(self._doc(name).status, "Pending")

	# final review fixes

	def test_legacy_pending_without_reason_moves_on(self):
		"""A Pending requisition from before the reason was required is verified and approved: the reason
		is checked when one is raised or saved by a user, not on the flow's saves."""
		name = self.raise_mrf()
		frappe.db.set_value(DOCTYPE, name, "reason_for_requesting", None)
		self.as_user(self.hr_manager, flow.verify, name)
		self.assertEqual(self._doc(name).custom_stage, DIRECTOR)
		self.as_user(self.director, flow.approve, name)
		self.assertEqual(self._doc(name).status, "Open & Approved")
		# a user's own save still needs it
		other = self.raise_mrf()
		frappe.db.set_value(DOCTYPE, other, "reason_for_requesting", None)
		doc = self._doc(other)
		doc.custom_remarks = "edited"
		with self.assertRaisesRegex(frappe.ValidationError, "Reason for Recruitment is required."):
			doc.save(ignore_permissions=True)

	def test_verifier_never_approves_without_director(self):
		"""With no director stored, whoever verified does not approve too; another management holder does."""
		frappe.db.set_value("Department", self.parent_dept, "custom_director", None)
		both = self._user("Both", ("HR Manager", "Management"))
		name = self.raise_mrf()
		self.as_user(both, flow.verify, name)
		doc = self._doc(name)
		self.assertEqual(
			(doc.custom_stage, doc.custom_director, doc.custom_verified_by), (DIRECTOR, None, both)
		)
		self.assertFalse(permissions.is_stage_actor(doc, both))
		self.assertFalse(permissions.can_approve(doc, both))
		self.assertNotIn(both, permissions.director_users(doc))
		self.assertIn(self.mgmt_user, permissions.director_users(doc))
		with mock.patch("future.mobile.kinds.mrf.client_app", return_value="ess"):
			self.assertNotIn(name, [r.name for r in MrfKind().queue(both)])
			self.assertIn(name, [r.name for r in MrfKind().queue(self.mgmt_user)])
		for fn, args in ((flow.approve, ()), (flow.reject, ("No",)), (flow.ask_clarification, ("Q?",))):
			with self.assertRaises(frappe.PermissionError, msg=fn.__name__):
				self.as_user(both, fn, name, *args)
		self.assertTrue(permissions.can_approve(doc, self.mgmt_user))
		self.as_user(self.mgmt_user, flow.approve, name)
		self.assertEqual(self._doc(name).status, "Open & Approved")

	def test_detail_says_approve_when_director_off(self):
		self.set_settings(mrf_director_approval=0)
		name = self.raise_mrf()
		out = self.as_user(self.hr_manager, api.get, name)
		self.assertEqual((out["can_verify"], out["can_approve"]), (False, True))
		frappe.set_user(self.hr_manager)
		try:
			detail = MrfKind().detail(self._doc(name), is_own=False)
		finally:
			frappe.set_user("Administrator")
		self.assertEqual((detail["can_verify"], detail["can_approve"]), (False, True))
		# with the Director step on, the verifier verifies
		self.set_settings(mrf_director_approval=1)
		out = self.as_user(self.hr_manager, api.get, name)
		self.assertEqual((out["can_verify"], out["can_approve"]), (True, False))
		# the requester gets neither
		out = self.as_user(self.hod_user, api.get, name)
		self.assertEqual((out["can_verify"], out["can_approve"]), (False, False))

	def test_queue_row_has_stage(self):
		at_verification = self.raise_mrf()
		at_director = self._verified()
		kind = MrfKind()
		rows = {
			r.name: kind.queue_row(r)
			for r in frappe.get_all(DOCTYPE, {"name": ("in", [at_verification, at_director])}, ["*"])
		}
		self.assertEqual(rows[at_verification]["stage"], VERIFICATION)
		self.assertEqual(rows[at_director]["stage"], DIRECTOR)

	def test_insert_keeps_marks_while_mrf_off(self):
		"""Switched off, Job Requisition is HRMS's: an insert's decision fields are left as given."""
		self.set_settings(mrf_enabled=0)
		doc = frappe.get_doc(
			{
				"doctype": DOCTYPE,
				"designation": MANAGER,
				"department": self.child_dept,
				"no_of_positions": 1,
				"expected_compensation": 0,
				"company": frappe.db.get_value("Employee", self.hod_emp, "company"),
				"requested_by": self.hod_emp,
				"description": "Import",
				"status": "Open & Approved",
				"custom_decided_by": self.hr_manager,
			}
		).insert(ignore_permissions=True)
		self.assertEqual(self._doc(doc.name).custom_decided_by, self.hr_manager)
