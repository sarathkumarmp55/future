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
	"Expense Claim": [
		{
			"fieldname": "custom_applicant_users",
			"label": "Applicant Users",
			"fieldtype": "Small Text",
			"read_only": 1,
			"hidden": 1,
			"insert_after": "employee_name",
			"description": "Set by the server (one user a line): every user who has been this claim's "
			"employee's login. None of them approves its travel policy exceptions.",
		},
		{
			"fieldname": "custom_approval_levels",
			"label": "Approval Levels",
			"fieldtype": "Small Text",
			"read_only": 1,
			"hidden": 1,
			"no_copy": 1,
			"print_hide": 1,
			"insert_after": "custom_approval_trail",
			"description": "Set by the server (travel approval matrix): the claim's approvers in order, "
			"[user, level] pairs. Empty = the employee's approval chain.",
		},
	],
	"Employee Advance": [
		{
			"fieldname": "custom_travel_request",
			"label": "Travel Request",
			"fieldtype": "Link",
			"options": "Travel Request",
			"read_only": 1,
			"no_copy": 1,
			"insert_after": "purpose",
			"description": "Set by the server: the approved Travel Request this advance was created for.",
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


def _on(*items) -> str:
	"""A depends_on for travel lines of these items (any travel line when none is given)."""
	if not items:
		return "eval:doc.custom_travel_item"
	return "eval:(" + " || ".join(f"doc.custom_travel_item=='{item}'" for item in items) + ")"


def _required(*items) -> str:
	"""mandatory_depends_on (TR-7): required on the Desk form for these items, never for a line filed
	from an older app (custom_legacy_travel). frappe checks it in the form only, not on the server:
	there the engine turns a missing input into an exception, so the API never fails on it."""
	return _on(*items) + " && !doc.custom_legacy_travel"


# Expense Claim Detail: the travel line (future.hr.travel.claim). custom_travel_item is set from the
# Expense Claim Type by the server and the form only while the policy is on, so with it off no travel
# field shows and none is required.
CLAIM_LINE_FIELDS = [
	{
		"fieldname": "custom_travel_section",
		"label": "Travel",
		"fieldtype": "Section Break",
		"insert_after": "sanctioned_amount",
		"depends_on": _on(),
	},
	{
		"fieldname": "custom_travel_item",
		"label": "Travel Item",
		"fieldtype": "Data",
		"read_only": 1,
		"insert_after": "custom_travel_section",
	},
	{
		"fieldname": "custom_vehicle",
		"label": "Vehicle",
		"fieldtype": "Select",
		"options": "\nTwo-Wheeler\nFour-Wheeler",
		"insert_after": "custom_travel_item",
		"depends_on": _on("Own Vehicle"),
		"mandatory_depends_on": _required("Own Vehicle"),
	},
	{
		"fieldname": "custom_km",
		"label": "Kilometres Travelled",
		"fieldtype": "Float",
		"insert_after": "custom_vehicle",
		"depends_on": _on("Own Vehicle", "Public Transport"),
		"mandatory_depends_on": _required("Own Vehicle", "Public Transport"),
	},
	{
		"fieldname": "custom_distance_km",
		"label": "One-way Distance from Reporting Location (km)",
		"fieldtype": "Float",
		"insert_after": "custom_km",
		"depends_on": _on("Daily Allowance", "Hotel", "Fare"),
		"mandatory_depends_on": _required("Daily Allowance", "Hotel"),
		"description": "Up to the local distance in Future HR Settings is a local trip (no daily allowance "
		"or hotel); beyond it an inland trip, which needs an approved Travel Request.",
	},
	{
		"fieldname": "custom_city",
		"label": "City",
		"fieldtype": "Data",
		"insert_after": "custom_distance_km",
		"depends_on": _on("Daily Allowance", "Hotel"),
		"mandatory_depends_on": _required("Daily Allowance", "Hotel"),
	},
	{
		"fieldname": "custom_city_category",
		"label": "City Category",
		"fieldtype": "Data",
		"read_only": 1,
		"insert_after": "custom_city",
		"depends_on": _on("Daily Allowance", "Hotel"),
	},
	{
		"fieldname": "custom_travel_request",
		"label": "Travel Request",
		"fieldtype": "Link",
		"options": "Travel Request",
		"insert_after": "custom_city_category",
		"depends_on": _on(),
	},
	{
		"fieldname": "custom_travel_col_1",
		"fieldtype": "Column Break",
		"insert_after": "custom_travel_request",
	},
	{
		"fieldname": "custom_trip_start",
		"label": "Trip Start",
		"fieldtype": "Datetime",
		"insert_after": "custom_travel_col_1",
		"depends_on": _on("Own Vehicle", "Daily Allowance", "Hotel"),
		"mandatory_depends_on": _required("Daily Allowance"),
	},
	{
		"fieldname": "custom_trip_end",
		"label": "Trip End",
		"fieldtype": "Datetime",
		"insert_after": "custom_trip_start",
		"depends_on": _on("Own Vehicle", "Daily Allowance", "Hotel"),
		"mandatory_depends_on": _required("Daily Allowance"),
	},
	{
		"fieldname": "custom_meal_breakfast",
		"label": "Breakfast Provided",
		"fieldtype": "Check",
		"insert_after": "custom_trip_end",
		"depends_on": _on("Daily Allowance"),
	},
	{
		"fieldname": "custom_meal_lunch",
		"label": "Lunch Provided",
		"fieldtype": "Check",
		"insert_after": "custom_meal_breakfast",
		"depends_on": _on("Daily Allowance"),
	},
	{
		"fieldname": "custom_meal_dinner",
		"label": "Dinner Provided",
		"fieldtype": "Check",
		"insert_after": "custom_meal_lunch",
		"depends_on": _on("Daily Allowance"),
	},
	{
		"fieldname": "custom_nights",
		"label": "Nights",
		"fieldtype": "Int",
		"insert_after": "custom_meal_dinner",
		"depends_on": _on("Hotel"),
		"mandatory_depends_on": _required("Hotel"),
	},
	{
		"fieldname": "custom_fare_mode",
		"label": "Fare Mode",
		"fieldtype": "Select",
		"options": "\nAir\nRail\nBus",
		"insert_after": "custom_nights",
		"depends_on": _on("Fare"),
		"mandatory_depends_on": _required("Fare"),
	},
	{
		"fieldname": "custom_fare_class",
		"label": "Fare Class",
		"fieldtype": "Data",
		"insert_after": "custom_fare_mode",
		"depends_on": _on("Fare"),
		"mandatory_depends_on": _required("Fare"),
	},
	{
		"fieldname": "custom_train_name",
		"label": "Train Name",
		"fieldtype": "Data",
		"insert_after": "custom_fare_class",
		"depends_on": "eval:doc.custom_travel_item=='Fare' && doc.custom_fare_mode=='Rail'",
	},
	{
		"fieldname": "custom_odometer_start",
		"label": "Odometer Photo (Start)",
		"fieldtype": "Attach Image",
		"insert_after": "custom_train_name",
		"depends_on": _on("Own Vehicle"),
		"description": "Geotagged photo, stored as taken (its location is kept); not a receipt.",
	},
	{
		"fieldname": "custom_odometer_end",
		"label": "Odometer Photo (End)",
		"fieldtype": "Attach Image",
		"insert_after": "custom_odometer_start",
		"depends_on": _on("Own Vehicle"),
	},
	{"fieldname": "custom_travel_col_2", "fieldtype": "Column Break", "insert_after": "custom_odometer_end"},
	{
		"fieldname": "custom_policy_amount",
		"label": "Policy Amount",
		"fieldtype": "Currency",
		"read_only": 1,
		"insert_after": "custom_travel_col_2",
		"description": "What the travel policy pays for this line (set on save).",
	},
	{
		"fieldname": "custom_needs_exception",
		"label": "Needs Policy Exception",
		"fieldtype": "Check",
		"read_only": 1,
		"insert_after": "custom_policy_amount",
	},
	{
		"fieldname": "custom_policy_reasons",
		"label": "Policy Notes",
		"fieldtype": "Small Text",
		"read_only": 1,
		"insert_after": "custom_needs_exception",
		"depends_on": "eval:doc.custom_needs_exception",
	},
	{
		"fieldname": "custom_exception_reason",
		"label": "Exception Reason",
		"fieldtype": "Small Text",
		"insert_after": "custom_policy_reasons",
		"depends_on": "eval:doc.custom_needs_exception",
		"mandatory_depends_on": "eval:doc.custom_needs_exception && !doc.custom_legacy_travel",
	},
	{
		"fieldname": "custom_exception_approved",
		"label": "Exception Approved",
		"fieldtype": "Check",
		"insert_after": "custom_exception_reason",
		"depends_on": "eval:doc.custom_needs_exception",
		"description": "HR Head or Management: the line is sanctioned as claimed.",
	},
	{
		"fieldname": "custom_legacy_travel",
		"label": "Filed Without Travel Details",
		"fieldtype": "Check",
		"read_only": 1,
		"insert_after": "custom_exception_approved",
		"depends_on": "eval:doc.custom_legacy_travel",
		"description": "Filed from an older app: HR Head reviews the line and sets the sanctioned amount.",
	},
]
TRAVEL_FIELDS["Expense Claim Detail"] = CLAIM_LINE_FIELDS

# Travel Request (future.hr.travel.request): the trip, its estimate and advance, and the approval chain's
# fields (connect.chain: current approver, level, trail, rejected, stored levels). None is required: with
# the policy off the request is stock HRMS, and the Desk form hides these sections
# (public/js/travel_request_travel.js). Read-only fields are the server's.
TRAVEL_REQUEST_FIELDS = [
	{
		"fieldname": "custom_trip_section",
		"label": "Trip (Travel Policy)",
		"fieldtype": "Section Break",
		"insert_after": "description",
	},
	{
		"fieldname": "custom_from_city",
		"label": "From City",
		"fieldtype": "Data",
		"insert_after": "custom_trip_section",
	},
	{
		"fieldname": "custom_to_city",
		"label": "To City",
		"fieldtype": "Data",
		"insert_after": "custom_from_city",
	},
	{
		"fieldname": "custom_city_category",
		"label": "City Category",
		"fieldtype": "Data",
		"read_only": 1,
		"insert_after": "custom_to_city",
		"description": "Set by the server from the To City (Future HR Settings > City Categories).",
	},
	{
		"fieldname": "custom_distance_km",
		"label": "One-way Distance from Reporting Location (km)",
		"fieldtype": "Float",
		"insert_after": "custom_city_category",
	},
	{
		"fieldname": "custom_mode",
		"label": "Mode",
		"fieldtype": "Select",
		"options": "\nAir\nRail\nBus\nOwn Vehicle",
		"insert_after": "custom_distance_km",
		"description": "Own Vehicle: once approved, the trip's own-vehicle conveyance needs no other approval.",
	},
	{
		"fieldname": "custom_travel_class",
		"label": "Class",
		"fieldtype": "Data",
		"insert_after": "custom_mode",
	},
	{"fieldname": "custom_trip_col_1", "fieldtype": "Column Break", "insert_after": "custom_travel_class"},
	{
		"fieldname": "custom_trip_start",
		"label": "Trip Start",
		"fieldtype": "Datetime",
		"insert_after": "custom_trip_col_1",
	},
	{
		"fieldname": "custom_trip_end",
		"label": "Trip End",
		"fieldtype": "Datetime",
		"insert_after": "custom_trip_start",
	},
	{
		"fieldname": "custom_purpose",
		"label": "Purpose",
		"fieldtype": "Small Text",
		"insert_after": "custom_trip_end",
	},
	{
		"fieldname": "custom_company_booked_hotel",
		"label": "Hotel Booked by the Company",
		"fieldtype": "Check",
		"insert_after": "custom_purpose",
		"description": "The company pays the hotel: the trip's claims cannot include a hotel.",
	},
	{
		"fieldname": "custom_advance_section",
		"label": "Estimate and Advance",
		"fieldtype": "Section Break",
		"insert_after": "custom_company_booked_hotel",
	},
	{
		"fieldname": "custom_estimated_cost",
		"label": "Estimated Cost",
		"fieldtype": "Currency",
		"insert_after": "custom_advance_section",
	},
	{
		"fieldname": "custom_advance_needed",
		"label": "Advance Needed",
		"fieldtype": "Check",
		"insert_after": "custom_estimated_cost",
	},
	{
		"fieldname": "custom_advance_amount",
		"label": "Advance Amount",
		"fieldtype": "Currency",
		"insert_after": "custom_advance_needed",
		"depends_on": "eval:doc.custom_advance_needed",
		"description": "At most the estimated cost. The final approval creates the Employee Advance.",
	},
	{
		"fieldname": "custom_advance_col_1",
		"fieldtype": "Column Break",
		"insert_after": "custom_advance_amount",
	},
	{
		"fieldname": "custom_employee_advance",
		"label": "Employee Advance",
		"fieldtype": "Link",
		"options": "Employee Advance",
		"read_only": 1,
		"no_copy": 1,
		"insert_after": "custom_advance_col_1",
	},
	{
		"fieldname": "custom_approval_section",
		"label": "Approval",
		"fieldtype": "Section Break",
		"insert_after": "custom_employee_advance",
	},
	{
		"fieldname": "custom_approval_status",
		"label": "Approval Status",
		"fieldtype": "Select",
		"options": "\nPending\nApproved\nRejected\nCancelled",
		"read_only": 1,
		"no_copy": 1,
		"in_standard_filter": 1,
		"insert_after": "custom_approval_section",
	},
	{
		"fieldname": "custom_current_approver",
		"label": "Current Approver",
		"fieldtype": "Link",
		"options": "User",
		"read_only": 1,
		"no_copy": 1,
		"insert_after": "custom_approval_status",
	},
	{
		"fieldname": "custom_approval_col_1",
		"fieldtype": "Column Break",
		"insert_after": "custom_current_approver",
	},
	{
		"fieldname": "custom_approval_level",
		"label": "Approval Level",
		"fieldtype": "Int",
		"read_only": 1,
		"no_copy": 1,
		"insert_after": "custom_approval_col_1",
	},
	{
		"fieldname": "custom_rejected",
		"label": "Rejected",
		"fieldtype": "Check",
		"read_only": 1,
		"no_copy": 1,
		"insert_after": "custom_approval_level",
	},
	{
		"fieldname": "custom_approval_trail",
		"label": "Approval Trail",
		"fieldtype": "Small Text",
		"read_only": 1,
		"no_copy": 1,
		"print_hide": 1,
		"insert_after": "custom_rejected",
	},
	{
		"fieldname": "custom_approval_levels",
		"label": "Approval Levels",
		"fieldtype": "Small Text",
		"read_only": 1,
		"hidden": 1,
		"no_copy": 1,
		"print_hide": 1,
		"insert_after": "custom_approval_trail",
		"description": "Set by the server (travel approval matrix): the request's approvers in order.",
	},
	# PD15 for a trip planned in Future Connect (connect.travel.trips_create): the app's one id per form
	# session, so a retried create answers with the request it made. Unique, as on Expense Claim.
	{
		"fieldname": "hr_api_request_id",
		"label": "App Request ID",
		"fieldtype": "Data",
		"unique": 1,
		"read_only": 1,
		"hidden": 1,
		"no_copy": 1,
		"print_hide": 1,
		"insert_after": "custom_approval_levels",
	},
]
TRAVEL_FIELDS["Travel Request"] = TRAVEL_REQUEST_FIELDS


def ensure_travel_fields():
	"""Idempotent: creates the fields, or updates them in place if they exist."""
	create_custom_fields(TRAVEL_FIELDS, update=True)
