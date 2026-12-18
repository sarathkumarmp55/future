"""Travel Request pre-approval (travel policy FHP001, Builder check 4, TR-27..TR-31).

While `travel_policy_enabled` is on, a Travel Request (the HRMS doctype, with the trip fields of
future.hr.travel.fields) is approved by the travel matrix's levels (future.hr.travel.routing: Department
Head, HR Head, and the Finance Head when an advance is asked), run on the DRAFT by the approval chain
(future.mobile.connect.chain: custom_current_approver, level, trail, stored levels; the chain starts it in
before_validate, as it starts an Expense Claim):
- the request's estimate and advance are checked: an advance (custom_advance_amount) is at most the
  estimated cost; an amount asks for an advance (custom_advance_needed);
- once a level has approved, the trip, the estimate and the advance no longer change;
- the decision that completes the levels submits the request (docstatus 1 = approved: what
  claim.approved_travel_request reads) and, with an advance, creates and submits the Employee Advance for
  Accounts to pay (`create_advance`; a draft and a comment for Accounts when no advance account
  resolves). A rejection keeps the draft, marked rejected (custom_rejected), as the chain marks a rejected
  Compensatory Leave Request;
- any other submit (the Desk's Submit, the REST API) is refused: approving is the chain's Approve.
  A request nobody is set to approve (no level resolves) stays outside the chain: an HR Manager or System
  Manager, never its applicant, submits it from the Desk, which is its approval;
- custom_approval_status follows (Pending, Approved, Rejected, Cancelled); custom_city_category comes from
  the To City; custom_employee_advance is set by the server only.

With the policy off a Travel Request is stock HRMS: no chain, no checks, no status, no advance. A request
already routed (a stored level list) is still decided through its levels."""

from contextlib import contextmanager

import frappe
from frappe import _
from frappe.utils import cint, cstr, flt, fmt_money, get_datetime, nowdate

from future.hr.travel import engine
from future.hr.travel.policy import enabled
from future.mobile.connect import chain

