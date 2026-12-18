"""Where an applicant's request is pending: the approval chain as steps (design 7.5), who holds the
request now (`pending_with`), and the applicant's note when it moves to the next level.

A chain request (custom_approval_level > 0) shows its levels as chain.doc_levels gives them (its own
stored list, else the employee's chain), with the labels chain.py owns; a request outside the chain
has one step, "Approver", named from the request's own approver field (empty when HRMS gives the
doctype none)."""

import json

import frappe
from frappe import _
from frappe.utils import cint

from future.mobile.connect import chain
from future.mobile.connect.context import get_settings
from future.mobile.kinds import kind_for_doctype

SINGLE_LABEL = "Approver"
# Approver fields of doctypes outside the chain (HRMS's own approver)
OTHER_APPROVER_FIELDS = {"Shift Request": "approver"}
STATUS_BY_DECISION = {"Approve": "approved", "Reject": "rejected"}
STATUS_BY_REQUEST = {"Approved": "approved", "Rejected": "rejected"}


def approver_field(doctype: str) -> str | None:
	return chain.APPROVER_FIELDS.get(doctype) or OTHER_APPROVER_FIELDS.get(doctype)


def extra_fields(doctype: str) -> list[str]:
	"""What a request row needs beyond the kind's own columns for `pending_with`."""
	fields = ["employee"]
	if approver_field(doctype):
		fields.append(approver_field(doctype))
	if doctype in chain.APPROVER_FIELDS:
		fields.append(chain.LEVEL_FIELD)
	if chain.has_stored_levels(doctype):
		fields.append(chain.LEVELS_FIELD)
	return fields


def prefetch_names(users, cache: dict) -> None:
	"""One query for the full names of the users not yet in `cache`."""
	names = cache.setdefault("names", {})
	missing = {u for u in users if u and u not in names}
	if missing:
		found = frappe.get_all(
			"User", filters={"name": ("in", sorted(missing))}, fields=["name", "full_name"]
		)
		for row in found:
			names[row.name] = row.full_name or row.name
		for user in missing:
			names.setdefault(user, user)


def _name(user: str | None, cache: dict) -> str:
	if not user:
		return ""
	prefetch_names([user], cache)
	return cache["names"][user]


def _chain(employee, cache: dict) -> list[tuple[str, str]]:
	chains = cache.setdefault("chains", {})
	if employee not in chains:
		chains[employee] = chain.levels(employee)
	return chains[employee]


def _is_open(row, doctype: str) -> bool:
	kind = kind_for_doctype(doctype)
	return bool(kind) and kind.status(row) == "Open"


def _value(row, doctype: str, field: str):
	"""`field` of the request: from `row` when it carries it, else from the database."""
	if field in row:
		return row.get(field)
	return row.get("name") and frappe.db.get_value(doctype, row.get("name"), field)


def _position(row, doctype: str, cache: dict):
	"""(chain, level) of a chain request; ([], 0) for one outside the chain."""
	if doctype not in chain.APPROVER_FIELDS:
		return [], 0
	level = cint(_value(row, doctype, chain.LEVEL_FIELD))
	levels = (chain.stored_levels(row, doctype) or _chain(row.get("employee"), cache)) if level > 0 else []
	if not levels:
		return [], 0
	return levels, min(max(level, 1), len(levels))


def pending_with(row, doctype: str, cache: dict | None = None) -> dict | None:
	"""{name, label, level, of} of who holds an open request; None when it is not open.
	`cache` is shared by a caller listing many requests (chains and names, looked up once)."""
	row = row if isinstance(row, dict) else frappe._dict(row.as_dict())
	if not _is_open(row, doctype):
		return None
	cache = {} if cache is None else cache
	levels, level = _position(row, doctype, cache)
	if levels:
		user, label = levels[level - 1]
		return {"name": _name(user, cache), "label": _(label), "level": level, "of": len(levels)}
	field = approver_field(doctype)
	user = field and _value(row, doctype, field)
	return {"name": _name(user, cache), "label": _(SINGLE_LABEL), "level": 1, "of": 1}


