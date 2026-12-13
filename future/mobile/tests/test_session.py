import json
from unittest.mock import patch

import frappe
import pymysql
from frappe.tests import IntegrationTestCase
from pymysql.constants import ER

from future.mobile.tests import seed
from future.mobile.utils import session
from future.mobile.utils.session import get_session_employee


class TestSessionEmployee(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = seed.run()

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_returns_fatmas_employee(self):
		frappe.set_user("fatma@alnoor.test")
		self.assertEqual(get_session_employee(), self.seed["employee"])

	def test_administrator_not_required_returns_none(self):
		frappe.set_user("Administrator")
		self.assertIsNone(get_session_employee(required=False))

	def test_administrator_required_raises_permission_error(self):
		frappe.set_user("Administrator")
		with self.assertRaises(frappe.PermissionError):
			get_session_employee()

	def test_left_employee_raises(self):
		emp = self.seed["employee"]
		old = frappe.db.get_value("Employee", emp, "status")
		frappe.db.set_value("Employee", emp, "status", "Left")
		try:
			frappe.set_user("fatma@alnoor.test")
			with self.assertRaises(frappe.PermissionError):
				get_session_employee()
		finally:
			frappe.set_user("Administrator")
			frappe.db.set_value("Employee", emp, "status", old)


class TestRunLocked(IntegrationTestCase):
	def setUp(self):
		self.employee = frappe.db.get_value("Employee", {"user_id": "fatma@alnoor.test"})
		self.calls = 0

	def _deadlock_once(self, track=None):
		self.calls += 1
		if self.calls == 1:
			raise frappe.QueryDeadlockError("deadlock")
		return "done"

	def test_retries_once_after_a_deadlock_in_a_fresh_transaction(self):
		with patch("future.mobile.utils.session.lock_employee", return_value=True) as lock:
			self.assertEqual(session.run_locked(self.employee, self._deadlock_once), "done")
		self.assertEqual(self.calls, 2)
		self.assertEqual(lock.call_count, 2)

	def test_no_retry_when_the_transaction_had_written(self):
		"""The deadlock rolled back those earlier writes too: running again would act on a state
		the caller never saw."""
		frappe.db.set_value("Employee", self.employee, "cell_number", "+968 9000 0003")  # a write
		self.assertFalse(session.lock_employee(self.employee))  # keeps the transaction
		with self.assertRaises(frappe.QueryDeadlockError):
			session.run_locked(self.employee, self._deadlock_once)
		self.assertEqual(self.calls, 1)

	def test_gives_up_after_the_second_deadlock(self):
		def always(track):
			self.calls += 1
			raise frappe.QueryDeadlockError("deadlock")

		with patch("future.mobile.utils.session.lock_employee", return_value=True):
			with self.assertRaises(frappe.QueryDeadlockError):
				session.run_locked(self.employee, always)
		self.assertEqual(self.calls, 2)

	def test_third_attempt_only_after_a_snapshot_conflict(self):
		"""MariaDB 11.6.2+ snapshot isolation: the retry itself may be refused with ER_CHECKREAD
		once the deadlock's winner has committed; one more attempt then goes through. Never a
		fourth."""
		checkread = pymysql.err.OperationalError(ER.CHECKREAD, "Record has changed since last read")

		def conflict_twice(track):
			self.calls += 1
			if self.calls == 1:
				raise frappe.QueryDeadlockError("deadlock")
			if self.calls == 2:
				raise frappe.QueryDeadlockError(checkread) from checkread
			return "done"

		with patch("future.mobile.utils.session.lock_employee", return_value=True):
			self.assertEqual(session.run_locked(self.employee, conflict_twice), "done")
		self.assertEqual(self.calls, 3)

		self.calls = 0

		def always_conflict(track):
			self.calls += 1
			raise frappe.QueryDeadlockError(checkread) from checkread

		with patch("future.mobile.utils.session.lock_employee", return_value=True):
			with self.assertRaises(frappe.QueryDeadlockError):
				session.run_locked(self.employee, always_conflict)
		self.assertEqual(self.calls, 3)

	def test_retry_drops_the_first_attempts_messages(self):
		frappe.clear_messages()

		def write(track):
			self.calls += 1
			frappe.msgprint(f"attempt {self.calls}")
			if self.calls == 1:
				raise frappe.QueryDeadlockError("deadlock")
			return "done"

		with patch("future.mobile.utils.session.lock_employee", return_value=True):
			self.assertEqual(session.run_locked(self.employee, write), "done")
		messages = [(json.loads(m) if isinstance(m, str) else m)["message"] for m in frappe.local.message_log]
		self.assertEqual(messages, ["attempt 2"])

	def test_no_retry_once_the_row_is_written(self):
		"""After db_insert, after_insert/on_update hooks may already have acted outside the database
		(HRMS's synchronous PWA push): a deadlock from then on is not retried."""
		written = []

		class Doc:
			def db_insert(self):
				written.append(1)

		def write(track):
			self.calls += 1
			doc = track(Doc())
			doc.db_insert()
			raise frappe.QueryDeadlockError("deadlock in after_insert")

		with patch("future.mobile.utils.session.lock_employee", return_value=True):
			with self.assertRaises(frappe.QueryDeadlockError):
				session.run_locked(self.employee, write)
		self.assertEqual((self.calls, written), (1, [1]))

	def test_retry_before_the_row_is_written(self):
		class Doc:
			def db_insert(self):
				raise frappe.QueryDeadlockError("deadlock in the INSERT")

		def write(track):
			self.calls += 1
			doc = track(Doc())
			if self.calls == 1:
				doc.db_insert()
			return "done"

		with patch("future.mobile.utils.session.lock_employee", return_value=True):
			self.assertEqual(session.run_locked(self.employee, write), "done")
		self.assertEqual(self.calls, 2)
