"""Client input the create endpoints share (expense.create, advance.create): the PD15 request id,
fixed-precision amounts, and inserting a request once per request id (create_once)."""

import re
from collections.abc import Callable
from decimal import Decimal, InvalidOperation

import frappe
from frappe import _
from frappe.utils import flt, get_datetime

from future.mobile.utils.session import run_locked

# The unique custom field (custom_fields.CUSTOM_FIELDS) that makes a create idempotent (PD15).
REQUEST_ID_FIELD = "hr_api_request_id"
# One id per form session, made by the app: 32 lowercase hex characters.
REQUEST_ID_RE = re.compile(r"[0-9a-f]{32}")
# A plain decimal: ASCII digits (the app converts Arabic-Indic ones, PD17), at most one point.
AMOUNT_RE = re.compile(r"[0-9]{1,12}(\.[0-9]{1,9})?")
# A date and time as the app sends it: "YYYY-MM-DD HH:MM[:SS]" (or with "T").
DATETIME_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[ T][0-9]{2}:[0-9]{2}(:[0-9]{2})?")
MAX_NUMBER = 1_000_000


def parse_amount(value, precision: int) -> float:
	"""The client's fixed-precision amount ("12.500") as a number: > 0, and nothing past
	`precision` decimals (frappe would round it away on save)."""
	if isinstance(value, int | float) and not isinstance(value, bool):
		value = str(value)
	if not isinstance(value, str) or not AMOUNT_RE.fullmatch(value.strip()):
		frappe.throw(_("Enter an amount greater than zero."))
	try:
		amount = Decimal(value.strip())
	except InvalidOperation:
		frappe.throw(_("Enter an amount greater than zero."))
	if amount <= 0:
		frappe.throw(_("Enter an amount greater than zero."))
	if amount != amount.quantize(Decimal(1).scaleb(-precision)):
		invalid()  # more significant decimals than the currency has ("12.500" is fine at 2)
	return flt(amount, precision)


def invalid():
	"""Refuse malformed input with one sentence that tells a prober nothing."""
	frappe.throw(_("Invalid request."))


def parse_number(value) -> float | None:
	"""A number the client sends (km, distance, nights): None when not given; refused when it is not a
	number from 0 to MAX_NUMBER."""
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


def parse_text(value, limit: int) -> str:
	"""Text the client sends, trimmed ("" when not given); refused when it is not text or too long."""
	if value is None:
		return ""
	if not isinstance(value, str):
		invalid()
	value = value.strip()
	if len(value) > limit:
		frappe.throw(_("Text is too long."))
	return value


def parse_datetime(value):
	"""A date and time the client sends (DATETIME_RE) as a datetime; None when not given."""
	if value in (None, ""):
		return None
	if not isinstance(value, str) or not DATETIME_RE.fullmatch(value.strip()):
		frappe.throw(_("Invalid date."))
	try:
		return get_datetime(value.strip().replace("T", " "))
	except ValueError:
		frappe.throw(_("Invalid date."))


def create_once(
	employee: str,
	request_id: str,
	existing: Callable[..., dict | None],
	build: Callable[[], object],
	after: Callable[[object], dict],
	savepoint: str,
) -> dict:
	"""Insert the request `build()` makes for `employee`, once per `request_id` (PD15), under the
	employee's lock (run_locked): a retry that arrives while the first attempt is still running
	then finds what it made instead of making a second one. -> after(doc), or what
	`existing(employee, request_id, for_update=...)` answers for a known id.

	`build` makes the document afresh on each call (run_locked may retry); `after` runs once it is
	inserted (receipts, held-back notifications) and makes the answer. A concurrent create with the
	same request id that committed first is caught by the unique index, not by the check before the
	insert: the insert rolls back to `savepoint`, its messages are dropped, and the committed
	request is answered (a locking read, past this transaction's snapshot). The doctypes using this
	have no other unique field, so without a request id the error stands; an id that is another
	employee's is refused as invalid input."""

	def insert(track):
		if request_id:
			found = existing(employee, request_id)  # committed while this request waited
			if found:
				return found
		doc = track(build())
		messages = len(frappe.local.message_log)
		frappe.db.savepoint(savepoint)
		try:
			doc.insert()
		except frappe.UniqueValidationError:
			frappe.db.rollback(save_point=savepoint)
			del frappe.local.message_log[messages:]
			if not request_id:
				raise
			found = existing(employee, request_id, for_update=True)
			if found:
				return found
			invalid()  # another employee's id
		return after(doc)

	return run_locked(employee, insert)
