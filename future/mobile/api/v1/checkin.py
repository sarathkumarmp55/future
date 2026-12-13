"""Check-in for the session employee: server time, own geofence check and a duplicate guard."""

import builtins
import math
from datetime import timedelta

import frappe
from frappe import _
from frappe.utils import add_to_date, cint, flt, get_datetime, getdate, now_datetime, nowdate
from hrms.api import get_hr_settings
from hrms.hr.doctype.employee_checkin.employee_checkin import CheckinRadiusExceededError
from hrms.hr.doctype.shift_assignment.shift_assignment import get_actual_start_end_datetime_of_shift

from future.mobile.geofence import active_shift_location, distance_m
from future.mobile.utils.dates import parse_date
from future.mobile.utils.session import get_session_employee, run_locked

LOG_TYPES = ("IN", "OUT")


@frappe.whitelist(methods=["GET"])
def status() -> dict:
	"""What the check-in screen needs: the next action, the last log and the geofence."""
	employee = get_session_employee()
	settings = _settings()
	now = now_datetime()
	last = _last_log(employee)
	return {
		"next_action": _next_action(last),
		"last_log": {"log_type": last.log_type, "time": _fmt(last.time)} if last else None,
		"server_time": _fmt(now),
		"allow_checkin": settings["allow_checkin"],
		"geolocation": settings["geolocation"],
		"location": _geofence(employee, now),
		"shift": _shift(employee, now),
	}


@frappe.whitelist(methods=["POST"])
def create(
	log_type: str,
	latitude: float | None = None,
	longitude: float | None = None,
	accuracy: float | None = None,
	is_mocked: int = 0,
) -> dict:
	"""Record an IN/OUT log for the session employee at the server's current time."""
	employee = get_session_employee()
	settings = _settings()
	if not settings["allow_checkin"]:
		frappe.throw(_("Check-in from the mobile app is turned off."), frappe.PermissionError)
	if log_type not in LOG_TYPES:
		frappe.throw(_("Invalid check-in type."), frappe.ValidationError)

	latitude, longitude, accuracy = _num(latitude), _num(longitude), _num(accuracy)
	if not _valid_location(latitude, longitude, accuracy):
		frappe.throw(_("Invalid location."), frappe.ValidationError)

	def record(track):
		# Runs with this employee's requests serialised; the last-log read sees a log committed by
		# a request we waited on (see lock_employee: no range lock, so no cross-employee deadlock).
		if log_type != _next_action(_last_log(employee)):
			msg = _("You are already checked in.") if log_type == "IN" else _("You are already checked out.")
			frappe.throw(msg, frappe.ValidationError)

		now = now_datetime()
		if settings["geolocation"]:
			# (0, 0) is what a failed GPS fix often reports; HRMS treats it as missing too.
			if latitude is None or longitude is None or (latitude == 0 and longitude == 0):
				frappe.throw(_("Location is required to check in."), frappe.ValidationError)
			loc = _geofence(employee, now)
			if loc and distance_m(loc["latitude"], loc["longitude"], latitude, longitude) > loc["radius"]:
				frappe.throw(
					_("You must be within {0} meters of your shift location to check in.").format(
						loc["radius"]
					),
					exc=CheckinRadiusExceededError,
				)

		doc = track(
			frappe.get_doc(
				{
					"doctype": "Employee Checkin",
					"employee": employee,
					"log_type": log_type,
					"time": now,
					"latitude": latitude,
					"longitude": longitude,
					"hr_api_accuracy": accuracy,
					"hr_api_is_mocked": 1 if cint(is_mocked) else 0,
				}
			)
		)
		doc.insert()
		return {"name": doc.name, "log_type": doc.log_type, "time": _fmt(doc.time)}

	return run_locked(employee, record)


@frappe.whitelist(methods=["GET"])
def day_logs(date: str | None = None) -> builtins.list[dict]:
	"""The session employee's check-in logs on a site date (default today), oldest first."""
	employee = get_session_employee()
	if date is None or date == "":
		day = getdate(nowdate())
	else:
		day = parse_date(date)
	start = get_datetime(f"{day.isoformat()} 00:00:00")
	rows = frappe.get_all(
		"Employee Checkin",
		filters={
			"employee": employee,
			"time": ["between", [start, add_to_date(start, days=1) - timedelta(microseconds=1)]],
		},
		fields=["name", "log_type", "time"],
		order_by="time asc, creation asc",
	)
	return [{"name": r.name, "log_type": r.log_type, "time": _fmt(r.time)} for r in rows]


# Published as `future.mobile.api.v1.checkin.list` (as approvals.list); `builtins.list` in annotations
# because this name shadows the builtin for the module.
list = day_logs


def _settings() -> dict:
	hr_settings = get_hr_settings()
	return {
		"allow_checkin": bool(hr_settings.allow_employee_checkin_from_mobile_app),
		"geolocation": bool(hr_settings.allow_geolocation_tracking),
	}


def _last_log(employee: str):
	return frappe.db.get_value(
		"Employee Checkin",
		{"employee": employee},
		["log_type", "time"],
		order_by="time desc, creation desc",
		as_dict=True,
	)


def _valid_location(latitude, longitude, accuracy) -> bool:
	for value in (latitude, longitude, accuracy):
		if value is not None and not math.isfinite(value):
			return False
	if latitude is not None and abs(latitude) > 90:
		return False
	if longitude is not None and abs(longitude) > 180:
		return False
	return True


def _next_action(last) -> str:
	return "OUT" if last and last.log_type == "IN" else "IN"


def _geofence(employee: str, at) -> dict | None:
	"""The active shift location, or None when it can't act as a geofence (radius <= 0, no coords)."""
	loc = active_shift_location(employee, at)
	if not loc or (loc["radius"] or 0) <= 0 or not (loc["latitude"] or loc["longitude"]):
		return None
	return loc


def _shift(employee: str, at) -> dict | None:
	timings = get_actual_start_end_datetime_of_shift(employee, at, True)
	if not timings:
		return None
	return {
		"name": timings.shift_type.name,
		"start": _fmt(timings.start_datetime) if timings.start_datetime else None,
		"end": _fmt(timings.end_datetime) if timings.end_datetime else None,
	}


def _fmt(value) -> str:
	"""Site-timezone datetime as 'YYYY-MM-DD HH:MM:SS' (no microseconds)."""
	return get_datetime(value).strftime("%Y-%m-%d %H:%M:%S")


def _num(value) -> float | None:
	if value is None or value == "":
		return None
	return flt(value)
