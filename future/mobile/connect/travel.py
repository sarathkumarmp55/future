"""Travel in Future Connect (travel policy FHP001, TR-34): what the claim and trip forms need, a live quote
of one travel line, and the employee's own trips (Travel Requests). Always the session's employee: no
endpoint takes an employee. GET for reads, POST for writes.

- options(): the employee's grade, the travel expense types, vehicles, city categories, the fare classes
  of the grade (with approval_required), km limits, the claim deadline, the local distance, and their open
  or approved trips. With the policy off: {"enabled": false} and nothing else.
- quote(item, data): the travel engine's price of one line for the employee (future.hr.travel.engine),
  with the claim's own preconditions (deadline, an approved Travel Request for an inland trip). Writes
  nothing. Refused while the policy is off.
- trips_create(data, request_id): a Travel Request for the employee; the approval chain starts on it
  (future.hr.travel.request). Idempotent by the app's request id (PD15), as api/v1/expense.create.
- trips_list() / trips_get(name): the employee's own requests, newest first; another's is a
  PermissionError, the same answer as a name that does not exist.

Claims are filed with api/v1/expense.create (travel keys and odometer photos, TR-35)."""

import json
import re

import frappe
from frappe import _
from frappe.utils import cint, flt, get_datetime, getdate, nowdate

from future.hr.travel import claim, engine
from future.hr.travel import request as travel_request
from future.hr.travel.policy import SETTINGS, TABLES, enabled
from future.mobile.api.v1.expense import configured_types
from future.mobile.connect import progress
from future.mobile.connect.context import connect_api, current_employee
from future.mobile.kinds import get_kind
from future.mobile.kinds.expense import company_money, plain
from future.mobile.utils.request_input import (
	REQUEST_ID_FIELD,
	REQUEST_ID_RE,
	create_once,
	invalid,
	parse_amount,
)

DOCTYPE = travel_request.DOCTYPE
OFF_MESSAGE = "The travel policy is not in use."
DENIED = "You cannot view this trip."
TRIP_MODES = ("Air", "Rail", "Bus", "Own Vehicle")
TRAVEL_TYPES = ("Domestic", "International")
DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
DATETIME_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[ T][0-9]{2}:[0-9]{2}(:[0-9]{2})?")
MAX_TEXT = 140
MAX_PURPOSE = 1000
MAX_NUMBER = 1_000_000
MAX_TRIPS = 100
SAVEPOINT = "connect_travel_trip_create"
EMPLOYEE_FIELDS = (
	"name",
	"company",
	"grade",
	"designation",
	"custom_regular_traveller",
	"custom_vehicle_approved",
)
# quote: the line keys the engine reads (engine module docstring); vehicle approval and a company-booked
# hotel are the server's (the Employee, the linked request), never the client's.
QUOTE_NUMBERS = ("amount", "km", "distance_km", "nights")
QUOTE_TEXTS = ("city", "city_category", "vehicle", "mode", "travel_class", "train_name", "travel_request")
QUOTE_FLAGS = ("odometer_start", "odometer_end")
LIST_FIELDS = (
	"name",
	"company",
	"employee",
	"purpose_of_travel",
	"custom_from_city",
	"custom_to_city",
	"custom_trip_start",
	"custom_trip_end",
	"custom_purpose",
	"custom_estimated_cost",
	"custom_advance_amount",
	"custom_employee_advance",
	travel_request.STATUS_FIELD,
	travel_request.REJECTED_FIELD,
	"docstatus",
	"creation",
)


def _require_enabled() -> None:
	if not enabled():
		frappe.throw(_(OFF_MESSAGE))


def _employee() -> frappe._dict:
	return frappe.db.get_value("Employee", current_employee().name, list(EMPLOYEE_FIELDS), as_dict=True)


# -- options -----------------------------------------------------------------------------------------