def steps(doc, doctype: str, cache: dict | None = None) -> list[dict]:
	"""The request's progress: [{level, label, name, status, at, remark}], status approved |
	rejected | current | waiting. `cache` is shared by a caller listing many requests (names looked up
	once, as pending_with)."""
	row = doc if isinstance(doc, dict) else frappe._dict(doc.as_dict())
	cache = {} if cache is None else cache
	is_open = _is_open(row, doctype)
	levels, level = _position(row, doctype, cache)
	if not levels:
		field = approver_field(doctype)
		user = field and _value(row, doctype, field)
		kind = kind_for_doctype(doctype)
		decided = STATUS_BY_REQUEST.get(kind.status(row)) if kind else None
		status = "current" if is_open else decided or "waiting"
		remark = _rejection_reason(row, doctype, None) if status == "rejected" else None
		return [_step(1, _(SINGLE_LABEL), _name(user, cache), status, None, remark)]
	trail = _trail(_value(row, doctype, chain.TRAIL_FIELD))
	prefetch_names([user for user, _label in levels], cache)
	result = []
	kind = kind_for_doctype(doctype)
	# rejected outside the chain (desk), no trail entry says so: the current level is the one
	rejected_at = None
	if kind and kind.status(row) == "Rejected" and not any(t.get("decision") == "Reject" for t in trail):
		rejected_at = level
	for index, (user, label) in enumerate(levels, start=1):
		entry = next((t for t in reversed(trail) if cint(t.get("level")) == index), None)
		status = STATUS_BY_DECISION.get(entry.get("decision")) if entry else None
		if rejected_at and not status and index == rejected_at:
			status = "rejected"
		if not status:
			if is_open and index == level:
				status = "current"
			elif index < level and is_open:
				status = "approved"
			else:
				status = "waiting"
		remark = _rejection_reason(row, doctype, entry) if status == "rejected" else None
		result.append(
			_step(index, _(label), _name(user, cache), status, entry.get("at") if entry else None, remark)
		)
	return result


def _step(level, label, name, status, at, remark) -> dict:
	return {"level": level, "label": label, "name": name, "status": status, "at": at, "remark": remark}


def _trail(value) -> list[dict]:
	try:
		trail = json.loads(value or "[]")
	except ValueError:
		return []
	return [t for t in trail if isinstance(t, dict)] if isinstance(trail, list) else []


def _rejection_reason(row, doctype: str, entry: dict | None) -> str | None:
	"""The rejecting approver's reason: stored in the trail entry; for an older entry without one,
	the first Comment at or after the rejection (never a later person's comment)."""
	if entry and entry.get("reason"):
		return entry["reason"]
	if not row.get("name"):
		return None
	filters = {"reference_doctype": doctype, "reference_name": row.get("name"), "comment_type": "Comment"}
	if entry and entry.get("at"):
		filters["creation"] = (">=", entry["at"])
	content = frappe.get_all("Comment", filters=filters, fields=["content"], order_by="creation asc", limit=1)
	return (frappe.utils.strip_html(content[0].content or "").strip() or None) if content else None


def notify_applicant(doc, level: int, levels) -> None:
	"""Tell the applicant their request passed `level` and is now with the next (Future Connect
	Settings: notify_applicant_on_next_level). `level` is the one just approved; `levels` the chain."""
	if not cint(get_settings().get("notify_applicant_on_next_level")):
		return
	to_user = chain.applicant_user(doc)
	if not to_user or not 0 < level < len(levels):
		return
	(done_user, done_label), (next_user, next_label) = levels[level - 1], levels[level]
	cache: dict = {}
	prefetch_names([done_user, next_user], cache)
	message = _("Approved by {0} ({1}); now with {2} ({3}).").format(
		_name(done_user, cache), _(done_label), _name(next_user, cache), _(next_label)
	)
	try:
		frappe.get_doc(
			{
				"doctype": "PWA Notification",
				"from_user": frappe.session.user,
				"to_user": to_user,
				"message": message,
				"reference_document_type": doc.doctype,
				"reference_document_name": doc.name,
			}
		).insert(ignore_permissions=True)
	except Exception:  # noqa: BLE001
		# the applicant's note never fails the approval
		frappe.log_error(
			title=f"Future Connect: could not notify the applicant of {doc.doctype} {doc.name}",
			reference_doctype=doc.doctype,
			reference_name=doc.name,
		)
