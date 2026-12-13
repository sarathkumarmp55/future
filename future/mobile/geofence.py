"""Geofence helpers. HRMS skips its own radius check when a check-in falls outside any shift
window, so hr_api resolves the employee's location itself, for any shift type."""

from datetime import datetime

import frappe
from frappe.utils import getdate
from hrms.hr.utils import get_distance_between_coordinates


def active_shift_location(employee: str, at: datetime) -> dict | None:
	"""The Shift Location of the employee's Active, submitted Shift Assignment valid on `at`.

	Mirrors HRMS's EmployeeCheckin filters except `shift_type` equality. If several assignments
	match, the one with the most recent start_date wins (ties broken by latest creation).
	"""
	day = getdate(at)
	rows = frappe.get_all(
		"Shift Assignment",
		filters={
			"employee": employee,
			"docstatus": 1,
			"status": "Active",
			"shift_location": ["is", "set"],
			"start_date": ["<=", day],
		},
		or_filters=[["end_date", ">=", day], ["end_date", "is", "not set"]],
		fields=["shift_location"],
		order_by="start_date desc, creation desc",
		limit=1,
	)
	if not rows:
		return None
	loc = frappe.db.get_value(
		"Shift Location",
		rows[0].shift_location,
		["name", "latitude", "longitude", "checkin_radius"],
		as_dict=True,
	)
	if not loc:
		return None
	return {
		"name": loc.name,
		"latitude": loc.latitude,
		"longitude": loc.longitude,
		"radius": loc.checkin_radius,
	}


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
	"""Haversine distance in metres (HRMS argument order: lat1, long1, lat2, long2)."""
	return get_distance_between_coordinates(lat1, lon1, lat2, lon2)
