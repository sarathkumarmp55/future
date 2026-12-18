"""Expense Claim travel lines (travel policy FHP001): while `travel_policy_enabled` is on, every line whose
Expense Claim Type has a travel item is priced by the travel engine on save. With the switch off nothing
here changes anything.

On each travel line of an open claim (a draft not yet decided) the server sets
- custom_travel_item (from the Expense Claim Type), custom_city_category,
- custom_policy_amount: the engine's policy amount, 0 when a permission or precondition is missing
  (TR-8, TR-10): no approved Travel Request for an inland trip, a claim filed after the deadline
  (TR-13: from today for a line new in the save or whose date, trip end or amount changed, else from
  the day the claim was first saved), odometer photos that are not Files the employee attached to this
  claim (one photo for both readings counts once), ...,
- custom_needs_exception and custom_policy_reasons: the line goes through the Policy Exception approval
  and why. A line that needs it must carry custom_exception_reason, except a line filed from an older
  app.
These fields are the server's (TR-12): on every save they are restored from the saved line (blank on a new
one) before anything else, so a value the client sends never counts. custom_legacy_travel comes only from
api/v1/expense._create (LEGACY_FLAG on doc.flags).
A hotel the company booked is refused (no exception path). A line from Future Connect 1.0.5 or older
(no travel details: custom_legacy_travel) is never priced or refused: policy amount 0, needs an exception,
HR Head sets the amount.

The sanction rule: a travel line is sanctioned min(claimed, policy amount); once its exception is approved
(custom_exception_approved: the HR Head user, Management, HR Manager or System Manager, never the claim's
own employee) it is sanctioned as claimed. The rule sets the sanctioned amount whenever the line is new or
its claimed amount, policy amount or approval changed, or when the sanctioned amount is above the rule's;
otherwise a lower sanctioned amount set by hand stays. A change to the line's type, any priced input or the
price itself withdraws an approved exception; changing the claim's employee withdraws every approval.
Approving the claim (api, Desk) never overwrites a travel line's sanctioned amount
(kinds.expense.ExpenseKind.decide, the Desk amount handler in public/js/expense_claim_travel.js).

The approval that completes a travel claim's chain (TR-19: its levels include the Policy Exception's HR Head
and Management, future.hr.travel.routing) approves every exception that has a reason: connect.chain.decide
marks that decision (final_approval, a request-local flag no client input reaches) and the save ticks
custom_exception_approved on those lines, so they are sanctioned as claimed. The deciding user must be one
who may approve an exception by hand (may_approve_exception: the HR Head, Management, HR Manager or System
Manager, never one of the claim's applicants) on a claim whose employee has a login (TR-26). When they are
not (the HR Head and Management levels resolved to nobody, so the Reporting Manager decides last), the claim
is still approved, its exceptions stay unapproved at min(claimed, policy) and a comment tells HR why. A line
filed from an older app stays for the HR Head to price.

Advances allocated to the claim may not exceed what is sanctioned: the rest goes back as an HRMS return."""

from contextlib import contextmanager

import frappe
from frappe import _
from frappe.utils import cint, cstr, flt, fmt_money, get_datetime, getdate, nowdate

from future.hr.travel import engine
from future.hr.travel.policy import SETTINGS, enabled
from future.mobile.utils.receipts import ODOMETER_FIELDS

