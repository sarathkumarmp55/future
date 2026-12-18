"""Expense Claim travel lines (travel policy FHP001): while `travel_policy_enabled` is on, every line whose
Expense Claim Type has a travel item is priced by the travel engine on save. With the switch off nothing
here changes anything.

On each travel line of an open claim (a draft not yet decided) the server sets
- custom_travel_item (from the Expense Claim Type), custom_city_category,
- custom_policy_amount: the engine's policy amount, 0 when a permission or precondition is missing
  (TR-8): no approved Travel Request for an inland trip, a claim filed after the deadline, ...,
- custom_needs_exception and custom_policy_reasons: the line goes through the Policy Exception approval
  and why. A line that needs it must carry custom_exception_reason, except a line filed from an older
  app.
A hotel the company booked is refused (no exception path). A line from Future Connect 1.0.5 or older
(no travel details: custom_legacy_travel, set by api/v1/expense) is never priced or refused: policy
amount 0, needs an exception, HR Head sets the amount.

The sanction rule: a travel line is sanctioned min(claimed, policy amount); once its exception is approved
(custom_exception_approved, set by HR Head or Management) it is sanctioned as claimed. The rule sets the
sanctioned amount whenever the line is new or its claimed amount, policy amount or approval changed, or
when the sanctioned amount is above the rule's; otherwise a lower sanctioned amount set by hand stays.
Changing the claimed amount withdraws an approved exception. Approving the claim (api, Desk) never
overwrites a travel line's sanctioned amount (kinds.expense.ExpenseKind.decide, the Desk amount handler
in public/js/expense_claim_travel.js).

Advances allocated to the claim may not exceed what is sanctioned: the rest goes back as an HRMS return."""

import frappe
from frappe import _
from frappe.utils import cint, flt, fmt_money, getdate, nowdate

from future.hr.travel import engine
from future.hr.travel.policy import SETTINGS, enabled

ITEM_FIELD = "custom_travel_item"
LEGACY_FIELD = "custom_legacy_travel"
APPROVED_FIELD = "custom_exception_approved"
# Items of an inland trip: beyond the local distance they need an approved Travel Request.
INLAND_ITEMS = ("Daily Allowance", "Hotel", "Fare")
# Travel Request fields Task 5 adds; read only when the field exists.
TR_MODE_FIELD = "custom_mode"
TR_COMPANY_BOOKED_FIELD = "custom_company_booked_hotel"
OWN_VEHICLE_MODE = "Own Vehicle"
# The keys a Future Connect build that knows the travel policy sends on a travel line; a line with none
# of them comes from an older build (api/v1/expense._create).
TRAVEL_KEYS = frozenset(
	{
		"vehicle",
		"km",
		"distance_km",
		"city",
		"trip_start",
		"trip_end",
		"meals",
		"nights",
		"mode",
		"travel_class",
		"train_name",
		"travel_request",
		"odometer_start",
		"odometer_end",
		"exception_reason",
	}
)
LEGACY_REASON = (
	"Filed from an older app without travel details: HR Head reviews the line and sets the amount."
)
MEAL_FIELDS = {
	"Breakfast": "custom_meal_breakfast",
	"Lunch": "custom_meal_lunch",
	"Dinner": "custom_meal_dinner",
}


# -- what is a travel line ---------------------------------------------------------------------------


def travel_item(expense_type) -> str | None:
	"""The travel item of an Expense Claim Type while the policy is on, else None."""
	if not expense_type or not enabled():
		return None
	return frappe.get_cached_value("Expense Claim Type", expense_type, ITEM_FIELD) or None


def is_travel_line(row) -> bool:
	"""A line the travel policy sanctions (the policy on and the line priced as a travel line)."""
	return bool(row.get(ITEM_FIELD)) and enabled()


def is_legacy_line(item: dict) -> bool:
	"""An app line that carries none of the travel keys (Future Connect 1.0.5 or older)."""
	return not TRAVEL_KEYS.intersection(item)


# -- who approves ------------------------------------------------------------------------------------


def _settings_users(*fields) -> set[str]:
	return {u for u in (frappe.db.get_single_value(SETTINGS, f) for f in fields) if u}


def _director(doc) -> str | None:
	department = doc.get("department") or frappe.db.get_value("Employee", doc.employee, "department")
	return department and frappe.db.get_value("Department", department, "custom_director") or None


def exception_approvers(doc) -> set[str]:
	"""Who may approve a travel line's policy exception: HR Head and Management (the department's
	director, else the settings' management user)."""
	users = _settings_users("travel_hr_head", "travel_management_user")
	director = _director(doc)
	if director:
		users.add(director)
	return users


def is_travel_approver(user: str, doc) -> bool:
	"""approvers.guard_decided_claim_items: HR Head, Finance Head and Management are legitimate approvers
	of a claim with travel lines while the policy is on (never the claim's own employee)."""
	if not enabled() or not any(row.get(ITEM_FIELD) for row in doc.get("expenses") or []):
		return False
	if user == frappe.db.get_value("Employee", doc.employee, "user_id"):
		return False
	return user in exception_approvers(doc) | _settings_users("travel_finance_head")


