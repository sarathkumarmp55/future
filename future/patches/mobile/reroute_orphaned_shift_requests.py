import frappe
from frappe.utils import add_days, today

from future.mobile.utils.approvers import SHIFT_ROUTING, reroute_in_batches

# Drafts that ended longer ago than this are left alone: nobody will decide them now.
# audit_shift_routing still lists them for HR.
ENDED_DAYS_AGO = 30
BATCH_SIZE = 100


def execute():
	"""Open draft Shift Requests already routed to someone who is no longer one of the employee's
	shift approvers (routing changed before hr_api re-routed shift requests on routing changes)
	appear in no app queue. Move them to the employee's current default shift approver, as a
	routing change now does. As reroute_orphaned_leave_applications:

	- Idempotent: a second run finds nothing to move. Runs with in_patch set, a privileged context.
	- Only drafts that are open-ended (no to_date) or whose to_date is at most ENDED_DAYS_AGO days
	  in the past.
	- In batches of BATCH_SIZE, each committed (not under tests).
	- A draft that cannot be saved is rolled back to its own savepoint, logged in the Error Log and
	  skipped (reroute_open), so it never fails the migrate.
	- Drafts whose employee has no shift approver left stay as they are (and are logged); HR finds
	  them, and the older drafts, with future.mobile.utils.approvers.audit_shift_routing."""
	names = frappe.get_all(
		"Shift Request",
		filters=dict(SHIFT_ROUTING.open_filters),
		or_filters=[
			["to_date", "is", "not set"],
			["to_date", ">=", add_days(today(), -ENDED_DAYS_AGO)],
		],
		pluck="name",
		order_by="name asc",
	)
	reroute_in_batches(SHIFT_ROUTING, names, BATCH_SIZE)
