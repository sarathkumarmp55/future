"""The travel engine: prices one travel line by the travel policy (FHP001) in Future HR Settings.

Pure: it reads the settings and their tables (one loader, cached for the request) and writes nothing.
`quote(employee, item, data)` returns

	{policy_amount, unit, limits, needs_exception, reasons, refused}

- policy_amount: what the policy pays for the line (INR, 2 decimals, rounded half up).
- needs_exception: the line goes through the Policy Exception approval; `reasons` say why, naming the
  limit. A claimed amount above the policy amount always needs it.
- refused: the line cannot be claimed at all (a hotel the company booked); no exception path.

`item` is an Expense Claim Type travel item (policy.CLAIM_TYPES). `data` keys, all optional:
	amount            the claimed amount
	trip_start/end    datetimes of the trip (DA hours, hotel nights, own-vehicle days)
	city              the destination; or city_category (A/B/C) when no city is given
	distance_km       declared one-way distance from the reporting location (local trip at or under
	                  the settings' travel_local_distance_km: no DA, no hotel)
	vehicle, km, vehicle_approved, odometer_start, odometer_end      Own Vehicle
	km                                                                Public Transport
	meals             Daily Allowance: meals provided, a list of Breakfast/Lunch/Dinner for every day,
	                  or {date: [meals]} per calendar day
	nights, company_booked                                            Hotel
	mode (Air/Rail/Bus), travel_class, train_name                     Fare
"""

import re
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

import frappe
from frappe.utils import flt, fmt_money, get_datetime, getdate
from frappe.utils.caching import request_cache

from future.hr.travel.policy import CLAIM_TYPES, SETTINGS, TABLES

# The policy's DA rules, not yet in the settings: share of the day's DA by hours on that calendar day
# (under 6 h nil, 6–12 h half, 12 h and above full), and the share each meal provided takes off.
DA_HOURS = ((12, Decimal(1)), (6, Decimal("0.5")))
MEAL_SHARES = {"Breakfast": Decimal("0.2"), "Lunch": Decimal("0.4"), "Dinner": Decimal("0.4")}
MODES = ("Air", "Rail", "Bus")
VANDE_BHARAT = "vande bharat"


def _norm(value) -> str:
	return re.sub(r"\s*/\s*", "/", " ".join(str(value or "").lower().split()))


