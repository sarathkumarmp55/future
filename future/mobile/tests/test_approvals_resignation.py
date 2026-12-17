"""The `resignation` approvals kind: the RM's and HOD's recommendation queue in the app. Every user,
employee and resignation is the test's own."""

from unittest import mock

import frappe

from future.hr.resignation import flow
from future.hr.resignation.tests.utils import ResignationTestCase
from future.mobile.api.v1 import approvals, requests
from future.mobile.kinds import KINDS, get_kind

RECOMMEND = {"action": "approve", "label": "Recommend", "is_rejection": False}
NOT_RECOMMEND = {"action": "reject", "label": "Not Recommended", "is_rejection": True}


class TestApprovalsResignation(ResignationTestCase):
	def setUp(self):
		super().setUp()
		self.doc = self._chain()
		self.name = self.doc.name

	def _sent(self):
		frappe.set_user(self.hr_user)
		flow.start_review(self.name)
		flow.send_for_recommendation(self.name)

	def _row(self, key="rm_recommendation"):
		return frappe.db.get_value("Resignation", self.name, ["status", key], as_dict=True)

	def test_rm_queue_and_count(self):
		frappe.set_user(self.rm_user)
		self.assertEqual(approvals.list("resignation"), [])  # not sent yet
		self._sent()
		frappe.set_user(self.rm_user)
		rows = approvals.list("resignation")
		self.assertEqual(len(rows), 1)
		row = rows[0]
		self.assertEqual(row["name"], self.name)
		self.assertEqual(row["kind"], "resignation")
		self.assertEqual(row["employee"], self.emp)
		self.assertEqual(row["title"], "Personal reasons")
		self.assertEqual(row["from_date"], str(self.doc.resignation_date))
		self.assertEqual(row["to_date"], str(self.doc.proposed_lwd))
		self.assertEqual(row["status"], "Open")
		self.assertEqual(approvals.counts()["resignation"], 1)
		frappe.set_user(self.hod_user)  # the RM goes first
		self.assertEqual(approvals.list("resignation"), [])
		self.assertEqual(approvals.counts()["resignation"], 0)

	def test_hod_queue_after_rm(self):
		self._sent()
		frappe.set_user(self.rm_user)
		approvals.act("resignation", self.name, "approve", reason="Fine by me")
		self.assertEqual(approvals.list("resignation"), [])
		frappe.set_user(self.hod_user)
		self.assertEqual([r["name"] for r in approvals.list("resignation")], [self.name])
		detail = approvals.get("resignation", self.name)
		self.assertEqual(detail["rm_recommendation"], "Recommended")
		self.assertEqual(detail["rm_remark"], "Fine by me")
		for key, value in (
			("resignation_date", str(self.doc.resignation_date)),
			("proposed_lwd", str(self.doc.proposed_lwd)),
			("reason", "Personal reasons"),
			("letter", None),
		):
			self.assertEqual(detail[key], value)

	def test_rm_detail_has_no_recommendation_yet(self):
		self._sent()
		frappe.set_user(self.rm_user)
		detail = approvals.get("resignation", self.name)
		self.assertIsNone(detail["rm_recommendation"])
		self.assertEqual(detail["kind"], "resignation")
		self.assertTrue(detail["decidable_in_app"])

	def test_action_labels_recommend(self):
		self._sent()
		frappe.set_user(self.rm_user)
		self.assertEqual(
			approvals.get("resignation", self.name)["action_details"], [RECOMMEND, NOT_RECOMMEND]
		)

	def test_act_not_recommended_needs_reason(self):
		self._sent()
		frappe.set_user(self.rm_user)
		with self.assertRaises(frappe.ValidationError):
			approvals.act("resignation", self.name, "reject")
		self.assertEqual(self._row()["rm_recommendation"], "Pending")
		approvals.act("resignation", self.name, "reject", reason="Needed on the project")
		self.assertEqual(self._row()["rm_recommendation"], "Not Recommended")
		self.assertEqual(frappe.db.get_value("Resignation", self.name, "rm_remark"), "Needed on the project")

	def test_act_moves_to_pending_approval(self):
		self._sent()
		frappe.set_user(self.rm_user)
		approvals.act("resignation", self.name, "approve")
		frappe.set_user(self.hod_user)
		out = approvals.act("resignation", self.name, "approve", reason="OK")
		self.assertEqual(self._row()["status"], "Pending Approval")
		self.assertEqual(out["name"], self.name)
		# decided: nobody's turn any more
		for user in (self.rm_user, self.hod_user):
			frappe.set_user(user)
			with self.assertRaises(frappe.PermissionError):
				approvals.act("resignation", self.name, "approve")

	def test_not_the_current_recommender_is_refused(self):
		self._sent()
		frappe.set_user(self.hod_user)
		with self.assertRaises(frappe.PermissionError):
			approvals.act("resignation", self.name, "approve")
		frappe.set_user(self.emp_user)
		with self.assertRaises(frappe.PermissionError):
			approvals.act("resignation", self.name, "approve")
		with self.assertRaises(frappe.PermissionError):
			approvals.get("resignation", self.name)

	def test_employee_has_no_resignation_tab(self):
		self._sent()
		frappe.set_user(self.emp_user)
		self.assertNotIn("resignation", approvals.counts())
		self.assertEqual(approvals.list("resignation"), [])
		frappe.set_user(self.rm_user)
		self.assertIn("resignation", approvals.counts())
		frappe.set_user(self.hr_manager)
		self.assertNotIn("resignation", approvals.counts())

	def test_tab_stays_once_decided(self):
		self._sent()
		frappe.set_user(self.rm_user)
		approvals.act("resignation", self.name, "approve")
		self.assertEqual(approvals.counts()["resignation"], 0)

	def test_resignation_is_not_in_my_requests(self):
		frappe.set_user(self.emp_user)
		self.assertEqual(requests.mine("resignation"), [])
		self.assertEqual(requests.mine("resignation", status="Open"), [])

	def test_employee_requests_get_refused(self):
		self._sent()
		frappe.set_user(self.emp_user)
		with self.assertRaises(frappe.PermissionError) as ctx:
			requests.get("resignation", self.name)
		self.assertIn("Open your resignation from Me", str(ctx.exception))
		frappe.set_user(self.rm_user)
		self.assertEqual(requests.get("resignation", self.name)["kind"], "resignation")

	def test_queue_row_status_matches_detail(self):
		self._sent()
		frappe.set_user(self.rm_user)
		self.assertEqual(
			approvals.list("resignation")[0]["status"], approvals.get("resignation", self.name)["status"]
		)

	def test_withdraw_never_offered(self):
		kind = get_kind("resignation")
		self.assertFalse(kind.can_withdraw(frappe._dict(), True))

	def test_existing_kinds_still_need_submit_permission(self):
		"""A kind that does not set decide_ptype is decided by submitting, as before: a leave act
		without submit permission is still refused, and offered no actions."""
		for key, kind in KINDS.items():
			if key not in ("resignation", "tenure", "mrf"):
				self.assertEqual(kind.decide_ptype, "submit", key)
		leave = get_kind("leave")
		asked = []

		def allows(doctype, name, ptype):
			asked.append(ptype)
			return False

		with (
			mock.patch.object(approvals, "frappe_allows", allows),
			mock.patch.object(approvals, "_check_open"),
			self.assertRaises(frappe.PermissionError),
		):
			approvals._act_directly(leave, frappe._dict(name="X"), "approve", "")
		self.assertEqual(asked, ["submit"])
		kind = get_kind("compoff")
		with (
			mock.patch("future.mobile.kinds.base.frappe_allows", allows),
			mock.patch.object(kind, "is_open", return_value=True),
			mock.patch.object(kind, "workflow", return_value=None),
		):
			self.assertEqual(kind.action_details(frappe._dict(name="X")), [])
		self.assertEqual(asked, ["submit", "submit"])
