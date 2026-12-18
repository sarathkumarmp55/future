"""Custom Fields of the travel policy (future.hr.travel); site data, created on after_install /
after_migrate (hooks._MOBILE_SETUP). All optional: with the policy off they change nothing."""

from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

from future.hr.travel.policy import CLAIM_TYPES

TRAVEL_FIELDS = {
	"Expense Claim Type": [
		{
			"fieldname": "custom_travel_item",
			"label": "Travel Item",
			"fieldtype": "Select",
			"options": "\n" + "\n".join(CLAIM_TYPES),
			"insert_after": "description",
			"description": "Lines of this type follow the travel policy (Future HR Settings > Travel & "
			"Reimbursement) while it is on. Blank = not a travel expense.",
		},
	],
	"Department": [
		{
			"fieldname": "custom_director",
			"label": "Director (Management)",
			"fieldtype": "Link",
			"options": "User",
			"insert_after": "custom_hod",
			"description": "Approves the Management level of travel claims and requests of this department.",
		},
	],
	"Employee": [
		{
			"fieldname": "custom_regular_traveller",
			"label": "Regular Traveller",
			"fieldtype": "Check",
			"insert_after": "grade",
			"description": "Travel is part of the job: inland trips need no Travel Request.",
		},
		{
			"fieldname": "custom_vehicle_approved",
			"label": "Personal Vehicle Approved",
			"fieldtype": "Check",
			"insert_after": "custom_regular_traveller",
			"description": "May claim own-vehicle conveyance without a Travel Request for it.",
		},
	],
}


def ensure_travel_fields():
	"""Idempotent: creates the fields, or updates them in place if they exist."""
	create_custom_fields(TRAVEL_FIELDS, update=True)