def _may_approve_exception(doc) -> bool:
	from future.mobile.utils.approvers import _is_privileged, is_hr

	user = frappe.session.user
	if _is_privileged() or is_hr(user):
		return True
	return user in exception_approvers(doc) and user != frappe.db.get_value(
		"Employee", doc.employee, "user_id"
	)


# -- Travel Request ----------------------------------------------------------------------------------


def approved_travel_request(name, employee) -> frappe._dict | None:
	"""The employee's approved (submitted) Travel Request `name`, else None."""
	if not name:
		return None
	meta = frappe.get_meta("Travel Request")
	fields = ["name", "employee", "docstatus"] + [
		f for f in (TR_MODE_FIELD, TR_COMPANY_BOOKED_FIELD) if meta.has_field(f)
	]
	request = frappe.db.get_value("Travel Request", name, fields, as_dict=True)
	if not request or request.employee != employee or request.docstatus != 1:
		return None
	return request


def booked_by_company(request) -> bool:
	"""The Travel Request says the company booked the hotel (Task 5's field)."""
	return bool(request and cint(request.get(TR_COMPANY_BOOKED_FIELD)))


# -- doc events ----------------------------------------------------------------------------------------


def set_onload(doc, method=None):
	"""Expense Claim onload: the Desk form shows and requires the travel fields only while the policy
	is on."""
	if enabled():
		doc.set_onload("travel_policy_enabled", True)


def before_validate(doc, method=None):
	"""Expense Claim before_validate (before HRMS totals the sanctioned amounts): price the travel lines,
	apply the sanction rule, and check exception reasons and advances."""
	if not enabled():
		return
	before = None if doc.is_new() else doc.get_doc_before_save()
	old = {r.name: r for r in (before.get("expenses") if before else None) or []}
	is_open = doc.docstatus == 0 and (doc.approval_status or "Draft") == "Draft"
	employee = None
	travel = False
	for row in doc.get("expenses") or []:
		previous = old.get(row.name)
		item = travel_item(row.expense_type)
		if item and not is_open and previous is not None and not previous.get(ITEM_FIELD):
			item = None  # decided before the policy was on: left as it was
		if not item:
			if row.get(ITEM_FIELD):  # no longer a travel type: no policy figures either
				row.set(ITEM_FIELD, None)
				_store(row, 0, False, [], None)
			continue
		travel = True
		row.set(ITEM_FIELD, item)
		_check_exception_approval(doc, row, previous)
		if is_open or previous is None:
			if employee is None:
				employee = frappe.db.get_value(
					"Employee",
					doc.employee,
					["name", "grade", "designation", "custom_regular_traveller", "custom_vehicle_approved"],
					as_dict=True,
				)
			_price(doc, row, item, employee)
		if doc.approval_status != "Rejected":  # HRMS zeroes a rejected claim's lines
			_sanction(row, previous)
	if travel and is_open:
		_check_reasons(doc)
	if travel:
		check_advances(doc)


def _check_exception_approval(doc, row, previous) -> None:
	"""Only HR Head or Management approve a line's exception; a new claimed amount withdraws it."""
	was = cint(previous.get(APPROVED_FIELD)) if previous else 0
	now = cint(row.get(APPROVED_FIELD))
	if now != was:
		if not _may_approve_exception(doc):
			frappe.throw(_("Only HR Head or Management can approve a policy exception."))
	elif now and previous and flt(previous.amount) != flt(row.amount):
		row.set(APPROVED_FIELD, 0)


def _line_data(doc, row, item, employee, request) -> dict:
	def positive(value):
		return value if flt(value) > 0 else None

	return {
		"amount": row.amount,
		"trip_start": row.get("custom_trip_start"),
		"trip_end": row.get("custom_trip_end"),
		"city": row.get("custom_city"),
		"distance_km": positive(row.get("custom_distance_km")),
		"vehicle": row.get("custom_vehicle"),
		"km": positive(row.get("custom_km")),
		"vehicle_approved": cint(employee.custom_vehicle_approved)
		or bool(request and request.get(TR_MODE_FIELD) == OWN_VEHICLE_MODE),
		"odometer_start": row.get("custom_odometer_start"),
		"odometer_end": row.get("custom_odometer_end"),
		"meals": [meal for meal, field in MEAL_FIELDS.items() if cint(row.get(field))],
		"nights": positive(row.get("custom_nights")),
		"company_booked": booked_by_company(request),
		"mode": row.get("custom_fare_mode"),
		"travel_class": row.get("custom_fare_class"),
		"train_name": row.get("custom_train_name"),
	}


