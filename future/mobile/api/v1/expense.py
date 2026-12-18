"""Expense Claims of the session employee (Plan 4): what can be claimed, creating a claim with its
receipt photos in one request, and reading a receipt back. The list, detail, timeline and withdraw
are the `requests` endpoints, kind "expense".

PD1, one request: the claim and every receipt are stored together or not at all. Every receipt is
checked and re-encoded (utils.receipts) before anything is written; then the claim is inserted, then
each receipt as a private File attached to it. If anything fails after that, the request rolls back,
and frappe's File.on_rollback deletes the files it already wrote to disk.

PD15, idempotent: a create carries the app's request id (one per form session, reused on every
retry). A known id answers with the claim it made (`duplicate: true`) and writes nothing.

Nothing the client sends decides who the claim is for, whom it goes to, which company, accounts or
cost center it books to, or what is sanctioned: the employee is the session's, the approver is
default_expense_approver's, the rest comes from the Employee and the Company.

Travel policy (switch on, TR-35): a travel line (its Expense Claim Type has a travel item) may carry the
travel keys (claim.TRAVEL_KEYS: vehicle, km, distance_km, city, trip_start, trip_end, meals, nights, mode,
travel_class, train_name, travel_request, exception_reason), copied onto its Expense Claim Detail row
for the travel engine to price (future.hr.travel.claim); a travel line with none of them comes from an
older build and is flagged, never refused. Its odometer photos come as file parts named
`odometer_start_<i>` / `odometer_end_<i>`, i = the line's position in `items` counted from 0: checked
like a receipt before anything is written, but kept as taken (GPS) and not counted as receipts
(utils.receipts.check_odometer_photo). The claim is inserted, the photos attached to it
(attach_odometer_photo) and set on their lines, and the claim saved again, in the one request: any
failure leaves nothing. A claim with travel lines needs no expense approver of the employee's own: the
travel matrix routes it (TR-25). With the switch off, the travel keys and odometer parts are ignored, as
before."""

import json
import re

import erpnext
import frappe
from frappe import _
from frappe.utils import get_datetime, getdate, nowdate

from future.hr.travel.claim import DEFER_REASONS_FLAG, MEAL_FIELDS, is_legacy_line, travel_item
from future.hr.travel.claim import ITEM_FIELD as TRAVEL_ITEM
from future.hr.travel.claim import LEGACY_FIELD as LEGACY_TRAVEL
from future.hr.travel.claim import LEGACY_FLAG as LEGACY_LINES
from future.hr.travel.engine import MODES, VEHICLES, _pick
from future.hr.travel.policy import enabled as travel_enabled
from future.mobile.kinds import get_kind
from future.mobile.kinds.base import user_ref
from future.mobile.kinds.expense import company_money, plain
from future.mobile.connect.chain import first_approver
from future.mobile.utils.approvers import can_decide_expense, default_expense_approver
from future.mobile.utils.dates import parse_date
from future.mobile.utils.receipts import (
	MAX_ITEMS,
	MAX_RECEIPT_BYTES,
	MAX_RECEIPTS,
	attach_odometer_photo,
	check_odometer_photo,
	claim_receipts,
	normalise_receipt,
	sniff,
)
from future.mobile.utils.request_input import (
	REQUEST_ID_FIELD,
	REQUEST_ID_RE,
	create_once,
	invalid,
	parse_amount,
)
from future.mobile.utils.session import get_session_employee

