import frappe
from frappe.utils import add_days, today

from future.mobile.utils.approvers import LEAVE_ROUTING, reroute_in_batches

# Drafts that ended longer ago than this are left alone: re-routing them would only email
# approvers about long-dead requests. audit_leave_routing still lists them for HR.
ENDED_DAYS_AGO = 30
BATCH_SIZE = 100


def execute():
	"""Open drafts already routed to someone who is no longer one of the employee's approvers (an
	approver changed before hr_api re-routed on routing changes) appear in no app queue. Move them
	to the employee's current default approver, as a routing change now does.

	- Idempotent: a second run finds nothing to move. Runs with in_patch set, a privileged context.
	- Only drafts whose to_date is at most ENDED_DAYS_AGO days in the past.
	- In batches of BATCH_SIZE, each committed (not under tests, whose data must roll back), so a
	  large site does not hold one long transaction.
	- A draft that cannot be saved is rolled back on its own, logged in the Error Log and skipped
	  (reroute_open), so it never fails the migrate.
	- Drafts whose employee has no legitimate approver left stay as they are (and are logged); HR
	  finds them, and the older drafts, with future.mobile.utils.approvers.audit_leave_routing."""
	names = frappe.get_all(
		"Leave Application",
		filters={
			"docstatus": 0,
			"status": "Open",
			"to_date": (">=", add_days(today(), -ENDED_DAYS_AGO)),
		},
		pluck="name",
		order_by="name asc",
	)
	reroute_in_batches(LEAVE_ROUTING, names, BATCH_SIZE)
