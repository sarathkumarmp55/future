from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days

from future.mobile.api.v1 import approvals, bootstrap, leave, requests
from future.mobile.kinds import KINDS, get_kind
from future.mobile.tests.seed import run
from future.mobile.tests.test_leave import _free_week

EMPLOYEE_USER = "fatma@alnoor.test"
MANAGER_USER = "salim@alnoor.test"
WITHDRAWN = "Withdrawn by employee"
# bootstrap.get's queries for a plain employee once caches are warm (user, HR settings, employee x2,
# the manager, approver checks x4, unread notifications); a new per-user query must be a deliberate change here.
# Task 6: +1, whether the user holds a level of some employee's approval chain (connect.chain).
# Resignation: +1, whether the user is the reporting manager or HOD on any resignation (has_queue).
BOOTSTRAP_MAX_QUERIES = 12
SUMMARY_KEYS = {
	"name",
	"kind",
	"title",
	"from_date",
	"to_date",
	"days",
	"status",
	"posting_date",
	"pending_with",
}


class TestKinds(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = run()
		cls.monday = _free_week(cls.seed)

	def setUp(self):
		frappe.set_user("Administrator")
		self._clean()
		frappe.set_user(EMPLOYEE_USER)

	def tearDown(self):
		frappe.set_user("Administrator")
		self._clean()

	def _clean(self):
		for name in frappe.get_all("Leave Application", {"employee": self.seed["employee"]}, pluck="name"):
			frappe.db.delete("Comment", {"reference_doctype": "Leave Application", "reference_name": name})
			frappe.db.delete("Version", {"ref_doctype": "Leave Application", "docname": name})
			frappe.db.delete("Leave Application", name)

	def _apply(self):
		frappe.set_user(EMPLOYEE_USER)
		return leave.apply("Annual Leave", str(self.monday), str(add_days(self.monday, 1)))["name"]

	def test_registry(self):
		# the one place the whole registry (and its order) is asserted
		self.assertEqual(
			list(KINDS),
			[
				"leave",
				"attendance",
				"compoff",
				"shift",
				"expense",
				"advance",
				"resignation",
				"tenure",
				"mrf",
				"travel",
			],
		)
		kind = get_kind("leave")
		self.assertEqual((kind.key, kind.doctype), ("leave", "Leave Application"))
		self.assertFalse(hasattr(kind, "approver_field"))  # re-routing reads Routing.approver_field
		self.assertIn(WITHDRAWN, kind.system_comments)

	def test_get_kind_unknown(self):
		with self.assertRaises(frappe.ValidationError) as ctx:
			get_kind("overtime")
		self.assertIn("Unsupported request type.", str(ctx.exception))

	def test_http_methods(self):
		allowed = frappe.allowed_http_methods_for_whitelisted_func
		self.assertEqual(allowed[requests.withdraw], ["POST"])
		self.assertEqual(allowed[approvals.counts], ["GET"])

	def test_mine_rows_common_keys(self):
		name = self._apply()
		rows = requests.mine(kind="leave")
		self.assertEqual([r["name"] for r in rows], [name])
		self.assertEqual(set(rows[0]), SUMMARY_KEYS)
		self.assertEqual(rows[0]["kind"], "leave")

	def test_get_has_withdraw_removes_false_for_leave(self):
		name = self._apply()
		self.assertIs(requests.get("leave", name)["withdraw_removes"], False)

	def test_requests_withdraw_leave(self):
		name = self._apply()
		self.assertEqual(
			requests.withdraw("leave", name), {"name": name, "status": "Cancelled", "removed": False}
		)
		frappe.set_user("Administrator")
		row = frappe.db.get_value("Leave Application", name, ["status", "docstatus"], as_dict=True)
		self.assertEqual((row.status, row.docstatus), ("Cancelled", 0))
		comments = frappe.get_all(
			"Comment",
			{"reference_doctype": "Leave Application", "reference_name": name, "comment_type": "Info"},
			pluck="content",
		)
		self.assertEqual(comments, [WITHDRAWN])
		frappe.set_user(EMPLOYEE_USER)
		with self.assertRaises(frappe.ValidationError) as ctx:
			requests.withdraw("leave", name)
		self.assertIn("Only open requests can be withdrawn.", str(ctx.exception))

	def test_requests_withdraw_others_rejected(self):
		name = self._apply()
		frappe.set_user(MANAGER_USER)
		with self.assertRaises(frappe.PermissionError):
			requests.withdraw("leave", name)

	def test_queue_rows_carry_kind_and_title(self):
		name = self._apply()
		frappe.set_user(MANAGER_USER)
		row = approvals.list("leave")[0]
		self.assertEqual(row["name"], name)
		self.assertEqual(
			(row["kind"], row["title"], row["leave_type"]), ("leave", "Annual Leave", "Annual Leave")
		)

	def test_act_refuses_a_self_decision_with_the_kinds_message(self):
		"""approvals.act throws whatever message the kind carries, as a PermissionError."""
		name = self._apply()
		kind = get_kind("leave")
		frappe.set_user(MANAGER_USER)
		with (
			patch.object(kind, "self_decision_blocked", return_value=True),
			patch.object(kind, "self_decision_message", "This kind's own refusal."),
		):
			with self.assertRaisesRegex(frappe.PermissionError, "^This kind's own refusal.$"):
				approvals.act("leave", name, "approve")
		self.assertEqual(frappe.db.get_value("Leave Application", name, "docstatus"), 0)

	def test_bootstrap_stays_cheap_for_a_plain_employee(self):
		"""bootstrap runs on every app start: for a user with no approvals segment it reads no
		request table and makes a bounded number of queries."""
		frappe.set_user(EMPLOYEE_USER)
		bootstrap.get()  # warm the per-site caches (settings, roles, meta) as a running site has them
		queries = []
		real_sql = frappe.db.sql

		def spy(query, *args, **kwargs):
			queries.append(str(query))
			return real_sql(query, *args, **kwargs)

		with patch.object(frappe.db, "sql", spy):
			data = bootstrap.get()
		self.assertEqual(data["approvals_counts"], {})
		for table in ("tabLeave Application", "tabAttendance Request", "tabShift Request"):
			self.assertFalse([q for q in queries if table in q], table)
		self.assertLessEqual(len(queries), BOOTSTRAP_MAX_QUERIES)

	def test_counts(self):
		self._apply()
		frappe.set_user(MANAGER_USER)
		self.assertEqual(approvals.counts()["leave"], 1)
		frappe.set_user(EMPLOYEE_USER)
		self.assertNotIn("leave", approvals.counts())

	def test_counts_none_for_administrator(self):
		"""Administrator holds every role implicitly; that is not having a queue."""
		frappe.set_user("Administrator")
		self.assertEqual(approvals.counts(), {})

	def test_bootstrap_counts_total(self):
		self._apply()
		frappe.set_user(MANAGER_USER)
		data = bootstrap.get()
		self.assertEqual(data["approvals_counts"]["leave"], 1)
		# approvals_count keeps Plan 2's meaning (the leave queue) for released app builds;
		# approvals_total is every segment's count.
		self.assertEqual(data["approvals_count"], data["approvals_counts"]["leave"])
		self.assertEqual(data["approvals_total"], sum(data["approvals_counts"].values()))
		self.assertIs(data["is_approver"], True)
		frappe.set_user(EMPLOYEE_USER)
		data = bootstrap.get()
		self.assertNotIn("leave", data["approvals_counts"])
		self.assertEqual(data["approvals_count"], 0)
		self.assertEqual(data["approvals_total"], sum(data["approvals_counts"].values()))