DOCTYPE = "Travel Request"
ADVANCE_DOCTYPE = "Employee Advance"
STATUS_FIELD = "custom_approval_status"
ADVANCE_LINK_FIELD = "custom_employee_advance"
ADVANCE_BACK_LINK_FIELD = "custom_travel_request"
ADVANCE_FIELD = "custom_advance_amount"
ADVANCE_NEEDED_FIELD = "custom_advance_needed"
ESTIMATE_FIELD = "custom_estimated_cost"
REJECTED_FIELD = chain.CLR_REJECTED_FIELD
PENDING, APPROVED, REJECTED, CANCELLED = "Pending", "Approved", "Rejected", "Cancelled"
# What the approvers decided on: fixed once a level has approved.
DECIDED_FIELDS = (
	"employee",
	"custom_from_city",
	"custom_to_city",
	"custom_distance_km",
	"custom_mode",
	"custom_travel_class",
	"custom_trip_start",
	"custom_trip_end",
	"custom_company_booked_hotel",
	ESTIMATE_FIELD,
	ADVANCE_NEEDED_FIELD,
	ADVANCE_FIELD,
)
NUMBER_FIELDS = (
	"custom_distance_km",
	"custom_company_booked_hotel",
	ESTIMATE_FIELD,
	ADVANCE_NEEDED_FIELD,
	ADVANCE_FIELD,
)
# Set by the server only: a new request starts without them, a saved one keeps the stored values.
SERVER_FIELDS = (STATUS_FIELD, ADVANCE_LINK_FIELD, "custom_city_category")
# frappe.flags (request-local, never from the client): {(doctype, name)} the decision under way submits.
DECIDING_FLAG = "travel_request_deciding"
SUBMIT_MESSAGE = (
	"Use the Approve button to approve this Travel Request: it is approved level by level, "
	"and the final approval submits it."
)
NOBODY_ROUTES_MESSAGE = (
	"Nobody is set to approve this Travel Request (Future HR Settings > Travel & Reimbursement). "
	"Only an HR Manager can approve it."
)
REJECTED_SUBMIT_MESSAGE = "This Travel Request was rejected and cannot be submitted."
LOCKED_MESSAGE = (
	"This Travel Request has been approved at level {0}: its trip, estimate and advance can no longer "
	"change. Ask the approver to reject it and raise a new request."
)
ADVANCE_CREATED_NOTE = "Employee Advance {0} created and submitted for Accounts to pay."
ADVANCE_DRAFT_NOTE = (
	"Employee Advance {0} was created as a draft: {1} Accounts: set the advance account and submit it."
)
ADVANCE_FAILED_NOTE = (
	"The Employee Advance of {0} for this request could not be created: {1} "
	"Accounts: create it by hand (Employee Advance, Travel Request set to this request)."
)
NO_ACCOUNT_REASON = "no advance account is set on the employee or as the company's default."
HR_SUBMIT_ROLES = frozenset({"HR Manager", "System Manager"})
UNROUTED_DECIDE_MESSAGE = (
	"This Travel Request is not on approval levels: only an HR Manager can decide it, "
	"while the travel policy is on."
)
SAVEPOINT = "travel_request_advance"
# frappe.flags (request-local, never from the client): create_advance is creating / re-linking an advance.
ADVANCE_FLOW_FLAG = "travel_request_advance_flow"
# Who may link an Employee Advance to a Travel Request, or change a linked advance's amount, by hand.
ADVANCE_LINK_ROLES = frozenset({"HR Manager", "Accounts Manager", "System Manager"})
LINK_REFUSED = "Only HR or Accounts can link an Employee Advance to a Travel Request."
AMOUNT_REFUSED = (
	"The amount of an advance for a Travel Request comes from the approved request. "
	"Only HR or Accounts can change it."
)
LINK_NOT_APPROVED = (
	"Travel Request {0} is not approved: an advance can only be linked to an approved request."
)
LINK_OTHER_EMPLOYEE = "Travel Request {0} belongs to another employee."
LINK_ABOVE_REQUEST = "The advance ({0}) is more than the advance approved on Travel Request {1} ({2})."
AMENDED_NOTE = (
	"Employee Advance {0} of the amended request {1} is still open: it now belongs to this request, and no "
	"second advance was created. Accounts: check it against this request's advance of {2}."
)
AMENDED_KEPT_NOTE = (
	"Employee Advance {0} of the amended request {1} is still open, so no second advance was created. "
	"Accounts: settle or cancel it, then create this request's advance of {2} by hand."
)


def is_routed(doc) -> bool:
	"""The policy governs this request: switched on, or already on the chain (a stored list)."""
	return enabled() or chain.level_of(doc, DOCTYPE) > 0


@contextmanager
def deciding(name: str):
	"""Within the block, submitting request `name` is its approval (decide)."""
	key = (DOCTYPE, name)
	marked = frappe.flags.get(DECIDING_FLAG) or set()
	added = key not in marked
	marked.add(key)
	frappe.flags[DECIDING_FLAG] = marked
	try:
		yield
	finally:
		if added:
			marked.discard(key)


def _is_deciding(doc) -> bool:
	return (doc.doctype, doc.name) in (frappe.flags.get(DECIDING_FLAG) or set())


# -- doc events --------------------------------------------------------------------------------------


def set_onload(doc, method=None):
	"""Travel Request onload: the Desk form shows the trip and approval sections while the policy is on."""
	if enabled():
		doc.set_onload("travel_policy_enabled", True)


@frappe.whitelist(methods=["GET"])
def policy_enabled() -> bool:
	"""The Desk form of a new Travel Request (no onload yet): show the travel sections."""
	return enabled()


