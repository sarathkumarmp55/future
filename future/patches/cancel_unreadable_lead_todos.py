"""Cancel open Lead ToDos whose person can no longer open the lead.

Leads re-assigned before the fix kept the previous salesperson's task open; clicking it showed
"Not permitted". Only ToDos of someone other than the lead's current Lead User are checked, and only of plain
salespeople: Team Leads / Lead Managers (Team Heirarchy heads) keep their tasks."""

import frappe

from future.lead_management import cancel_unreadable_todos


def execute():
	leads = frappe.db.sql_list(
		"""select distinct t.reference_name from `tabToDo` t
		inner join `tabLead` l on l.name = t.reference_name
		where t.reference_type = 'Lead' and t.status = 'Open'
		and ifnull(t.allocated_to, '') != '' and t.allocated_to != ifnull(l.custom_lead_user, '')"""
	)
	heads = set(frappe.get_all("Team Heirarchy", pluck="user"))
	for lead in leads:
		cancel_unreadable_todos(lead, skip=heads)
