import frappe
from frappe import _
from pymysql.constants import ER


def get_session_employee(required: bool = True) -> str | None:
	"""Return the Active Employee linked to the current session user.

	Single source of truth for "who is the caller"; never accept an employee
	identifier from the client.
	"""
	employee = frappe.db.get_value(
		"Employee",
		{"user_id": frappe.session.user, "status": "Active"},
		"name",
	)
	if not employee and required:
		frappe.throw(_("No active employee is linked to your user."), frappe.PermissionError)
	return employee


def run_locked(employee: str, write):
	"""lock_employee(employee), then `write(track)` (the endpoint's checks and insert); returns
	its result.

	If MariaDB picks this request as a deadlock victim, it has rolled the whole transaction back;
	when that transaction had only read before the lock, `write` simply runs once more, in a new
	transaction, so the app sees a normal answer instead of a 500. The one deadlock left with
	per-employee locks is in frappe's naming: the first insert of a name series (e.g. the first
	check-in of a month, EMP-CKIN-.MM.-.YYYY.-) locks the missing counter row with a gap lock in
	every concurrent request, and their INSERTs of that row deadlock. On the retry the row exists.

	The retry must not repeat anything the first attempt did outside the database:
	- `write` passes each document it inserts through `track(doc)`. Once a tracked document's row
	  is written (db_insert returned), after_insert and on_update hooks run, and some act at once
	  (HRMS pushes a PWA notification synchronously), so a deadlock from then on is not retried.
	- Messages the first attempt queued for the response (msgprint) are dropped before the retry.
	`write` must build its documents afresh (a failed insert has already named its document).

	MariaDB 11.6.2+ (innodb_snapshot_isolation on by default) refuses a locking read of a row
	another transaction committed after this one's snapshot (ER_CHECKREAD, "Record has changed
	since last read"; frappe raises it as QueryDeadlockError too). The retry above can meet that:
	its snapshot is taken while the deadlock's winner still holds the new series row, and its read
	of that row waits for the winner's commit. By then the winner has committed, so a third
	attempt, for that refusal only, starts after it and goes through."""
	for attempt in (1, 2, 3):
		fresh = lock_employee(employee)
		messages = len(frappe.local.message_log)
		progress = _InsertProgress()
		try:
			return write(progress.track)
		except frappe.QueryDeadlockError as e:
			last = attempt == 3 or (attempt == 2 and not _is_snapshot_conflict(e))
			if last or not fresh or progress.inserted:
				raise
			frappe.db.rollback()
			del frappe.local.message_log[messages:]


def _is_snapshot_conflict(e: Exception) -> bool:
	"""Whether MariaDB refused a read under snapshot isolation (ER_CHECKREAD), not a deadlock."""
	cause = e.__cause__ or e
	args = getattr(cause, "args", ())
	return bool(args) and args[0] == ER.CHECKREAD


class _InsertProgress:
	"""Notes when a tracked document's row has been written (see run_locked)."""

	def __init__(self):
		self.inserted = False

	def track(self, doc):
		db_insert = doc.db_insert

		def tracked_db_insert(*args, **kwargs):
			result = db_insert(*args, **kwargs)
			self.inserted = True
			return result

		doc.db_insert = tracked_db_insert
		return doc


def lock_employee(employee: str) -> bool:
	"""Serialise one employee's writes (check-in, leave apply) and make the reads that follow see
	everything an earlier lock holder committed, without gap locks.

	MariaDB runs REPEATABLE READ: a transaction reads from the snapshot its first plain read
	created, and in a request that is long before the endpoint's own checks. A locking range
	read (SELECT ... FOR UPDATE over employee's rows) would see newer rows, but it also takes
	gap locks, and two *different* employees with no rows take the same gap: each insert then
	waits on the other's gap lock and MariaDB kills one request with a deadlock. So instead:

	1. End the current transaction, which has only read. An hr_api request writes nothing before
	   this point (authentication and the endpoint's checks only read), so ROLLBACK discards
	   nothing; it only drops the old snapshot. That is checked, not assumed: if anything was
	   written or queued for commit (server code calling the endpoint inside a larger
	   transaction, e.g. tests), nothing is rolled back, the lock below still serialises, and
	   reads keep the existing snapshot.
	2. Lock the Employee row by primary key: a record lock, no gap. Requests for the same
	   employee queue here; different employees never touch each other's lock.
	3. The next plain read creates a fresh snapshot, after the lock was granted, so the
	   endpoint's own checks (and HRMS's validation) see the row an earlier holder committed.
	The lock is a raw query so that nothing (no metadata lookup) reads before it.
	Returns whether it started a fresh transaction (step 1 ran)."""
	db = frappe.db
	pending = any(getattr(cb, "_functions", None) for cb in (db.before_commit, db.after_commit))
	fresh = not db.transaction_writes and not pending
	if fresh:
		db.rollback()
	db.sql("select name from `tabEmployee` where name = %s for update", employee)
	return fresh