ITEM_FIELD = "custom_travel_item"
APPLICANT_FIELD = "custom_applicant_users"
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
APPROVER_MESSAGE = (
	"Only the HR Head, Management, an HR Manager or a System Manager can approve a policy exception, "
	"and never on their own claim."
)
NO_LOGIN_MESSAGE = "This employee has no login linked; link the user before approving a policy exception."
# The final approval left the exceptions unapproved (TR-26): why, for HR.
FINAL_NOT_APPROVER_NOTE = (
	"Policy exceptions not approved: no HR Head / Management approver on this claim. "
	"HR Head may approve them."
)
FINAL_APPLICANT_NOTE = (
	"Policy exceptions not approved: the final approver is this claim's own applicant. "
	"HR Head may approve them."
)
FINAL_NO_LOGIN_NOTE = (
	"Policy exceptions not approved: this employee has no login linked. HR Head may approve them once it is."
)
# Roles that may approve a policy exception besides the named users (TR-12).
EXCEPTION_ROLES = frozenset({"HR Manager", "System Manager"})
# Set by the server only: restored from the saved line (or reset on a new one) on every save, then
# set again when the server prices the line. The legacy flag comes only from api/v1/expense._create
# (LEGACY_FLAG on doc.flags).
SERVER_FIELDS = {
	"custom_policy_amount": 0,
	"custom_needs_exception": 0,
	"custom_policy_reasons": None,
	"custom_city_category": None,
	LEGACY_FIELD: 0,
}
LEGACY_FLAG = "travel_legacy_lines"
# doc.flags, set only by api/v1/expense._create (TR-35): the claim is inserted before its odometer photos can
# be attached to it, so the exception-reason check waits for the save that adds them, in the same request.
DEFER_REASONS_FLAG = "travel_defer_reasons"
# frappe.flags (request-local, never from the client): {(doctype, name)} of claims whose chain the decision
# being saved completes (final_approval, TR-19).
FINAL_APPROVAL_FLAG = "travel_final_approval"
# What the line's price depends on: a change to any of them withdraws an approved exception.
INPUT_FIELDS = (
	"expense_type",
	ITEM_FIELD,
	"expense_date",
	"amount",
	"custom_vehicle",
	"custom_km",
	"custom_distance_km",
	"custom_city",
	"custom_travel_request",
	"custom_trip_start",
	"custom_trip_end",
	"custom_meal_breakfast",
	"custom_meal_lunch",
	"custom_meal_dinner",
	"custom_nights",
	"custom_fare_mode",
	"custom_fare_class",
	"custom_train_name",
	"custom_odometer_start",
	"custom_odometer_end",
)
PRICED_FIELDS = ("custom_policy_amount", "custom_needs_exception", "custom_policy_reasons")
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


def _director(doc) -> str | None:
	department = doc.get("department") or frappe.db.get_value("Employee", doc.employee, "department")
	return department and frappe.db.get_value("Department", department, "custom_director") or None


def management_user(doc) -> str | None:
	"""Management for this claim: the department's director, else the settings' management user."""
	return _director(doc) or frappe.db.get_single_value(SETTINGS, "travel_management_user") or None


def exception_approvers(doc) -> set[str]:
	"""The users named to approve a travel line's policy exception (TR-12): the settings' HR Head and
	Management (management_user). HR Manager and System Manager may too, by role
	(may_approve_exception); nobody approves an exception on their own claim."""
	return {u for u in (frappe.db.get_single_value(SETTINGS, "travel_hr_head"), management_user(doc)) if u}


def applicant_users(doc) -> set[str]:
	"""Everyone who is the claim's applicant (TR-14, TR-15): every user stored on the claim
	(custom_applicant_users: each employee's login the claim has had), its owner, and the employee's current
	user. Unlinking the Employee's user does not make its holder someone else."""
	users = {*stored_applicants(doc), doc.get("owner")}
	if doc.get("employee"):
		users.add(frappe.db.get_value("Employee", doc.employee, "user_id"))
	return users - {None, ""}


def is_travel_approver(user: str, doc) -> bool:
	"""approvers.guard_decided_claim_items: HR Head, Finance Head and Management are legitimate approvers
	of a claim with travel lines while the policy is on (never the claim's applicant)."""
	if not enabled() or not any(row.get(ITEM_FIELD) for row in doc.get("expenses") or []):
		return False
	if user in applicant_users(doc):
		return False
	finance = frappe.db.get_single_value(SETTINGS, "travel_finance_head")
	return user in exception_approvers(doc) or bool(finance and user == finance)


def may_approve_exception(user: str, doc) -> bool:
	"""TR-12: the HR Head user, Management, HR Manager or System Manager; never the claim's applicant
	(applicant_users, checked first, whatever their roles). Plain HR User may not."""
	if not user or user in applicant_users(doc):
		return False
	if EXCEPTION_ROLES.intersection(frappe.get_roles(user)):
		return True
	return user in exception_approvers(doc)