@connect_api(methods=["GET"])
def options() -> dict:
	"""What the travel forms need (see the module docstring); {"enabled": false} with the policy off."""
	if not enabled():
		return {"enabled": False}
	employee = _employee()
	grade = engine.grade_of(employee)
	tables = engine.tables()
	currency, precision = company_money(employee.company)
	items = frappe.get_all(
		"Expense Claim Type",
		filters={
			"name": ("in", sorted(configured_types(employee.company)) or [""]),
			claim.ITEM_FIELD: ("is", "set"),
		},
		fields=["name", "description", claim.ITEM_FIELD],
		order_by="name asc",
	)
	vehicles = []
	for vehicle in engine.VEHICLES:
		row = tables.conveyance.get((grade, vehicle))
		if row:
			vehicles.append(
				{
					"vehicle": vehicle,
					"rate": flt(row.rate),
					"km_limit": flt(row.km_limit),
					"odometer_required": bool(cint(row.odometer_required)),
				}
			)
	return {
		"enabled": True,
		"grade": grade,
		"currency": currency,
		"precision": precision,
		"items": [
			{
				"expense_type": t.name,
				"item": t.get(claim.ITEM_FIELD),
				"unit": engine.ITEMS[t.get(claim.ITEM_FIELD)][0],
				"description": plain(t.description),
			}
			for t in items
			if t.get(claim.ITEM_FIELD) in engine.ITEMS
		],
		"vehicles": vehicles,
		"vehicle_approved": bool(cint(employee.custom_vehicle_approved)),
		"regular_traveller": bool(cint(employee.custom_regular_traveller)),
		"city_categories": [
			{"city": r.city, "category": r.category}
			for r in frappe.get_all(
				TABLES["travel_city_categories"],
				filters={"parent": SETTINGS, "parenttype": SETTINGS, "parentfield": "travel_city_categories"},
				fields=["city", "category"],
				order_by="idx asc",
			)
		],
		"default_city_category": "C",
		"da_rates": _by_category(tables.da, grade),
		"hotel_limits": _by_category(tables.hotel, grade),
		"fare_classes": {
			mode: [
				{
					"travel_class": r.travel_class,
					"approval_required": bool(cint(r.approval_required)),
					"exclude_vande_bharat": bool(cint(r.exclude_vande_bharat)),
					"remarks": r.remarks or "",
				}
				for r in tables.fares.get((grade, mode), [])
			]
			for mode in engine.MODES
		},
		"km_limits": {
			**{v["vehicle"]: v["km_limit"] for v in vehicles},
			"Public Transport": flt(tables.public_km),
		},
		"meals": list(engine.MEALS),
		"trip_modes": list(TRIP_MODES),
		"travel_types": list(TRAVEL_TYPES),
		"purposes": frappe.get_all("Purpose of Travel", pluck="name", order_by="name asc"),
		"deadline_days": cint(frappe.db.get_single_value(SETTINGS, "travel_claim_deadline_days")),
		"local_distance_km": flt(tables.local_km),
		"trips": _open_trips(employee.name, currency, precision),
	}


def _by_category(table: dict, grade) -> dict:
	return {category: flt(amount) for (g, category), amount in table.items() if g == grade}


def _open_trips(employee: str, currency, precision: int) -> list[dict]:
	"""The employee's open (undecided) and approved trips, newest first: what a claim line links."""
	rows = frappe.get_all(
		DOCTYPE,
		filters={"employee": employee, "docstatus": ("<", 2), travel_request.REJECTED_FIELD: 0},
		fields=list(LIST_FIELDS),
		order_by="creation desc",
		limit_page_length=MAX_TRIPS,
	)
	kind = get_kind("travel")
	return [
		{
			"name": r.name,
			"from_city": r.custom_from_city or "",
			"to_city": r.custom_to_city or "",
			"trip_start": _datetime(r.custom_trip_start),
			"trip_end": _datetime(r.custom_trip_end),
			"status": kind.status(r),
			"advance_amount": flt(r.custom_advance_amount, precision),
			"currency": currency,
		}
		for r in rows
	]