DOCTYPE = "Expense Claim"
DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
MAX_DESCRIPTION_LENGTH = 500
MAX_REMARK_LENGTH = 1000
RECEIPT_FOLDER = "Home/Attachments"
DUPLICATE_SAVEPOINT = "hr_api_expense_create"
# Travel lines (TR-35): an odometer photo's file part, "odometer_start_0" (the line's position in items).
ODOMETER_PART_RE = re.compile(r"odometer_(start|end)_([0-9]{1,2})")
DATETIME_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[ T][0-9]{2}:[0-9]{2}(:[0-9]{2})?")
MAX_TRAVEL_TEXT_LENGTH = 140
MAX_TRAVEL_NUMBER = 1_000_000
# travel key -> Expense Claim Detail field
TRAVEL_TEXT_FIELDS = {
	"city": "custom_city",
	"travel_class": "custom_fare_class",
	"train_name": "custom_train_name",
}
TRAVEL_NUMBER_FIELDS = {"km": "custom_km", "distance_km": "custom_distance_km"}
TRAVEL_DATETIME_FIELDS = {"trip_start": "custom_trip_start", "trip_end": "custom_trip_end"}
NO_APPROVER = "No expense approver is set for you. Contact HR."


@frappe.whitelist(methods=["GET"])
def options() -> dict:
	"""What the claim form needs: {"currency", "precision", "types": [{name, description}],
	"approver": {user, full_name} | None, "limits": {max_items, max_receipts, max_receipt_bytes},
	"unavailable": the PD8 sentence | None}. The types are those with an account for the employee's
	company (HRMS refuses any other on save)."""
	employee = get_session_employee()
	company = frappe.db.get_value("Employee", employee, "company")
	currency, precision = company_money(company)
	types = frappe.get_all(
		"Expense Claim Type",
		filters={"name": ("in", sorted(configured_types(company)) or [""])},
		fields=["name", "description"],
		order_by="name asc",
	)
	return {
		"currency": currency,
		"precision": precision,
		"types": [{"name": t.name, "description": plain(t.description)} for t in types],
		"approver": user_ref(first_approver(employee) or default_expense_approver(employee)),
		"limits": {
			"max_items": MAX_ITEMS,
			"max_receipts": MAX_RECEIPTS,
			"max_receipt_bytes": MAX_RECEIPT_BYTES,
		},
		"unavailable": unavailable(company),
	}


@frappe.whitelist(methods=["POST"])
def create(items: str, remark: str = "", request_id: str = "") -> dict:
	"""Create an Open claim for the session employee from a multipart POST: `items` (JSON
	[{expense_type, expense_date "YYYY-MM-DD", amount "12.500", description}]), `remark`,
	`request_id` (PD15) and up to MAX_RECEIPTS file parts named `receipts`.
	-> {"name", "status", "receipts": how many were stored, "duplicate": bool}.

	Werkzeug has already parsed and spooled the body (the request-size limit is frappe's
	max_content_length / site config `max_file_size`); each part is then read only up to one byte
	past MAX_RECEIPT_BYTES, which bounds memory, and a larger one is refused. Other form fields are ignored (frappe passes only the named arguments)."""
	employee = get_session_employee()
	parts = frappe.request.files.getlist("receipts") if frappe.request and frappe.request.files else []
	# More parts than allowed are refused (by _create) without reading any of them.
	if len(parts) > MAX_RECEIPTS:
		receipts = [b""] * len(parts)
	else:
		receipts = [part.stream.read(MAX_RECEIPT_BYTES + 1) for part in parts]
	# frappe's File.validate copies a `file_size` form field over the size it measured.
	frappe.form_dict.pop("file_size", None)
	try:
		parsed = json.loads(items) if isinstance(items, str) else items
	except ValueError:
		parsed = None
	if not isinstance(parsed, list):
		invalid()
	if travel_enabled():
		return _create(employee, parsed, remark, request_id, receipts, _odometer_parts())
	return _create(employee, parsed, remark, request_id, receipts)


def _odometer_parts() -> dict[tuple[int, str], bytes]:
	"""{(line position, "start" | "end"): bytes} of the request's odometer file parts (TR-35), each read
	up to one byte past MAX_RECEIPT_BYTES. One part per name; at most two per allowed line."""
	files = frappe.request.files if frappe.request and frappe.request.files else None
	if not files:
		return {}
	names = [(name, ODOMETER_PART_RE.fullmatch(name)) for name in files]
	names = [(name, match) for name, match in names if match]
	if len(names) > 2 * MAX_ITEMS:
		invalid()
	parts = {}
	for name, match in names:
		found = files.getlist(name)
		if len(found) != 1:
			invalid()
		parts[(int(match[2]), match[1])] = found[0].stream.read(MAX_RECEIPT_BYTES + 1)
	return parts