@contextmanager
def final_approval(doctype: str, name: str):
	"""Within the block, saving claim `name` is the approval that completes its chain (TR-19): its policy
	exceptions with a reason are approved (connect.chain.decide)."""
	key = (doctype, name)
	marked = frappe.flags.get(FINAL_APPROVAL_FLAG) or set()
	added = key not in marked
	marked.add(key)
	frappe.flags[FINAL_APPROVAL_FLAG] = marked
	try:
		yield
	finally:
		if added:
			marked.discard(key)


def _is_final_approval(doc) -> bool:
	return (doc.doctype, doc.name) in (frappe.flags.get(FINAL_APPROVAL_FLAG) or set()) and (
		doc.approval_status == "Approved"
	)


def exceptions_to_approve(doc) -> list:
	"""The travel lines a final approval approves (TR-19): needing an exception, with its reason, not yet
	approved, and not filed from an older app (the HR Head prices those)."""
	return [
		row
		for row in doc.get("expenses") or []
		if row.get(ITEM_FIELD)
		and cint(row.get("custom_needs_exception"))
		and (row.get("custom_exception_reason") or "").strip()
		and not cint(row.get(LEGACY_FIELD))
		and not cint(row.get(APPROVED_FIELD))
	]


# -- odometer photos --------------------------------------------------------------------------------


def own_odometer_photo(doc, url) -> bool:
	"""`url` is a File attached to this claim, uploaded by the claim's employee or by the system
	(Administrator): anything else counts as no photo."""
	if not url or doc.is_new() or not doc.name:
		return False
	owners = frappe.get_all(
		"File",
		filters={"file_url": url, "attached_to_doctype": "Expense Claim", "attached_to_name": doc.name},
		pluck="owner",
	)
	allowed = {frappe.db.get_value("Employee", doc.employee, "user_id"), "Administrator"} - {None}
	return bool(allowed.intersection(owners))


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
	apply the sanction rule, and check exception reasons and advances. Switch off: only the applicant lock
	and the approval field's guard (nothing else changes)."""
	before = None if doc.is_new() else doc.get_doc_before_save()
	_lock_applicant(doc, before)
	if not enabled():
		_guard_approval_while_off(doc, before)
		return
	old = {r.name: r for r in (before.get("expenses") if before else None) or []}
	is_open = doc.docstatus == 0 and (doc.approval_status or "Draft") == "Draft"
	created_on = getdate(before.creation) if before and before.get("creation") else getdate(nowdate())
	# Another employee's claim now: approvals given for the old employee's lines do not carry over,
	# and none may be given in this save (TR-13).
	swapped = bool(before) and before.employee != doc.employee
	final = _is_final_approval(doc) and not swapped and _final_may_approve(doc)
	employee = None
	travel = False
	for row in doc.get("expenses") or []:
		previous = old.get(row.name)
		_restore_server_fields(doc, row, previous)
		if swapped:
			if cint(row.get(APPROVED_FIELD)) and not (previous and cint(previous.get(APPROVED_FIELD))):
				frappe.throw(
					_("Approve a policy exception in a separate save, not while changing the employee.")
				)
			row.set(APPROVED_FIELD, 0)
			previous = _without_approval(previous)
		item = travel_item(row.expense_type)
		if item and not is_open and previous is not None and not previous.get(ITEM_FIELD):
			item = None  # decided before the policy was on: left as it was
		if not item:
			# not a travel line: no policy figures, and no approval (it could not be checked)
			row.set(APPROVED_FIELD, 0)
			if row.get(ITEM_FIELD) or (previous and previous.get(ITEM_FIELD)):
				row.set(ITEM_FIELD, None)
				_store(row, 0, False, [], None)
			continue
		travel = True
		row.set(ITEM_FIELD, item)
		stale = previous is not None and not previous.get(ITEM_FIELD) and cint(previous.get(APPROVED_FIELD))
		if stale and cint(row.get(APPROVED_FIELD)):
			row.set(APPROVED_FIELD, 0)  # a tick stored when the line was not priced: never checked
		if final and row in exceptions_to_approve(doc):
			row.set(APPROVED_FIELD, 1)  # the chain's final approval approves the exception (TR-19)
		_check_exception_approval(doc, row, previous)
		if is_open or previous is None:
			if employee is None:
				employee = frappe.db.get_value(
					"Employee",
					doc.employee,
					["name", "grade", "designation", "custom_regular_traveller", "custom_vehicle_approved"],
					as_dict=True,
				)
			_price(doc, row, item, employee, _claimed_on(row, previous, created_on))
		_withdraw_stale_approval(row, previous)
		if doc.approval_status != "Rejected":  # HRMS zeroes a rejected claim's lines
			_sanction(row, previous)
	if travel and is_open and not doc.flags.get(DEFER_REASONS_FLAG):
		_check_reasons(doc)
	if travel:
		check_advances(doc)