# -- quote -------------------------------------------------------------------------------------------


@connect_api(methods=["GET"])
def quote(item: str, data: str = "{}") -> dict:
	"""The policy's price of one travel line for the session employee: {policy_amount, unit, limits,
	needs_exception, reasons, refused} (future.hr.travel.engine.quote), plus the claim's preconditions
	(claim deadline, approved Travel Request for an inland trip) as the claim will apply them. `item`: a
	travel item ("Own Vehicle") or an Expense Claim Type that has one; `data`: JSON of the line (engine
	keys, `expense_date`, `travel_request`; odometer_start / odometer_end true when the photos are taken).
	Reads only."""
	_require_enabled()
	employee = _employee()
	item = _travel_item(item)
	parsed = _json(data)
	line = {}
	for key in QUOTE_NUMBERS:
		value = _number(parsed.get(key))
		if value is not None:
			line[key] = value
	for key in QUOTE_TEXTS:
		value = _text(parsed.get(key), MAX_TEXT)
		if value:
			line[key] = value
	for key in QUOTE_FLAGS:
		line[key] = bool(parsed.get(key) is True or cint(parsed.get(key)) == 1)
	for key in ("trip_start", "trip_end"):
		value = _datetime_input(parsed.get(key))
		if value:
			line[key] = value
	meals = parsed.get("meals")
	if meals not in (None, ""):
		if not isinstance(meals, list) or not all(isinstance(m, str) for m in meals):
			invalid()
		line["meals"] = meals
	expense_date = parsed.get("expense_date")
	if expense_date not in (None, ""):
		if not isinstance(expense_date, str) or not DATE_RE.fullmatch(expense_date):
			frappe.throw(_("Invalid date."))
		expense_date = getdate(expense_date)
	request = claim.approved_travel_request(line.get("travel_request"), employee.name)
	line["vehicle_approved"] = bool(cint(employee.custom_vehicle_approved)) or bool(
		request and request.get(claim.TR_MODE_FIELD) == claim.OWN_VEHICLE_MODE
	)
	line["company_booked"] = claim.booked_by_company(request)
	result = engine.quote(employee, item, line)
	if not result["refused"]:
		row = frappe._dict(
			custom_trip_end=line.get("trip_end"),
			expense_date=expense_date or None,
			custom_travel_request=line.get("travel_request"),
		)
		claim.apply_preconditions(row, item, line, employee, request, result, getdate(nowdate()))
	return result


def _travel_item(item) -> str:
	if isinstance(item, str) and item in engine.ITEMS:
		return item
	travel = isinstance(item, str) and item and claim.travel_item(item)
	if not travel or travel not in engine.ITEMS:
		frappe.throw(_("{0} is not a travel expense.").format(str(item or "")[:MAX_TEXT]))
	return travel


# -- trips -------------------------------------------------------------------------------------------


@connect_api(methods=["POST"])
def trips_create(data: str, request_id: str = "") -> dict:
	"""Plan a trip: a Travel Request for the session employee from `data` (JSON: from_city, to_city,
	trip_start, trip_end "YYYY-MM-DD HH:MM[:SS]", purpose, purpose_of_travel, distance_km, mode
	(Air / Rail / Bus / Own Vehicle), travel_class, travel_type (Domestic / International),
	company_booked_hotel, estimated_cost, advance_amount "12.50"), `request_id` (PD15). Its approval
	levels start on it (future.hr.travel.request). -> trips_get's answer plus "duplicate"."""
	_require_enabled()
	employee = _employee()
	request_id = (request_id or "").strip() if isinstance(request_id, str) else invalid()
	if request_id and not REQUEST_ID_RE.fullmatch(request_id):
		invalid()
	if request_id:
		found = _existing(employee.name, request_id)
		if found:
			return found
	values = _trip_values(employee, _json(data))

	def build():
		doc = frappe.get_doc(
			{
				"doctype": DOCTYPE,
				"employee": employee.name,
				"company": employee.company,
				**values,
				REQUEST_ID_FIELD: request_id or None,
			}
		)
		# Stock v16 gives the Employee role no permission on Travel Request: the employee is the session's
		# and every value is checked here (the chain and future.hr.travel.request own the rest).
		doc.flags.ignore_permissions = True
		return doc

	def after(doc):
		return dict(_trip(doc.name), duplicate=False)

	return create_once(employee.name, request_id, _existing, build, after, SAVEPOINT)