def _create(
	employee: str,
	items: list[dict],
	remark: str,
	request_id: str,
	receipts: list[bytes],
	odometers: dict[tuple[int, str], bytes] | None = None,
) -> dict:
	"""The body of `create` (see the module docstring for the order of the checks). `odometers`: the
	odometer photos of travel lines, {(position in items, "start" | "end"): bytes}."""
	request_id = (request_id or "").strip() if isinstance(request_id, str) else invalid()
	if request_id and not REQUEST_ID_RE.fullmatch(request_id):
		invalid()
	if request_id:
		existing = _existing(employee, request_id)
		if existing:
			return existing

	company = frappe.db.get_value("Employee", employee, "company")
	sentence = unavailable(company)
	if sentence:
		frappe.throw(sentence)
	precision = company_money(company)[1]
	rows = _validate_items(employee, company, items, precision)
	remark = (remark or "").strip() if isinstance(remark, str) else invalid()
	if len(remark) > MAX_REMARK_LENGTH:
		frappe.throw(_("Remark is too long."))
	if len(receipts) > MAX_RECEIPTS:
		frappe.throw(_("A claim can have at most {0} receipts.").format(MAX_RECEIPTS))
	files = [normalise_receipt(raw, n) for n, raw in enumerate(receipts, 1)]
	photos = _odometer_photos(rows, odometers or {})
	# An employee with an approval chain goes to its level 1 (connect.chain.start sets it too).
	approver = first_approver(employee) or default_expense_approver(employee)
	# A claim with travel lines (policy on) is routed by the travel matrix instead (TR-25): its approver
	# comes from its own levels (connect.chain.start), checked once it is inserted.
	travel = any(row.get(TRAVEL_ITEM) for row in rows)
	if not approver and not travel:
		frappe.throw(_(NO_APPROVER))

	cost_center = erpnext.get_default_cost_center(company)
	values = {
		"doctype": DOCTYPE,
		"employee": employee,
		"company": company,
		"posting_date": nowdate(),
		"expense_approver": approver,
		"approval_status": "Draft",
		"payable_account": frappe.get_cached_value(
			"Company", company, "default_expense_claim_payable_account"
		),
		"cost_center": cost_center,
		"remark": remark,
		"expenses": [_expense_row(row, cost_center) for row in rows],
		REQUEST_ID_FIELD: request_id or None,
	}

	def build():
		doc = frappe.get_doc(dict(values))
		# Lines from a build without travel details: only this path may flag them (claim.LEGACY_FLAG).
		doc.flags[LEGACY_LINES] = {row.idx for row in doc.expenses if row.get(LEGACY_TRAVEL)}
		# HRMS tells the approver from after_insert, as a push that no rollback recalls: held back
		# until the receipts are stored too.
		doc.notify_approver = _held_back
		if photos:
			doc.flags[DEFER_REASONS_FLAG] = True  # checked by the save that adds the photos
		return doc

	def after(doc):
		if not doc.expense_approver:
			frappe.throw(_(NO_APPROVER))  # nobody on the travel levels either
		for file_name, content in files:
			_attach(doc.name, file_name, content)
		if photos:
			_attach_odometers(doc, photos)
		del doc.notify_approver
		doc.notify_approver()
		return {
			"name": doc.name,
			"status": get_kind("expense").status(doc),
			"receipts": len(files),
			"duplicate": False,
		}

	return create_once(employee, request_id, _existing, build, after, DUPLICATE_SAVEPOINT)