def guard_employee(doc, method=None):
	"""Travel Request before_validate: the request's employee is fixed once it exists
	(approvers.guard_request_employee), only where the policy governs it (is_routed): a stock request
	stays stock."""
	if is_routed(doc):
		from future.mobile.utils.approvers import guard_request_employee

		guard_request_employee(doc, method)


def before_validate(doc, method=None):
	"""Travel Request before_validate, before the chain starts it: the server's fields as the server last
	set them (a new request's are blank: chain.start routes it), then, where the policy governs the request
	(switched on, or already routed: TR-33), the estimate, advance, dates and the lock."""
	before = None if doc.is_new() else doc.get_doc_before_save()
	routed = before is not None and cint(before.get(chain.LEVEL_FIELD)) > 0
	_restore_server_fields(doc, before)
	if not (enabled() or routed):
		return
	_check_advance(doc)
	_check_dates(doc)
	doc.set("custom_city_category", engine.city_category(doc.get("custom_to_city")))
	_check_locked(doc, before)


def validate(doc, method=None):
	"""Travel Request validate, after chain.start: the approval status follows the request."""
	if not is_routed(doc) and not doc.get(STATUS_FIELD):
		return
	doc.set(STATUS_FIELD, status_of(doc))


def status_of(doc) -> str:
	if cint(doc.docstatus) == 2:
		return CANCELLED
	if cint(doc.docstatus) == 1:
		return APPROVED
	if cint(doc.get(REJECTED_FIELD)):
		return REJECTED
	return PENDING


def before_submit(doc, method=None):
	"""TR-27: approving is the chain's. A rejected request is never submitted. With the policy on (or on a
	routed request) a submit that is not the final decision (decide) is refused; a request nobody is set
	to approve (outside the chain) is submitted by an HR Manager / System Manager, never its applicant."""
	if cint(doc.get(REJECTED_FIELD)):
		frappe.throw(_(REJECTED_SUBMIT_MESSAGE))
	if _is_deciding(doc) or not is_routed(doc):
		return
	if chain.level_of(doc, DOCTYPE) > 0:
		frappe.throw(_(SUBMIT_MESSAGE))
	user = frappe.session.user
	from future.hr.travel import claim

	if user in claim.applicant_users(doc) or not HR_SUBMIT_ROLES.intersection(frappe.get_roles(user)):
		frappe.throw(_(NOBODY_ROUTES_MESSAGE))


def on_submit(doc, method=None):
	"""The approval: with an advance, its Employee Advance (create_advance). Only where the policy governs
	the request (TR-33): routed by its levels, or switched on (the HR Manager's submit of a request nobody
	routes, before_submit). Never on a stock submit with the policy off."""
	if is_routed(doc):
		doc.db_set(STATUS_FIELD, APPROVED, update_modified=False)
		create_advance(doc)


def on_cancel(doc, method=None):
	if doc.get(STATUS_FIELD):
		doc.db_set(STATUS_FIELD, CANCELLED, update_modified=False)


def _restore_server_fields(doc, before) -> None:
	for field in SERVER_FIELDS:
		doc.set(field, before.get(field) if before is not None else None)
	if before is None:
		# a new request: the chain routes it (chain.start), nothing the client sent counts
		for field in (chain.CURRENT_APPROVER_FIELD, chain.TRAIL_FIELD, chain.LEVELS_FIELD):
			doc.set(field, None)
		doc.set(chain.LEVEL_FIELD, 0)
		doc.set(REJECTED_FIELD, 0)


def _money(doc, value) -> str:
	currency = doc.get("company") and frappe.get_cached_value("Company", doc.company, "default_currency")
	return fmt_money(flt(value, 2), 2, currency)