def _existing(employee: str, request_id: str, for_update: bool = False) -> dict | None:
	name = frappe.db.get_value(
		DOCTYPE, {REQUEST_ID_FIELD: request_id, "employee": employee}, "name", for_update=for_update
	)
	return dict(_trip(name), duplicate=True) if name else None


def _trip_values(employee, data: dict) -> dict:
	company = employee.company
	precision = company_money(company)[1]
	values = {}
	for key, field in (("from_city", "custom_from_city"), ("to_city", "custom_to_city")):
		value = _text(data.get(key), MAX_TEXT)
		if not value:
			frappe.throw(_("Give the city the trip goes from and to."))
		values[field] = value
	start, end = _datetime_input(data.get("trip_start")), _datetime_input(data.get("trip_end"))
	if not start or not end:
		frappe.throw(_("Give the trip start and end."))
	values.update(custom_trip_start=start, custom_trip_end=end)
	purpose = _text(data.get("purpose"), MAX_PURPOSE)
	if not purpose:
		frappe.throw(_("Give the purpose of the trip."))
	values["custom_purpose"] = purpose
	values["purpose_of_travel"] = _purpose_of_travel(data.get("purpose_of_travel"))
	travel_type = _text(data.get("travel_type"), MAX_TEXT) or "Domestic"
	if travel_type not in TRAVEL_TYPES:
		invalid()
	values["travel_type"] = travel_type
	distance = _number(data.get("distance_km"))
	if distance is not None:
		values["custom_distance_km"] = distance
	mode = _text(data.get("mode"), MAX_TEXT)
	if mode:
		picked = engine._pick(mode, TRIP_MODES)
		if not picked:
			frappe.throw(_("Choose the mode: Air, Rail, Bus or Own Vehicle."))
		values["custom_mode"] = picked
	travel_class = _text(data.get("travel_class"), MAX_TEXT)
	if travel_class:
		values["custom_travel_class"] = travel_class
	booked = data.get("company_booked_hotel")
	if booked not in (None, ""):
		if not isinstance(booked, bool | int) or booked not in (0, 1):
			invalid()
		values["custom_company_booked_hotel"] = int(booked)
	if data.get("estimated_cost") not in (None, ""):
		values["custom_estimated_cost"] = parse_amount(data.get("estimated_cost"), precision)
	if data.get("advance_amount") not in (None, ""):
		values["custom_advance_amount"] = parse_amount(data.get("advance_amount"), precision)
		values["custom_advance_needed"] = 1
	return values


def _purpose_of_travel(value) -> str:
	"""The HRMS Purpose of Travel (required on a Travel Request): the one given, or the only one there is."""
	value = _text(value, MAX_TEXT)
	if value:
		if not frappe.db.exists("Purpose of Travel", value):
			frappe.throw(_("Choose one of the purposes of travel."))
		return value
	purposes = frappe.get_all("Purpose of Travel", pluck="name", limit_page_length=2)
	if len(purposes) == 1:
		return purposes[0]
	if not purposes:
		frappe.throw(_("Purposes of travel are not set up yet. Contact HR."))
	frappe.throw(_("Choose one of the purposes of travel."))