def _expense_row(row: dict, cost_center: str) -> dict:
	"""A claim row sanctioned in full, as today; a travel line (travel policy on) is sanctioned by the
	policy instead (future.hr.travel.claim)."""
	if row.get(TRAVEL_ITEM):
		return dict(row, cost_center=cost_center)
	return dict(row, cost_center=cost_center, sanctioned_amount=row["amount"])


def _odometer_photos(rows: list[dict], odometers: dict[tuple[int, str], bytes]) -> list[tuple]:
	"""[(position, "start" | "end", file name, bytes)] of the odometer photos, each checked
	(check_odometer_photo) before anything is written. Only a travel line takes one."""
	photos = []
	for (position, which), raw in sorted(odometers.items()):
		if position >= len(rows):
			invalid()
		if not rows[position].get(TRAVEL_ITEM):
			frappe.throw(
				_("Line {0} is not a travel expense: it takes no odometer photo.").format(position + 1)
			)
		file_name, content = check_odometer_photo(raw, position + 1, which)
		photos.append((position, which, file_name, content))
	return photos


def _attach_odometers(doc, photos: list[tuple]) -> None:
	"""Attach each odometer photo to the inserted claim as taken (GPS kept), set its line's field to the
	File, and save the claim again: the save prices the lines with their photos and checks the exception
	reasons the insert left for it (claim.DEFER_REASONS_FLAG)."""
	for position, which, file_name, content in photos:
		url = attach_odometer_photo(doc.name, file_name, content)
		doc.expenses[position].set(f"custom_odometer_{which}", url)
	doc.flags.pop(DEFER_REASONS_FLAG, None)
	doc.save()


def _held_back() -> None:
	"""Stands in for HRMS's notify_approver while the claim's receipts are stored."""


def _attach(claim: str, file_name: str, content: bytes) -> None:
	"""One receipt as a private File of `claim`, with the caller's own permissions.

	On disk it gets a unique, unguessable name (receipt-1-<16 random chars>.jpg): frappe picks the
	disk name by checking whether a path exists and then writing it, so with the same name for every
	claim two concurrent creates could write the same path, leaving a File that shows a colleague's
	image and a rollback that deletes a committed claim's file. The File's `file_name` is then set
	back to the receipt's own name (receipt-1.jpg), which detail and download show."""
	stem, extension = file_name.rsplit(".", 1)
	file = frappe.get_doc(
		{
			"doctype": "File",
			"file_name": f"{stem}-{frappe.generate_hash(length=16)}.{extension}",
			"attached_to_doctype": DOCTYPE,
			"attached_to_name": claim,
			"folder": RECEIPT_FOLDER,
			"is_private": 1,
			"content": content,
		}
	)
	file.insert()
	if file.file_name != file_name:
		file.db_set("file_name", file_name, update_modified=False)


def _existing(employee: str, request_id: str, for_update: bool = False) -> dict | None:
	"""The claim this employee's request id already made, as `create` answers it; None if none.
	`for_update` reads the latest committed row (a locking read), past this transaction's
	snapshot."""
	row = frappe.db.get_value(
		DOCTYPE,
		{REQUEST_ID_FIELD: request_id, "employee": employee},
		["name", "docstatus", "approval_status", "employee"],
		as_dict=True,
		for_update=for_update,
	)
	if not row:
		return None
	return {
		"name": row.name,
		"status": get_kind("expense").status(row),
		"receipts": len(claim_receipts(row.name)),
		"duplicate": True,
	}


