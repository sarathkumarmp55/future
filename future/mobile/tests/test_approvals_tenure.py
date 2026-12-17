"""The `tenure` approvals kind: the RM's and HOD's recommendation queue in the app. Every user, employee
and review is the test's own."""

import frappe
from frappe.utils import add_days, add_months, today

from future.hr.tenure import flow
from future.hr.tenure.tests.utils import TenureTestCase
from future.mobile.api.v1 import approvals
from future.mobile.kinds import KINDS, kind_for_doctype

BUTTONS = {
	"Probation": ("Recommend confirmation", "Recommend extension"),
	"Trainee": ("Recommend completion", "Recommend extension"),
	"Contract": ("Recommend renewal", "Do not renew"),
}
SHOWN = {
	"Probation": ("Recommended confirmation", "Recommended extension"),
	"Trainee": ("Recommended completion", "Recommended extension"),
	"Contract": ("Recommended renewal", "Recommended not to renew"),
}


class TestApprovalsTenure(TenureTestCase):
	def setUp(self):
		super().setUp()
		self.set_types(["Employee", "Faculty"], ["Trainee"], tenure_enabled=1)
		self._org()
		self.dept = frappe.db.get_value("Employee", self.emp, "department")

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.delete("PWA Notification", {"to_user": ("in", self.users)})
		frappe.db.set_value("Employee", {"name": ("in", self.employees)}, "reports_to", None)
		super().tearDown()
		frappe.db.commit()  # approvals.act commits: the clean-up must too, or the settings stay changed

	def _staff(self, first="Prob", **fields):
		fields.setdefault("date_of_joining", add_months(today(), -6))
		return self._emp(first, reports_to=self.rm_emp, department=self.dept, **fields)

	def _open(self, review_type="Probation", first="Prob"):
		"""An Open review that waits for the RM, then the HOD."""
		emp = self._staff(first)
		return self._review(
			emp,
			review_type,
			rm_user=self.rm_user,
			hod_user=self.hod_user,
			rm_recommendation="Pending",
			hod_recommendation="Pending",
			status="Open",
			milestone_date=add_days(today(), 5),
		)

	def _status(self, name):
		return frappe.db.get_value("Tenure Review", name, "status")

	def test_registered_and_routed_by_doctype(self):
		self.assertEqual(kind_for_doctype("Tenure Review"), KINDS["tenure"])

	def test_tab_hidden_when_disabled(self):
		self._open()
		frappe.set_user(self.rm_user)
		self.assertIn("tenure", approvals.counts())
		frappe.set_user("Administrator")
		self.set_types(["Employee", "Faculty"], ["Trainee"], tenure_enabled=0)
		frappe.set_user(self.rm_user)
		self.assertNotIn("tenure", approvals.counts())
		frappe.set_user(self.emp_user)
		self.assertNotIn("tenure", approvals.counts())

	def test_rm_queue_and_count(self):
		doc = self._open()
		frappe.set_user(self.rm_user)
		rows = approvals.list("tenure")
		self.assertEqual(len(rows), 1)
		row = rows[0]
		self.assertEqual(row["name"], doc.name)
		self.assertEqual(row["kind"], "tenure")
		self.assertEqual(row["employee"], doc.employee)
		self.assertEqual(row["title"], "Probation review")
		self.assertEqual(
			row["from_date"], str(frappe.db.get_value("Employee", doc.employee, "date_of_joining"))
		)
		self.assertEqual(row["to_date"], str(doc.milestone_date))
		self.assertEqual(row["status"], "Open")
		self.assertEqual(approvals.counts()["tenure"], 1)
		frappe.set_user(self.hod_user)  # the RM goes first
		self.assertEqual(approvals.list("tenure"), [])
		self.assertEqual(approvals.counts()["tenure"], 0)

	def test_hod_sees_after_rm_with_label(self):
		doc = self._open("Contract")
		frappe.set_user(self.rm_user)
		detail = approvals.get("tenure", doc.name)
		self.assertIsNone(detail["rm_recommendation_label"])
		self.assertIsNone(detail["rm_remark"])
		approvals.act("tenure", doc.name, "reject", reason="Project ends")
		self.assertEqual(approvals.list("tenure"), [])
		frappe.set_user(self.hod_user)
		self.assertEqual([r["name"] for r in approvals.list("tenure")], [doc.name])
		detail = approvals.get("tenure", doc.name)
		self.assertEqual(detail["rm_recommendation_label"], "Recommended not to renew")
		self.assertEqual(detail["rm_remark"], "Project ends")
		self.assertEqual(detail["review_type"], "Contract")
		self.assertEqual(detail["milestone_date"], str(doc.milestone_date))
		self.assertEqual(detail["designation"], frappe.db.get_value("Employee", doc.employee, "designation"))
		self.assertEqual(detail["department"], self.dept)
		self.assertEqual(detail["employment_type"], "Employee")
		self.assertEqual(detail["timeline"], [])
		self.assertEqual(detail["kind"], "tenure")
		self.assertFalse(detail["can_withdraw"])

	def test_labels_per_type(self):
		for review_type, (approve, reject) in BUTTONS.items():
			doc = self._open(review_type, first=f"Lbl{review_type}")
			frappe.set_user(self.rm_user)
			self.assertEqual(
				approvals.get("tenure", doc.name)["action_details"],
				[
					{"action": "approve", "label": approve, "is_rejection": False},
					{"action": "reject", "label": reject, "is_rejection": True},
				],
				review_type,
			)
			approvals.act("tenure", doc.name, "approve")
			frappe.set_user(self.hod_user)
			self.assertEqual(
				approvals.get("tenure", doc.name)["rm_recommendation_label"], SHOWN[review_type][0]
			)
			frappe.set_user("Administrator")

	def test_act_recommend_and_reject_needs_reason(self):
		doc = self._open()
		frappe.set_user(self.rm_user)
		with self.assertRaises(frappe.ValidationError):
			approvals.act("tenure", doc.name, "reject")
		self.assertEqual(frappe.db.get_value("Tenure Review", doc.name, "rm_recommendation"), "Pending")
		out = approvals.act("tenure", doc.name, "reject", reason="Needs more time")
		self.assertEqual(out["name"], doc.name)
		self.assertEqual(
			frappe.db.get_value("Tenure Review", doc.name, "rm_recommendation"), "Not Recommended"
		)
		frappe.set_user(self.hod_user)
		approvals.act("tenure", doc.name, "approve")  # a remark is optional on approve
		self.assertEqual(
			frappe.db.get_value("Tenure Review", doc.name, ["status", "hod_recommendation"], as_dict=True),
			{"status": "Pending HR Decision", "hod_recommendation": "Recommended"},
		)
		self.assertEqual(approvals.counts()["tenure"], 0)

	def test_employee_refused_get(self):
		doc = self._open()
		frappe.set_user(self.emp_user)
		self.assertEqual(approvals.list("tenure"), [])
		with self.assertRaises(frappe.PermissionError):
			approvals.get("tenure", doc.name)
		with self.assertRaises(frappe.PermissionError):
			approvals.act("tenure", doc.name, "approve")
		frappe.set_user(self.hr_manager)  # HR works in Desk, not in the queue
		with self.assertRaises(frappe.PermissionError):
			approvals.get("tenure", doc.name)

	def test_queue_excludes_cancelled(self):
		doc = self._open()
		frappe.set_user(self.hr_manager)
		flow.cancel(doc.name, "Left the company")
		frappe.set_user(self.rm_user)
		self.assertEqual(approvals.list("tenure"), [])
		self.assertEqual(approvals.counts()["tenure"], 0)  # the tab stays: they have been the RM
		with self.assertRaises(frappe.ValidationError) as ctx:
			approvals.act("tenure", doc.name, "approve")
		self.assertIn("no longer open", str(ctx.exception))

	def test_act_after_hr_decided_refused(self):
		doc = self._open()
		frappe.set_user(self.hr_manager)
		flow.hr_decide(doc.name, "Confirm")
		self.assertEqual(self._status(doc.name), "Closed")
		for user in (self.rm_user, self.hod_user):
			frappe.set_user(user)
			self.assertEqual(approvals.list("tenure"), [])
			with self.assertRaises(frappe.PermissionError):
				approvals.act("tenure", doc.name, "approve")
			with self.assertRaises(frappe.PermissionError):  # nobody's turn: the review is not theirs to open
				approvals.get("tenure", doc.name)

	def test_status_mapping(self):
		kind = KINDS["tenure"]
		for stored, shown in (
			("Open", "Open"),
			("Pending HR Decision", "Approved"),
			("Closed", "Approved"),
			("Cancelled", "Rejected"),
		):
			self.assertEqual(kind.status(frappe._dict(status=stored)), shown, stored)

	def test_other_kinds_unchanged(self):
		self.assertEqual(KINDS["leave"].decision_labels, {"approve": "Approve", "reject": "Reject"})
		for key, kind in KINDS.items():
			if key not in ("resignation", "tenure", "mrf"):
				self.assertEqual(kind.decide_ptype, "submit", key)
				self.assertEqual(kind.decision_labels, {"approve": "Approve", "reject": "Reject"}, key)