def stored_applicants(doc) -> list[str]:
	"""The users in custom_applicant_users (one a line)."""
	return [u.strip() for u in (doc.get(APPLICANT_FIELD) or "").splitlines() if u.strip()]


def _lock_applicant(doc, before) -> None:
	"""custom_applicant_users is the server's (TR-15): rebuilt on every save from the saved value (never the
	client's), plus the claim's employee's current login when it has one. A claim moved to another
	employee keeps every earlier applicant."""
	if not doc.meta.has_field(APPLICANT_FIELD):
		return
	users = stored_applicants(before) if before is not None else []
	current = doc.get("employee") and frappe.db.get_value("Employee", doc.employee, "user_id")
	if current and current not in users:
		users.append(current)
	doc.set(APPLICANT_FIELD, "\n".join(users) or None)


def _check_linked_login(doc, was, now) -> None:
	"""TR-15: no exception is approved on a claim whose employee has no login: whoever held it could not
	be told apart from an approver."""
	if now and not was and not frappe.db.get_value("Employee", doc.employee, "user_id"):
		frappe.throw(_(NO_LOGIN_MESSAGE))


def _guard_approval_while_off(doc, before) -> None:
	"""With the policy off nothing is priced, so nobody but an exception approver may tick a line's
	approval (it would otherwise wait, unchecked, for the switch)."""
	old = {r.name: r for r in (before.get("expenses") if before else None) or []}
	for row in doc.get("expenses") or []:
		previous = old.get(row.name)
		was = cint(previous.get(APPROVED_FIELD)) if previous else 0
		now = cint(row.get(APPROVED_FIELD))
		if now != was and not may_approve_exception(frappe.session.user, doc):
			frappe.throw(_(APPROVER_MESSAGE))
		_check_linked_login(doc, was, now)


def _without_approval(previous):
	"""The saved line as if its exception had never been approved (an employee swap withdraws it)."""
	if previous is None or not cint(previous.get(APPROVED_FIELD)):
		return previous
	return frappe._dict(previous.as_dict(), **{APPROVED_FIELD: 0})


def _claimed_on(row, previous, created_on):
	"""When the line was claimed (TR-13, TR-14): today for a line new in this save or whose type or any
	priced input changed (INPUT_FIELDS); otherwise the day the claim was first saved."""
	if previous is None or any(_value(previous, f) != _value(row, f) for f in INPUT_FIELDS):
		return getdate(nowdate())
	return created_on


def _restore_server_fields(doc, row, previous) -> None:
	"""The server-owned fields as the server last set them (never the client's values); a new line
	starts blank, flagged legacy only when api/v1/expense._create says so."""
	for field, blank in SERVER_FIELDS.items():
		row.set(field, previous.get(field) if previous is not None else blank)
	if previous is None and row.get("idx") in (doc.flags.get(LEGACY_FLAG) or ()):
		row.set(LEGACY_FIELD, 1)


def _final_may_approve(doc) -> bool:
	"""The final approval under way approves the claim's exceptions (TR-19, TR-26) only when the deciding
	user may approve an exception by hand and the employee has a login. Otherwise the claim is approved
	without them and a comment says why (never a refusal: the claim's own approval stands)."""
	if not exceptions_to_approve(doc):
		return False
	user = frappe.session.user
	if user in applicant_users(doc):
		note = FINAL_APPLICANT_NOTE
	elif not may_approve_exception(user, doc):
		note = FINAL_NOT_APPROVER_NOTE
	elif not frappe.db.get_value("Employee", doc.employee, "user_id"):
		note = FINAL_NO_LOGIN_NOTE
	else:
		return True
	note = _(note)
	# once: the decision saves the claim, then submits it (both saves run this)
	filters = {"reference_doctype": doc.doctype, "reference_name": doc.name, "content": note}
	if not frappe.db.exists("Comment", {**filters, "comment_type": "Comment"}):
		doc.add_comment("Comment", note)
	return False