def _validate_items(employee: str, company: str, items, precision: int) -> list[dict]:
	"""The claim's rows from the client's items: {expense_type, expense_date, amount, description}."""
	if not isinstance(items, list):
		invalid()
	if not items:
		frappe.throw(_("Add at least one expense."))
	if len(items) > MAX_ITEMS:
		frappe.throw(_("A claim can have at most {0} expenses.").format(MAX_ITEMS))
	types = configured_types(company)
	today = getdate(nowdate())
	joining = frappe.db.get_value("Employee", employee, "date_of_joining")
	rows = []
	for item in items:
		if not isinstance(item, dict):
			invalid()
		expense_type = item.get("expense_type")
		if not isinstance(expense_type, str) or expense_type not in types:
			frappe.throw(
				_("Expense type {0} is not set up for your company. Contact HR.").format(
					str(expense_type or "")[:140]
				)
			)
		amount = parse_amount(item.get("amount"), precision)
		expense_date = item.get("expense_date")
		if not isinstance(expense_date, str) or not DATE_RE.fullmatch(expense_date):
			frappe.throw(_("Invalid date."))
		expense_date = parse_date(expense_date)
		if expense_date > today:
			frappe.throw(_("An expense date cannot be in the future."))
		if joining and expense_date < getdate(joining):
			frappe.throw(_("An expense date cannot be before your joining date."))
		description = item.get("description") or ""
		if not isinstance(description, str):
			invalid()
		description = description.strip()
		if len(description) > MAX_DESCRIPTION_LENGTH:
			frappe.throw(_("Description is too long."))
		row = {
			"expense_type": expense_type,
			"expense_date": expense_date,
			"amount": amount,
			"description": description,
		}
		travel = travel_item(expense_type)
		if travel:
			# Travel policy on: a travel line from a build without travel details (Future Connect
			# 1.0.5 or older) is accepted and flagged for HR Head (future.hr.travel.claim), never
			# refused.
			row[TRAVEL_ITEM] = travel
			if is_legacy_line(item):
				row[LEGACY_TRAVEL] = 1
			else:
				row.update(_travel_values(employee, item, len(rows) + 1))
		rows.append(row)
	return rows


def _travel_values(employee: str, item: dict, n: int) -> dict:
	"""The Expense Claim Detail fields of travel line `n` (1-based) from its travel keys (TR-35). The
	odometer keys are not read: only the photos sent as file parts count."""
	values = {}
	for key, field in TRAVEL_NUMBER_FIELDS.items():
		value = _number(item.get(key))
		if value is not None:
			values[field] = value
	nights = _number(item.get("nights"))
	if nights is not None:
		if nights != int(nights):
			invalid()
		values["custom_nights"] = int(nights)
	for key, field in TRAVEL_TEXT_FIELDS.items():
		value = _text(item.get(key), MAX_TRAVEL_TEXT_LENGTH)
		if value:
			values[field] = value
	for key, field in TRAVEL_DATETIME_FIELDS.items():
		value = item.get(key)
		if value in (None, ""):
			continue
		if not isinstance(value, str) or not DATETIME_RE.fullmatch(value.strip()):
			frappe.throw(_("Invalid date."))
		try:
			values[field] = get_datetime(value.strip().replace("T", " "))
		except ValueError:
			frappe.throw(_("Invalid date."))
	if item.get("vehicle") not in (None, ""):
		vehicle = _pick(_text(item.get("vehicle"), MAX_TRAVEL_TEXT_LENGTH), VEHICLES)
		if not vehicle:
			frappe.throw(_("Line {0}: choose the vehicle (Two-Wheeler or Four-Wheeler).").format(n))
		values["custom_vehicle"] = vehicle
	if item.get("mode") not in (None, ""):
		mode = _pick(_text(item.get("mode"), MAX_TRAVEL_TEXT_LENGTH), MODES)
		if not mode:
			frappe.throw(_("Line {0}: choose the travel mode (Air, Rail or Bus).").format(n))
		values["custom_fare_mode"] = mode
	meals = item.get("meals")
	if meals not in (None, ""):
		if not isinstance(meals, list):
			invalid()
		for meal in meals:
			field = MEAL_FIELDS.get(_pick(_text(meal, MAX_TRAVEL_TEXT_LENGTH), MEAL_FIELDS) or "")
			if not field:
				invalid()
			values[field] = 1
	request = _text(item.get("travel_request"), MAX_TRAVEL_TEXT_LENGTH)
	if request:
		if frappe.db.get_value("Travel Request", request, "employee") != employee:
			frappe.throw(_("Line {0}: Travel Request {1} is not one of your trips.").format(n, request))
		values["custom_travel_request"] = request
	reason = _text(item.get("exception_reason"), MAX_REMARK_LENGTH)
	if reason:
		values["custom_exception_reason"] = reason
	return values