def _price(doc, row, item, employee) -> None:
	if cint(row.get(LEGACY_FIELD)):
		_store(row, 0, True, [LEGACY_REASON], None)
		return
	request = approved_travel_request(row.get("custom_travel_request"), doc.employee)
	data = _line_data(doc, row, item, employee, request)
	result = engine.quote(employee, item, data)
	if result["refused"]:
		frappe.throw(
			_("Row {0} ({1}): {2}").format(row.idx, row.expense_type, " ".join(result["reasons"])),
			title=_("Not claimable"),
		)
	_preconditions(doc, row, item, data, employee, request, result)
	_store(
		row,
		result["policy_amount"],
		result["needs_exception"],
		result["reasons"],
		result["limits"].get("city_category"),
	)


def _store(row, policy_amount, needs_exception, reasons, category) -> None:
	row.custom_policy_amount = flt(policy_amount, 2)
	row.custom_needs_exception = int(bool(needs_exception))
	row.custom_policy_reasons = "\n".join(reasons) or None
	row.custom_city_category = category


def _block(result, reason) -> None:
	"""A missing permission or precondition (TR-8): policy amount 0 until the exception is approved."""
	limits = result["limits"]
	if "amount_if_approved" not in limits:
		limits["amount_if_approved"] = result["policy_amount"]
	result["policy_amount"] = 0.0
	result["needs_exception"] = True
	result["reasons"].append(reason)


def _preconditions(doc, row, item, data, employee, request, result) -> None:
	"""The claim deadline, and an approved Travel Request for an inland trip."""
	deadline = cint(frappe.db.get_single_value(SETTINGS, "travel_claim_deadline_days"))
	if deadline > 0:
		spent = getdate(row.get("custom_trip_end") or row.expense_date or doc.posting_date or nowdate())
		late = (getdate(doc.posting_date or nowdate()) - spent).days
		if late > deadline:
			what = _("trip") if row.get("custom_trip_end") else _("expense")
			_block(
				result,
				_("Claimed {0} days after the {1}: the travel policy allows {2} days.").format(
					late, what, deadline
				),
			)
	if item in INLAND_ITEMS and not cint(employee.custom_regular_traveller) and not request:
		local_km = engine._tables().local_km
		distance = data.get("distance_km")
		if distance is None or flt(distance) > local_km:
			reason = (
				_("The linked Travel Request is not an approved request of this employee.")
				if row.get("custom_travel_request")
				else _("An inland trip (more than {0} km one way) needs an approved Travel Request.").format(
					f"{local_km:g}"
				)
			)
			_block(result, reason + " " + _("Link it on the line, or give the exception reason."))


def _sanction(row, previous) -> None:
	claimed = flt(row.amount)
	cap = claimed if cint(row.get(APPROVED_FIELD)) else min(claimed, flt(row.get("custom_policy_amount")))
	cap = flt(cap, row.precision("sanctioned_amount"))
	changed = previous is None or any(
		flt(previous.get(f)) != flt(row.get(f)) for f in ("amount", "custom_policy_amount", APPROVED_FIELD)
	)
	if changed or row.sanctioned_amount is None or flt(row.sanctioned_amount) > cap:
		row.sanctioned_amount = cap


def _check_reasons(doc) -> None:
	missing = [
		row
		for row in doc.get("expenses") or []
		if row.get(ITEM_FIELD)
		and cint(row.get("custom_needs_exception"))
		and not cint(row.get(LEGACY_FIELD))
		and not (row.get("custom_exception_reason") or "").strip()
	]
	if missing:
		row = missing[0]
		frappe.throw(
			_("Row {0} ({1}) needs a policy exception: {2} Give the exception reason.").format(
				row.idx, row.expense_type, " ".join((row.custom_policy_reasons or "").splitlines())
			),
			title=_("Exception reason required"),
		)


def check_advances(doc) -> None:
	"""Advances allocated to a claim with travel lines may not exceed what is sanctioned (with taxes):
	the policy may sanction less than was advanced, and the rest is returned (HRMS return entry)."""
	if not enabled() or not any(row.get(ITEM_FIELD) for row in doc.get("expenses") or []):
		return
	allocated = sum(flt(a.allocated_amount) for a in doc.get("advances") or [])
	if not allocated:
		return
	sanctioned = sum(flt(r.sanctioned_amount) for r in doc.get("expenses") or []) + flt(
		doc.get("total_taxes_and_charges")
	)
	precision = doc.precision("total_advance_amount") or 2
	if flt(allocated, precision) > flt(sanctioned, precision):
		currency = doc.get("currency") or (
			doc.company and frappe.get_cached_value("Company", doc.company, "default_currency")
		)
		frappe.throw(
			_(
				"The travel policy sanctions {0} on this claim, less than the {1} of advances allocated to it. "
				"Allocate at most {0} and return the rest of the advance."
			).format(fmt_money(sanctioned, precision, currency), fmt_money(allocated, precision, currency)),
			title=_("Advance above the sanctioned amount"),
		)