def _money(value) -> float:
	return float(Decimal(str(value or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _dec(value) -> Decimal:
	return Decimal(str(flt(value)))


def _flag(value) -> bool:
	if isinstance(value, str):
		return value.strip().lower() in ("1", "true", "yes", "on")
	return bool(value)


def _inr(value) -> str:
	return fmt_money(_money(value), 2, "INR")


def _km(value) -> str:
	return f"{flt(value):g} km"


# -- the tables ------------------------------------------------------------------------------------


@request_cache
def _tables() -> frappe._dict:
	def rows(field, fields):
		return frappe.get_all(
			TABLES[field],
			filters={"parent": SETTINGS, "parenttype": SETTINGS, "parentfield": field},
			fields=fields,
			order_by="idx asc",
		)

	fares = {}
	for row in rows(
		"travel_fare_entitlements", ["grade", "mode", "travel_class", "approval_required", "remarks"]
	):
		fares.setdefault((row.grade, row.mode), []).append(row)
	return frappe._dict(
		local_km=flt(frappe.db.get_single_value(SETTINGS, "travel_local_distance_km")),
		public_km=flt(frappe.db.get_single_value(SETTINGS, "travel_public_transport_km")),
		designations={
			r.designation: r.grade for r in rows("travel_designation_grades", ["designation", "grade"])
		},
		cities={_norm(r.city): r.category for r in rows("travel_city_categories", ["city", "category"])},
		conveyance={
			(r.grade, r.vehicle): r
			for r in rows(
				"travel_conveyance_rates", ["grade", "vehicle", "rate", "km_limit", "odometer_required"]
			)
		},
		da={
			(r.grade, r.city_category): r.amount
			for r in rows("travel_da_rates", ["grade", "city_category", "amount"])
		},
		hotel={
			(r.grade, r.city_category): r.amount
			for r in rows("travel_hotel_limits", ["grade", "city_category", "amount"])
		},
		fares=fares,
	)


def clear_cache():
	"""Forget the tables loaded in this request (after HR changes the settings in the same request)."""
	cache = getattr(frappe.local, "request_cache", None)
	if cache is not None:
		cache.pop(_tables.__wrapped__, None)


# -- grade and city --------------------------------------------------------------------------------


def grade_of(employee) -> str | None:
	"""The employee's travel grade: Employee.grade, else the Designation → Grade table's grade for the
	designation. `employee` is an Employee name, or a mapping with grade / designation."""
	if isinstance(employee, str):
		values = frappe.db.get_value("Employee", employee, ["grade", "designation"], as_dict=True) or {}
	else:
		values = employee or {}
	grade = values.get("grade")
	if not grade and values.get("designation"):
		grade = _tables().designations.get(values.get("designation"))
	return grade or None


def city_category(city) -> str | None:
	"""A or B from the City Category table (matched without regard to case or spacing), else C; None
	when no city is given."""
	if not _norm(city):
		return None
	return _tables().cities.get(_norm(city)) or "C"


# -- the quote -------------------------------------------------------------------------------------


class _Line:
	def __init__(self, employee, item, data):
		self.data = frappe._dict(data or {})
		self.t = _tables()
		self.grade = grade_of(employee)
		self.reasons: list[str] = []
		self.limits: dict = {}
		self.limit_text = ""
		self.refused = False
		self.claimed = None if self.data.get("amount") in (None, "") else _money(self.data.amount)

	def need(self, reason):
		self.reasons.append(reason)

	def has_grade(self) -> bool:
		if not self.grade:
			self.need("The employee has no travel grade: HR sets it on the Employee or maps the designation.")
		return bool(self.grade)

	def category(self) -> str:
		category = city_category(self.data.get("city")) or self.data.get("city_category")
		if category not in ("A", "B", "C"):
			self.need("Give the city of the trip.")
			category = "C"
		self.limits["city_category"] = category
		return category

	def is_local(self, what) -> bool:
		"""A local trip (one way at or under the local distance) gets no DA or hotel."""
		distance = self.data.get("distance_km")
		if distance in (None, ""):
			self.need(
				f"Give the one-way distance from the reporting location: trips up to {_km(self.t.local_km)} "
				"are local and get no daily allowance or hotel."
			)
			return False
		if flt(distance) <= self.t.local_km:
			self.need(
				f"Local trip ({_km(distance)}, up to {_km(self.t.local_km)} one way from the reporting "
				f"location): no {what}."
			)
			return True
		return False

	def trip(self) -> tuple[datetime, datetime] | None:
		start, end = self.data.get("trip_start"), self.data.get("trip_end")
		if not start or not end:
			return None
		start, end = get_datetime(start), get_datetime(end)
		return (start, end) if end > start else None

	def actuals(self) -> Decimal:
		return _dec(self.claimed)


def _own_vehicle(line: _Line):
	vehicle = line.data.get("vehicle")
	km = _dec(line.data.get("km"))
	if km <= 0:
		line.need("Give the kilometres travelled.")
	if not vehicle:
		line.need("Choose the vehicle (Two-Wheeler or Four-Wheeler).")
		return Decimal(0)
	if not line.has_grade():
		return Decimal(0)
	row = line.t.conveyance.get((line.grade, vehicle))
	if not row:
		line.need(f"The travel policy has no {vehicle} rate for {line.grade}.")
		return Decimal(0)
	trip = line.trip()
	days = (trip[1].date() - trip[0].date()).days + 1 if trip else 1
	rate, per_day = _dec(row.rate), _dec(row.km_limit)
	allowed = per_day * days  # 0 = no km limit
	line.limits.update(
		rate=flt(row.rate),
		km_limit=flt(row.km_limit),
		days=days,
		km_allowed=flt(allowed) or None,
		odometer_required=bool(row.odometer_required),
	)
	paid_km = min(km, allowed) if allowed else km
	if allowed and km > allowed:
		line.need(
			f"{_km(km)} is above the {vehicle} limit of {_km(per_day)} a day ({_km(allowed)} for {days} "
			f"day{'s' if days > 1 else ''}): HR approval is needed beyond it."
		)
	if not _flag(line.data.get("vehicle_approved")):
		line.need("Personal vehicle use needs prior approval from the Reporting Manager or HR.")
	if row.odometer_required and not (line.data.get("odometer_start") and line.data.get("odometer_end")):
		line.need(f"Geotagged odometer photos (start and end) are required for {line.grade}.")
	line.limit_text = f"{_inr(rate)} a km for {_km(paid_km)}"
	return paid_km * rate


def _public_transport(line: _Line):
	limit = line.t.public_km
	line.limits.update(km_limit=limit or None)
	km = line.data.get("km")
	if limit and km not in (None, "") and flt(km) > limit:
		line.need(
			f"{_km(km)} is above the public transport limit of {_km(limit)}: prior approval is needed beyond it."
		)
	return line.actuals()


def _parking_toll(line: _Line):
	return line.actuals()


def _meals(meals, day) -> list[str]:
	if isinstance(meals, dict):
		meals = next((v for k, v in meals.items() if getdate(k) == day), None)
	if isinstance(meals, str):
		meals = [meals]
	wanted = {_norm(m) for m in meals or ()}
	return [name for name in MEAL_SHARES if _norm(name) in wanted]


def _day_share(hours) -> Decimal:
	return next((share for at_least, share in DA_HOURS if hours >= at_least), Decimal(0))


def _daily_allowance(line: _Line):
	if not line.has_grade():
		return Decimal(0)
	category = line.category()
	if line.is_local("daily allowance"):
		return Decimal(0)
	daily = line.t.da.get((line.grade, category))
	if daily is None:
		line.need(f"The travel policy has no daily allowance for {line.grade} in category {category} cities.")
		return Decimal(0)
	line.limits["daily"] = flt(daily)
	trip = line.trip()
	if not trip:
		line.need("Give the trip start and end times (the end after the start).")
		return Decimal(0)
	start, end = trip
	days, total, day = [], Decimal(0), start.date()
	while day <= end.date():
		midnight = datetime.combine(day, datetime.min.time())
		seconds = (min(end, midnight + timedelta(days=1)) - max(start, midnight)).total_seconds()
		hours = Decimal(str(seconds)) / 3600
		share = _day_share(hours)
		meals = _meals(line.data.get("meals"), day)
		cut = min(sum((MEAL_SHARES[m] for m in meals), Decimal(0)), Decimal(1))
		amount = _dec(daily) * share * (1 - cut)
		total += amount
		days.append(
			{
				"date": day.isoformat(),
				"hours": _money(hours),
				"share": float(share),
				"meals": meals,
				"amount": _money(amount),
			}
		)
		day += timedelta(days=1)
	line.limits["days"] = days
	line.limit_text = (
		f"daily allowance {_inr(daily)} a day in category {category} cities, by hours each calendar day "
		"less meals provided"
	)
	return total


def _hotel(line: _Line):
	if _flag(line.data.get("company_booked")):
		line.refused = True
		line.need("The company booked the hotel: hotel expenses cannot be claimed separately.")
		return Decimal(0)
	if not line.has_grade():
		return Decimal(0)
	category = line.category()
	if line.is_local("hotel"):
		return Decimal(0)
	per_night = line.t.hotel.get((line.grade, category))
	if per_night is None:
		line.need(f"The travel policy has no hotel limit for {line.grade} in category {category} cities.")
		return Decimal(0)
	nights = line.data.get("nights")
	if nights in (None, ""):
		trip = line.trip()
		nights = (trip[1].date() - trip[0].date()).days if trip else 0
	nights = _dec(nights)
	line.limits.update(per_night=flt(per_night), nights=flt(nights))
	if nights <= 0:
		line.need("Give the number of nights.")
	line.limit_text = (
		f"hotel limit {_inr(per_night)} a night in category {category} cities × {flt(nights):g} "
		f"night{'s' if nights != 1 else ''}"
	)
	return _dec(per_night) * nights


def _fare(line: _Line):
	mode = next((m for m in MODES if _norm(m) == _norm(line.data.get("mode"))), None)
	travel_class = line.data.get("travel_class")
	if not mode or not _norm(travel_class):
		line.need("Give the travel mode (Air, Rail or Bus) and class.")
		return Decimal(0)
	if not line.has_grade():
		return Decimal(0)
	rows = line.t.fares.get((line.grade, mode), [])
	allowed = [r.travel_class for r in rows]
	row = next((r for r in rows if _norm(r.travel_class) == _norm(travel_class)), None)
	line.limits.update(
		mode=mode,
		allowed_classes=allowed,
		approval_required=bool(row and row.approval_required),
		remarks=(row.remarks if row else "") or "",
	)
	if not row:
		line.need(
			f"{mode} {travel_class.strip()} is not in the {line.grade} entitlement "
			f"(allowed: {', '.join(allowed) or 'none'})."
		)
		return Decimal(0)
	if VANDE_BHARAT in _norm(row.remarks) and VANDE_BHARAT in _norm(line.data.get("train_name")):
		line.need(f"Vande Bharat trains are excluded from the {line.grade} rail entitlement.")
		return Decimal(0)
	if row.approval_required:
		line.need(f"{mode} {row.travel_class} for {line.grade}: approval required.")
	return line.actuals()


ITEMS = {
	"Own Vehicle": ("km", _own_vehicle),
	"Public Transport": ("actuals", _public_transport),
	"Daily Allowance": ("day", _daily_allowance),
	"Hotel": ("night", _hotel),
	"Fare": ("ticket", _fare),
	"Parking & Toll": ("actuals", _parking_toll),
}
assert set(ITEMS) == set(CLAIM_TYPES)


def quote(employee, item, data) -> dict:
	"""Price one travel line. `employee`: Employee name or a mapping with grade / designation; `item`: a
	travel item (Expense Claim Type.custom_travel_item); `data`: the line (see the module docstring)."""
	if item not in ITEMS:
		raise ValueError(f"Not a travel item: {item!r}")
	unit, price = ITEMS[item]
	line = _Line(employee, item, data)
	policy_amount = _money(price(line))
	if not line.refused and line.claimed is not None and line.claimed > policy_amount:
		limit = f" ({line.limit_text})" if line.limit_text else ""
		line.need(f"Claimed {_inr(line.claimed)} is above the policy amount {_inr(policy_amount)}{limit}.")
	return {
		"policy_amount": policy_amount,
		"unit": unit,
		"limits": line.limits,
		"needs_exception": bool(line.reasons) and not line.refused,
		"reasons": line.reasons,
		"refused": line.refused,
	}