def _check_advance(doc) -> None:
	amount, estimate = flt(doc.get(ADVANCE_FIELD), 2), flt(doc.get(ESTIMATE_FIELD), 2)
	if amount < 0 or estimate < 0:
		frappe.throw(_("The estimated cost and the advance cannot be negative."))
	if amount > 0:
		doc.set(ADVANCE_NEEDED_FIELD, 1)
	elif cint(doc.get(ADVANCE_NEEDED_FIELD)):
		frappe.throw(_("Enter the advance amount you need, or untick Advance Needed."))
	if amount > estimate:
		frappe.throw(
			_("The advance ({0}) cannot be more than the estimated cost ({1}).").format(
				_money(doc, amount), _money(doc, estimate)
			),
			title=_("Advance above the estimate"),
		)


def _check_dates(doc) -> None:
	start, end = doc.get("custom_trip_start"), doc.get("custom_trip_end")
	if start and end and get_datetime(end) < get_datetime(start):
		frappe.throw(_("The trip cannot end before it starts."))


def _check_locked(doc, before) -> None:
	"""After the first decision, what the approvers decided on stays (outside the chain's own saves)."""
	if before is None or chain.is_deciding(doc) or _is_deciding(doc):
		return
	trail = chain.trail_of(before)
	if not trail:
		return
	if any(_value(f, doc.get(f)) != _value(f, before.get(f)) for f in DECIDED_FIELDS):
		level = max((cint(t.get("level")) for t in trail if isinstance(t, dict)), default=1)
		frappe.throw(_(LOCKED_MESSAGE).format(level))


def _value(field: str, value):
	if field in ("custom_trip_start", "custom_trip_end"):
		return get_datetime(value) if value else None
	if field in NUMBER_FIELDS:
		return flt(value, 2)
	return cstr(value).strip() or None


# -- deciding ----------------------------------------------------------------------------------------


def decide(name: str, decision: str, reason: str = "") -> None:
	"""The final decision (connect.chain.decide, through the `travel` kind): "approve" submits the request
	(its approval), "reject" marks the draft rejected. The chain's checks (current approver or on their
	behalf, never the applicant, open, reason) have run; the submit runs as the system, the chain being
	its authorisation (an approver holds no role on Travel Request)."""
	doc = frappe.get_doc(DOCTYPE, name)
	if chain.level_of(doc, DOCTYPE) <= 0 and not may_decide_unrouted(frappe.session.user, doc):
		frappe.throw(_(UNROUTED_DECIDE_MESSAGE), frappe.PermissionError)
	if decision == "approve":
		with deciding(name):
			doc.flags.ignore_permissions = True
			doc.submit()
		if reason:
			doc.add_comment("Info", reason)
		_notify(doc, APPROVED)
		return
	doc.db_set({REJECTED_FIELD: 1, STATUS_FIELD: REJECTED})
	doc.add_comment("Info", chain.REJECTED_COMMENT)
	if reason:
		doc.add_comment("Comment", reason)
	_notify(doc, REJECTED)


def may_decide_unrouted(user: str, doc) -> bool:
	"""TR-33: a request outside the chain is decided (app or Desk) only while the policy is on, by an HR
	Manager / System Manager who is not its applicant. With the policy off it is stock HRMS: nobody
	decides it through Future Connect."""
	from future.hr.travel import claim

	return (
		enabled()
		and bool(user)
		and user not in claim.applicant_users(doc)
		and bool(HR_SUBMIT_ROLES.intersection(frappe.get_roles(user)))
	)


def _notify(doc, status: str) -> None:
	from future.mobile.kinds.attendance import notify_decision

	notify_decision(doc, status)


# -- the advance (TR-29) -----------------------------------------------------------------------------