def _check_exception_approval(doc, row, previous) -> None:
	"""Only the exception approvers (may_approve_exception) set or clear a line's approval, the chain's
	final approval included (TR-26: no bypass)."""
	# an approval counts only as given on a travel line (where this check ran)
	was = cint(previous.get(APPROVED_FIELD)) if previous and previous.get(ITEM_FIELD) else 0
	now = cint(row.get(APPROVED_FIELD))
	if now != was and not may_approve_exception(frappe.session.user, doc):
		frappe.throw(_(APPROVER_MESSAGE))
	_check_linked_login(doc, was, now)


def _value(row, field):
	if field in ("custom_trip_start", "custom_trip_end"):
		return get_datetime(row.get(field)) if row.get(field) else None
	if field == "expense_date":
		return getdate(row.get(field)) if row.get(field) else None
	if field in ("amount", "custom_km", "custom_distance_km", "custom_nights", "custom_policy_amount") or (
		field.startswith("custom_meal_") or field == "custom_needs_exception"
	):
		return flt(row.get(field))
	return cstr(row.get(field)).strip()


def _withdraw_stale_approval(row, previous) -> None:
	"""An approval given before is for what was priced then: a change to the line's type, any priced
	input, or the price itself withdraws it."""
	if not previous or not cint(previous.get(APPROVED_FIELD)) or not cint(row.get(APPROVED_FIELD)):
		return
	if any(_value(previous, f) != _value(row, f) for f in (*INPUT_FIELDS, *PRICED_FIELDS)):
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


def _price(doc, row, item, employee, claimed_on) -> None:
	if cint(row.get(LEGACY_FIELD)):
		_store(row, 0, True, [LEGACY_REASON], None)
		return
	request = approved_travel_request(row.get("custom_travel_request"), doc.employee)
	data = _line_data(doc, row, item, employee, request)
	for field in ODOMETER_FIELDS:
		key = field.removeprefix("custom_")
		if data[key] and not own_odometer_photo(doc, data[key]):
			data[key] = None  # not a photo the employee attached to this claim: missing
	if data["odometer_end"] and data["odometer_end"] == data["odometer_start"]:
		data["odometer_end"] = None  # one photo cannot show both readings
	result = engine.quote(employee, item, data)
	if result["refused"]:
		frappe.throw(
			_("Row {0} ({1}): {2}").format(row.idx, row.expense_type, " ".join(result["reasons"])),
			title=_("Not claimable"),
		)
	_preconditions(doc, row, item, data, employee, request, result, claimed_on)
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


def apply_preconditions(row, item, data, employee, request, result, claimed_on) -> None:
	"""_preconditions for a line not (yet) on a claim: connect.travel.quote prices it as the claim will."""
	_preconditions(None, row, item, data, employee, request, result, claimed_on)


def _preconditions(doc, row, item, data, employee, request, result, claimed_on) -> None:
	"""The claim deadline (from `claimed_on`, _claimed_on: never a date the client sets), and an approved
	Travel Request for an inland trip."""
	deadline = cint(frappe.db.get_single_value(SETTINGS, "travel_claim_deadline_days"))
	if deadline > 0:
		spent = getdate(row.get("custom_trip_end") or row.expense_date or claimed_on)
		late = (claimed_on - spent).days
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
	sanctioned = sum(flt(r.sanctioned_amount) for r in doc.get("expenses") or [])
	# the taxes as HRMS will recompute them on these sanctioned amounts (calculate_taxes runs later)
	sanctioned += sum(
		sanctioned * flt(t.rate) / 100 if flt(t.rate) else flt(t.tax_amount) for t in doc.get("taxes") or []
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
