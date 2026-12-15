"""The approver's dashboard (approvals.dashboard): pending counts, this month's decisions from the
approval trail or a single approver's requests, and the average time to decide."""

import json
from datetime import date
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from future.mobile.api.v1 import approvals, leave
from future.mobile.connect import chain
from future.mobile.connect.fields import ensure_connect_fields
from future.mobile.custom_fields import ensure_property_setters
from future.mobile.tests.seed import EMPLOYEE_USER, MANAGER_USER, run
from future.mobile.tests.test_leave import _free_week

OTHER = "dash.other@alnoor.test"
TODAY = date(2026, 6, 20)


def _entry(user, decision, at, level=1):
	return {"level": level, "user": user, "decision": decision, "at": at}


class TestApprovalsDashboard(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = run()
		ensure_connect_fields()
		ensure_property_setters()
		cls.monday = _free_week(cls.seed)

	def setUp(self):
		frappe.set_user("Administrator")
		self.names = []

	def tearDown(self):
		frappe.set_user("Administrator")
		for name in self.names:
			for doctype, field in (
				("Comment", "reference_name"),
				("Version", "docname"),
				("PWA Notification", "reference_document_name"),
				("DocShare", "share_name"),
			):
				frappe.db.delete(doctype, {field: name})
			frappe.db.delete("Leave Application", name)

	def _leave(self, offset, trail=None, **values):
		frappe.set_user(EMPLOYEE_USER)
		day = str(frappe.utils.add_days(self.monday, offset))
		name = leave.apply("Annual Leave", day, day, reason="Dashboard")["name"]
		frappe.set_user("Administrator")
		self.names.append(name)
		values.setdefault(chain.TRAIL_FIELD, json.dumps(trail or []))
		frappe.db.set_value("Leave Application", name, values, update_modified=False)
		return name

	def _dash(self, user=MANAGER_USER):
		frappe.set_user(user)
		try:
			with patch.object(approvals, "_today", return_value=TODAY):
				return approvals.dashboard()
		finally:
			frappe.set_user("Administrator")

	def test_pending_equals_counts(self):
		self._leave(0, leave_approver=MANAGER_USER)
		frappe.set_user(MANAGER_USER)
		expected = approvals.counts()
		frappe.set_user("Administrator")
		self.assertEqual(self._dash()["pending"], expected)

	def test_chain_decisions_this_month_from_trail(self):
		me = MANAGER_USER
		self._leave(
			0,
			trail=[
				_entry(me, "Approve", "2026-06-05 10:00:00"),
				_entry(OTHER, "Approve", "2026-06-06 10:00:00", 2),
			],
		)
		self._leave(1, trail=[_entry(me, "Approve", "2026-06-07 10:00:00")])
		self._leave(2, trail=[_entry(me, "Reject", "2026-06-08 10:00:00")])
		self._leave(3, trail=[_entry(me, "Approve", "2026-05-30 10:00:00")])
		result = self._dash()
		self.assertEqual((result["approved"], result["rejected"]), (2, 1))

	def test_single_approver_decisions(self):
		mine = self._leave(0, leave_approver=MANAGER_USER, status="Approved", modified="2026-06-10 12:00:00")
		self._leave(1, leave_approver=OTHER, status="Approved", modified="2026-06-10 12:00:00")
		self._leave(2, leave_approver=MANAGER_USER, status="Approved", modified="2026-05-10 12:00:00")
		self.assertTrue(mine)
		result = self._dash()
		self.assertEqual((result["approved"], result["rejected"]), (1, 0))

	def test_trail_doc_not_counted_twice(self):
		self._leave(
			0,
			trail=[_entry(MANAGER_USER, "Approve", "2026-06-10 10:00:00")],
			leave_approver=MANAGER_USER,
			status="Approved",
			modified="2026-06-10 12:00:00",
		)
		self.assertEqual(self._dash()["approved"], 1)

	def test_avg_days_per_level(self):
		self._leave(
			0,
			trail=[
				_entry(OTHER, "Approve", "2026-06-11 00:00:00"),
				_entry(MANAGER_USER, "Approve", "2026-06-13 00:00:00", 2),
			],
			creation="2026-06-10 00:00:00",
		)
		self.assertEqual(self._dash()["avg_days"], 2.0)

	def test_avg_none_without_decisions(self):
		result = self._dash()
		self.assertEqual((result["approved"], result["rejected"], result["avg_days"]), (0, 0, None))

	def test_cancelled_single_approver_doc_not_counted(self):
		self._leave(
			0,
			leave_approver=MANAGER_USER,
			status="Approved",
			modified="2026-06-10 12:00:00",
			docstatus=2,
		)
		self._leave(1, leave_approver=MANAGER_USER, status="Approved", modified="2026-06-10 12:00:00")
		self.assertEqual(self._dash()["approved"], 1)

	def test_malformed_trail_entry_is_skipped(self):
		self._leave(
			0,
			trail=[
				_entry(MANAGER_USER, "Approve", "not a date"),
				_entry(MANAGER_USER, "Approve", "2026-06-10 10:00:00", level=2),
			],
		)
		self.assertEqual(self._dash()["approved"], 1)