def create_advance(doc) -> str | None:
	"""The approved request's Employee Advance, created and submitted as the system (the approver may hold
	no Accounts role); a draft with a comment for Accounts when no advance account resolves or the submit
	is refused. Never two for one request. Returns its name (None without an advance)."""
	amount = flt(doc.get(ADVANCE_FIELD), 2)
	if amount <= 0 or not frappe.get_meta(ADVANCE_DOCTYPE).has_field(ADVANCE_BACK_LINK_FIELD):
		return None
	# Adopted only from the server's own link (custom_employee_advance, set by this flow): never an advance
	# found by its back-link, which an employee can set on an advance of their own (TR-48).
	existing = _open_advance(doc.get(ADVANCE_LINK_FIELD))
	if existing:
		return existing
	amended = _amended_chain_advance(doc)
	if amended:
		return _take_over(doc, *amended, amount)

	employee = frappe.db.get_value(
		"Employee", doc.employee, ["company", "salary_currency", "employee_advance_account"], as_dict=True
	)
	company = doc.get("company") or employee.company
	company_currency = frappe.get_cached_value("Company", company, "default_currency")
	currency = employee.salary_currency or company_currency
	advance = frappe.get_doc(
		{
			"doctype": ADVANCE_DOCTYPE,
			"employee": doc.employee,
			"company": company,
			"posting_date": nowdate(),
			"purpose": _("Travel: {0}").format(doc.name),
			"advance_amount": amount,
			"currency": currency,
			"advance_account": _advance_account(employee, company, currency),
			ADVANCE_BACK_LINK_FIELD: doc.name,
		}
	)
	if advance.meta.has_field("exchange_rate"):
		advance.exchange_rate = 1
	frappe.db.savepoint(SAVEPOINT)
	try:
		advance.flags.ignore_permissions = True
		with advance_flow():
			advance.insert()
	except frappe.ValidationError as e:
		# not even a draft (a closed employee, a refused field ...): the approval stands, Accounts are told
		frappe.db.rollback(save_point=SAVEPOINT)
		frappe.clear_last_message()
		doc.add_comment("Comment", _(ADVANCE_FAILED_NOTE).format(fmt_money(amount, 2, currency), _reason(e)))
		return None
	doc.db_set(ADVANCE_LINK_FIELD, advance.name, update_modified=False)
	reason = None if advance.advance_account else _(NO_ACCOUNT_REASON)
	if reason is None:
		frappe.db.savepoint(SAVEPOINT)
		try:
			advance.flags.ignore_permissions = True
			with advance_flow():
				advance.submit()
		except frappe.ValidationError as e:
			frappe.db.rollback(save_point=SAVEPOINT)
			frappe.clear_last_message()
			reason = _reason(e)
	if reason is None:
		doc.add_comment("Info", _(ADVANCE_CREATED_NOTE).format(advance.name))
	else:
		note = _(ADVANCE_DRAFT_NOTE).format(advance.name, reason)
		doc.add_comment("Comment", note)
		frappe.get_doc(ADVANCE_DOCTYPE, advance.name).add_comment("Comment", note)
	return advance.name


@contextmanager
def advance_flow():
	"""Within the block the Employee Advance saves are create_advance's own (guard_employee_advance)."""
	was = frappe.flags.get(ADVANCE_FLOW_FLAG)
	frappe.flags[ADVANCE_FLOW_FLAG] = True
	try:
		yield
	finally:
		frappe.flags[ADVANCE_FLOW_FLAG] = was


def _open_advance(name) -> str | None:
	"""`name` when it is an Employee Advance that is not cancelled."""
	if not name:
		return None
	docstatus = frappe.db.get_value(ADVANCE_DOCTYPE, name, "docstatus")
	return name if docstatus is not None and cint(docstatus) < 2 else None


def _amended_chain_advance(doc) -> tuple[str, str] | None:
	"""(advance, request) of an open advance the server linked to a request this one amends (at any depth)."""
	seen = {doc.name}
	name = doc.get("amended_from")
	while name and name not in seen:
		seen.add(name)
		row = frappe.db.get_value(DOCTYPE, name, [ADVANCE_LINK_FIELD, "amended_from"], as_dict=True)
		if not row:
			return None
		advance = _open_advance(row.get(ADVANCE_LINK_FIELD))
		if advance:
			return advance, name
		name = row.amended_from
	return None