@connect_api(methods=["GET"])
def trips_list() -> list[dict]:
	"""The session employee's trips, newest first: the request kind's summary, the route and dates, who
	holds an open one now (`pending_with`, `level_label`) and its advance."""
	employee = current_employee()
	rows = frappe.get_all(
		DOCTYPE,
		filters={"employee": employee.name},
		fields=list({*LIST_FIELDS, *progress.extra_fields(DOCTYPE)}),
		order_by="creation desc",
		limit_page_length=MAX_TRIPS,
	)
	kind = get_kind("travel")
	cache: dict = {}
	result = []
	for row in rows:
		pending = progress.pending_with(row, DOCTYPE, cache)
		result.append(
			{
				**kind.summary(row),
				"from_city": row.custom_from_city or "",
				"to_city": row.custom_to_city or "",
				"trip_start": _datetime(row.custom_trip_start),
				"trip_end": _datetime(row.custom_trip_end),
				"level_label": pending["label"] if pending else "",
				"pending_with": pending,
				"employee_advance": row.custom_employee_advance or None,
			}
		)
	return result


@connect_api(methods=["GET"])
def trips_get(name: str) -> dict:
	"""One of the session employee's trips: the request kind's detail (levels with who and where each
	stands, the current level's label), its progress and its advance. Another employee's trip, or none,
	is a PermissionError."""
	return _trip(name, current_employee().name)


def _trip(name: str, employee: str | None = None) -> dict:
	"""trips_get's answer for request `name` (when `employee` is given, only if it is theirs)."""
	owner = isinstance(name, str) and name and frappe.db.get_value(DOCTYPE, name, "employee")
	if not owner or (employee is not None and owner != employee):
		frappe.throw(_(DENIED), frappe.PermissionError)
	kind = get_kind("travel")
	doc = frappe.get_doc(DOCTYPE, name)
	result = kind.detail(doc, is_own=True)
	result["progress"] = progress.steps(doc, DOCTYPE)
	result["pending_with"] = progress.pending_with(doc, DOCTYPE)
	result["advance"] = _advance(doc.get(travel_request.ADVANCE_LINK_FIELD), result["precision"])
	return result


def _advance(name: str | None, precision: int) -> dict | None:
	"""The trip's Employee Advance: amounts and what is still to settle (paid - claimed - returned)."""
	if not name:
		return None
	row = frappe.db.get_value(
		"Employee Advance",
		name,
		["name", "docstatus", "status", "advance_amount", "paid_amount", "claimed_amount", "return_amount"],
		as_dict=True,
	)
	if not row:
		return None
	pending = flt(row.paid_amount) - flt(row.claimed_amount) - flt(row.return_amount)
	return {
		"name": row.name,
		"status": row.status or "",
		"docstatus": cint(row.docstatus),
		"advance_amount": flt(row.advance_amount, precision),
		"paid_amount": flt(row.paid_amount, precision),
		"claimed_amount": flt(row.claimed_amount, precision),
		"return_amount": flt(row.return_amount, precision),
		"pending_amount": flt(max(pending, 0), precision),
	}


# -- input -------------------------------------------------------------------------------------------


def _json(value) -> dict:
	try:
		parsed = json.loads(value) if isinstance(value, str) else value
	except ValueError:
		parsed = None
	if not isinstance(parsed, dict):
		invalid()
	return parsed


def _number(value) -> float | None:
	if value in (None, ""):
		return None
	if isinstance(value, bool) or not isinstance(value, int | float | str):
		invalid()
	try:
		number = float(value)
	except ValueError:
		invalid()
	if not 0 <= number <= MAX_NUMBER:  # NaN fails both
		invalid()
	return number


def _text(value, limit: int) -> str:
	if value is None:
		return ""
	if not isinstance(value, str):
		invalid()
	value = value.strip()
	if len(value) > limit:
		frappe.throw(_("Text is too long."))
	return value


def _datetime_input(value):
	if value in (None, ""):
		return None
	if not isinstance(value, str) or not DATETIME_RE.fullmatch(value.strip()):
		frappe.throw(_("Invalid date."))
	try:
		return get_datetime(value.strip().replace("T", " "))
	except ValueError:
		frappe.throw(_("Invalid date."))


def _datetime(value) -> str | None:
	return get_datetime(value).strftime("%Y-%m-%d %H:%M:%S") if value else None
