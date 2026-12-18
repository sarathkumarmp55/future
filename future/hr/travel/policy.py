"""Travel & Reimbursement policy (client policy FHP001): the settings, the names the tables use, and the
Employee grade that follows the designation.

Every number lives in Future HR Settings > Travel & Reimbursement; `travel_policy_enabled` (off by
default) switches the policy on. With it off nothing here changes anything."""

import frappe
from frappe.utils import cint

SETTINGS = "Future HR Settings"
ENABLED_FIELD = "travel_policy_enabled"

# the settings' scalar fields whose default is stored on migrate (setup.install.after_migrate)
SETTINGS_FIELDS = (
	ENABLED_FIELD,
	"travel_claim_deadline_days",
	"travel_settlement_working_days",
	"travel_local_distance_km",
	"travel_public_transport_km",
	"travel_odometer_max_mb",
	"travel_da_half_day_hours",
	"travel_da_full_day_hours",
	"travel_da_half_day_pct",
	"travel_meal_breakfast_pct",
	"travel_meal_lunch_pct",
	"travel_meal_dinner_pct",
)

# settings table field -> child doctype
TABLES = {
	"travel_designation_grades": "Travel Designation Grade",
	"travel_city_categories": "Travel City Category",
	"travel_conveyance_rates": "Travel Conveyance Rate",
	"travel_da_rates": "Travel DA Rate",
	"travel_hotel_limits": "Travel Hotel Limit",
	"travel_fare_entitlements": "Travel Fare Entitlement",
	"travel_approval_matrix": "Travel Approval Level",
}

# Employee Grades. The policy's rate tables treat Top and Senior Management as one grade.
TOP = "Top/Senior Management"
MIDDLE = "Middle Management"
PRIMARY = "Primary Management"
ASSOCIATES = "Associates"
GRADES = (TOP, MIDDLE, PRIMARY, ASSOCIATES)

# Expense Claim Type.custom_travel_item -> the type the defaults create when no type has the item
CLAIM_TYPES = {
	"Own Vehicle": "Local Conveyance - Own Vehicle",
	"Public Transport": "Local Conveyance - Public Transport",
	"Daily Allowance": "Daily Allowance",
	"Hotel": "Hotel Accommodation",
	"Fare": "Travel Fare",
	"Parking & Toll": "Parking & Toll",
}

NATURES = ("Local Conveyance", "Inland Travel", "Travel Advance", "Policy Exception", "Upgrade")


ODOMETER_MB_FIELD = "travel_odometer_max_mb"
DEFAULT_ODOMETER_MB = 8


def odometer_max_bytes() -> int:
	"""The largest odometer photo accepted (TR-43), in bytes: the settings' MB, 8 when empty or 0."""
	mb = cint(frappe.db.get_single_value(SETTINGS, ODOMETER_MB_FIELD)) or DEFAULT_ODOMETER_MB
	return max(mb, 1) * 1_048_576


def enabled() -> bool:
	return bool(cint(frappe.db.get_single_value(SETTINGS, ENABLED_FIELD)))


def grade_for_designation(designation) -> str | None:
	"""The grade the Designation → Grade table gives the designation (None when unmapped)."""
	if not designation:
		return None
	return frappe.db.get_value(
		TABLES["travel_designation_grades"],
		{
			"parent": SETTINGS,
			"parenttype": SETTINGS,
			"parentfield": "travel_designation_grades",
			"designation": designation,
		},
		"grade",
	)


def fill_grade(doc, method=None):
	"""Employee validate: with the travel policy on, a blank grade takes the designation's grade. A grade
	HR set is never changed."""
	if doc.get("grade") or not doc.get("designation") or not enabled():
		return
	grade = grade_for_designation(doc.designation)
	if grade and frappe.db.exists("Employee Grade", grade):
		doc.grade = grade