def _take_over(doc, advance: str, old_request: str, amount: float) -> str:
	"""The amended request's open advance becomes this request's (no second advance, TR-48), when it is the
	same employee's and within this request's advance; otherwise it stays where it is. Either way a comment
	tells Accounts."""
	row = frappe.db.get_value(
		ADVANCE_DOCTYPE, advance, ["employee", "advance_amount", "currency"], as_dict=True
	)
	money = fmt_money(amount, 2, row.currency)
	if row.employee == doc.employee and flt(row.advance_amount, 2) <= amount:
		frappe.db.set_value(
			ADVANCE_DOCTYPE, advance, ADVANCE_BACK_LINK_FIELD, doc.name, update_modified=False
		)
		doc.db_set(ADVANCE_LINK_FIELD, advance, update_modified=False)
		note = _(AMENDED_NOTE).format(advance, old_request, money)
	else:
		note = _(AMENDED_KEPT_NOTE).format(advance, old_request, money)
	doc.add_comment("Comment", note)
	frappe.get_doc(ADVANCE_DOCTYPE, advance).add_comment("Comment", note)
	return advance


def guard_employee_advance(doc, method=None):
	"""Employee Advance validate (TR-48). An employee may raise advances of their own, but only create_advance
	(ADVANCE_FLOW_FLAG) or HR Manager / Accounts Manager / System Manager links one to a Travel Request
	(custom_travel_request) or changes it, and only HR or Accounts change a linked advance's amount. A linked
	advance belongs to an approved (submitted) request of the same employee and is at most the request's
	approved advance."""
	if not doc.meta.has_field(ADVANCE_BACK_LINK_FIELD):
		return
	from future.mobile.utils.approvers import SYSTEM_FLAGS

	if any(frappe.flags.get(flag) for flag in SYSTEM_FLAGS):
		return
	before = None if doc.is_new() else doc.get_doc_before_save()
	link = doc.get(ADVANCE_BACK_LINK_FIELD) or None
	old_link = (before.get(ADVANCE_BACK_LINK_FIELD) or None) if before is not None else None
	privileged = bool(frappe.flags.get(ADVANCE_FLOW_FLAG)) or bool(
		ADVANCE_LINK_ROLES.intersection(frappe.get_roles(frappe.session.user))
	)
	if link != old_link and not privileged:
		frappe.throw(_(LINK_REFUSED), frappe.PermissionError)
	if not link:
		return
	if (
		not privileged
		and before is not None
		and flt(doc.advance_amount, 2) != flt(before.get("advance_amount"), 2)
	):
		frappe.throw(_(AMOUNT_REFUSED), frappe.PermissionError)
	request = frappe.db.get_value(DOCTYPE, link, ["docstatus", "employee", ADVANCE_FIELD], as_dict=True)
	if not request or cint(request.docstatus) != 1:
		frappe.throw(_(LINK_NOT_APPROVED).format(link))
	if request.employee != doc.employee:
		frappe.throw(_(LINK_OTHER_EMPLOYEE).format(link))
	if flt(doc.advance_amount, 2) > flt(request.get(ADVANCE_FIELD), 2):
		frappe.throw(
			_(LINK_ABOVE_REQUEST).format(
				fmt_money(doc.advance_amount, 2, doc.currency),
				link,
				fmt_money(request.get(ADVANCE_FIELD), 2, doc.currency),
			)
		)


def _reason(error) -> str:
	return frappe.utils.strip_html(str(error)).strip() or _("it was refused.")


def _advance_account(employee, company: str, currency: str) -> str | None:
	"""The employee's advance account, else the company's default when it is in the advance's currency."""
	for account in (employee.employee_advance_account, _company_default(company)):
		if account and frappe.db.get_value("Account", account, "account_currency") in (None, "", currency):
			return account
	return None


def _company_default(company: str) -> str | None:
	return frappe.db.get_value("Company", company, "default_employee_advance_account")
