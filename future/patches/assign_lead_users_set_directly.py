"""Leads whose Lead User was written straight into the lead (e.g. the 30 Dec 2026 MCP import) but who
never got the assignment: give it now, the same way as a hand-over. A salesperson who has any task on
the lead (open or closed) is left alone: a closed task means they already worked it."""

import frappe
from frappe import _

from future.lead_management import _assign_if_unassigned


def execute():
	rows = frappe.db.sql(
		"""select l.name, l.custom_lead_user from `tabLead` l
		where ifnull(l.custom_lead_user, '') != ''
		and not exists (
			select 1 from `tabToDo` t
			where t.reference_type = 'Lead' and t.reference_name = l.name
			and t.allocated_to = l.custom_lead_user
		)""",
		as_dict=True,
	)
	for row in rows:
		_assign_if_unassigned(
			row.name, row.custom_lead_user, "Lead User", _("Lead User was set without an assignment")
		)