def _number(value) -> float | None:
	"""A travel line's number (km, distance, nights): None when not given; refused when it is not a
	number from 0 to MAX_TRAVEL_NUMBER."""
	if value in (None, ""):
		return None
	if isinstance(value, bool) or not isinstance(value, int | float | str):
		invalid()
	try:
		number = float(value)
	except ValueError:
		invalid()
	if not 0 <= number <= MAX_TRAVEL_NUMBER:  # NaN fails both
		invalid()
	return number


def _text(value, limit: int) -> str:
	"""A travel line's text, trimmed ("" when not given); refused when it is not text or too long."""
	if value is None:
		return ""
	if not isinstance(value, str):
		invalid()
	value = value.strip()
	if len(value) > limit:
		frappe.throw(_("Text is too long."))
	return value


def configured_types(company: str | None) -> set[str]:
	"""Expense Claim Types with an account for `company` (PD8): HRMS refuses any other on save."""
	if not company:
		return set()
	return set(
		frappe.get_all(
			"Expense Claim Account",
			filters={
				"parenttype": "Expense Claim Type",
				"company": company,
				"default_account": ("is", "set"),
			},
			pluck="parent",
			distinct=True,
		)
	)


def unavailable(company: str | None) -> str | None:
	"""PD8: one plain sentence when the company is not set up for claims (no payable account, no
	default cost center, or no expense type with an account), else None. HRMS would answer later,
	on save or approval, with a message full of links."""
	if not company:
		return _("Expense claims are not set up for your company yet. Contact HR.")
	payable, cost_center = frappe.get_cached_value(
		"Company", company, ["default_expense_claim_payable_account", "cost_center"]
	)
	if not payable or not cost_center or not configured_types(company):
		return _("Expense claims are not set up for your company yet. Contact HR.")
	return None


@frappe.whitelist(methods=["GET"])
def receipt(name: str, file: str):
	"""One receipt of a claim, as the image itself (inline). For the claim's employee, or whoever
	may decide the claim (can_decide_expense, re-checked here); and only a receipt of that claim
	(utils.receipts.claim_receipts), looked up by its File name (never by a path). Anything else, a
	missing claim or file, another attachment (a PDF or a link added in the desk), or a file whose
	content is gone or is not a JPEG/PNG image, is the same PermissionError (403), never a 500."""
	denied = _("You cannot view this receipt.")
	if not isinstance(name, str) or not isinstance(file, str) or not name or not file:
		frappe.throw(denied, frappe.PermissionError)
	claim = frappe.db.get_value(DOCTYPE, name, ["name", "employee", "expense_approver"], as_dict=True)
	user = frappe.session.user
	if not claim or not (
		user == frappe.db.get_value("Employee", claim.employee, "user_id") or can_decide_expense(user, claim)
	):
		frappe.throw(denied, frappe.PermissionError)
	if file not in {f.name for f in claim_receipts(claim.name)}:
		frappe.throw(denied, frappe.PermissionError)
	doc = frappe.get_doc("File", file)
	messages = len(frappe.local.message_log)
	try:
		content = doc.get_content()
	except Exception:
		content = None  # the disk file is gone, or unreadable: frappe's own message is dropped
		del frappe.local.message_log[messages:]
	if isinstance(content, str):
		content = content.encode()
	content_type = sniff(content) if content else None
	if not content_type:
		frappe.throw(denied, frappe.PermissionError)
	frappe.local.response.filename = doc.file_name
	frappe.local.response.filecontent = content
	frappe.local.response.type = "download"
	frappe.local.response.display_content_as = "inline"
	frappe.local.response.content_type = content_type
