"""Employee Access: what a restricted employee may change on their own Employee record (design §7).

- validate_employee_edit (Employee validate): a restricted user saving their own Employee may change
  only the fields in Future HR Settings' employee_self_edit_fields; anything else is refused with
  "Use Request Change for <field>". Unrestricted users and system code (save(ignore_permissions=True),
  install, migrate, patches, imports) are not affected.
- request_change: the "Request Change" button on the employee's own form makes an Employee Profile
  Request (Pending) for fields outside the self-edit list and the profile_request_blocklist, and tells HR.
- decide: HR Manager / HR User (or System Manager) approve or reject. Approve writes only the requested
  fields to Employee, with permissions bypassed for that one save, so the Employee's Version records the
  change as the approver ("via Employee Profile Request"); the employee is told either way.
- request_change is limited to REQUEST_CHANGE_LIMIT calls per user per hour.
- Requests are visible to the employee they belong to and to HR, never to the team."""

import frappe
from frappe import _
from frappe.core.doctype.version.version import get_diff
from frappe.model import no_value_fields
from frappe.rate_limiter import rate_limit
from frappe.utils import cint, cstr, flt, get_datetime, getdate, now_datetime

from future.hr.access import scope
from future.hr.access.settings import access_settings, is_restricted
from future.hr.resignation import notify as base

EMPLOYEE = "Employee"
REQUEST = "Employee Profile Request"
HR_ROLES = base.HR_ROLES
# decide: HR, and System Manager (who administers the settings)
DECIDE_ROLES = (*HR_ROLES, "System Manager")
# request_change: requests per user per hour
REQUEST_CHANGE_LIMIT = 10
PENDING = "Pending"
DECISIONS = {"Approve": "Approved", "Reject": "Rejected"}
# set by the Employee controller from other fields on every save (employee = name, the full name, the
# preferred email), so a change to them follows a change to their source fields, which are checked
DERIVED_FIELDS = frozenset(("employee", "employee_name", "prefered_email"))
INT_TYPES = frozenset(("Int", "Check"))
FLOAT_TYPES = frozenset(("Float", "Currency", "Percent"))


def _system_path() -> bool:
	flags = frappe.flags
	return bool(flags.in_install or flags.in_migrate or flags.in_patch or flags.in_import)


def _changed_fields(before, doc) -> list[str]:
	"""Fields (and table fields) that differ from the saved record, compared as the Version compares them."""
	diff = get_diff(before, doc) or {}
	fields = [change[0] for change in diff.get("changed") or []]
	fields += [row[0] for key in ("added", "removed", "row_changed") for row in diff.get(key) or []]
	return list(dict.fromkeys(fields))


def validate_employee_edit(doc, method=None) -> None:
	"""Employee validate: a restricted user's own record changes only in the self-edit fields."""
	if doc.is_new() or doc.flags.ignore_permissions or _system_path():
		return
	user = frappe.session.user
	if not is_restricted(user) or doc.name not in scope.own_employees(user):
		return
	before = doc.get_doc_before_save()
	if before is None:
		return
	allowed = set(access_settings().self_edit_fields) | DERIVED_FIELDS
	blocked = [field for field in _changed_fields(before, doc) if field not in allowed]
	if blocked:
		labels = ", ".join(_(doc.meta.get_label(field)) for field in blocked)
		frappe.throw(_("Use Request Change for {0}").format(labels), frappe.ValidationError)


def _requestable(meta, include_self_edit: bool = False) -> dict:
	"""Employee fields a request may change: value fields the employee can see and type into (no tables,
	read-only, hidden or permlevel 1+ fields), outside the blocklist and, unless include_self_edit, outside
	the self-edit list (those are edited directly)."""
	conf = access_settings()
	excluded = set(conf.profile_request_blocklist) | DERIVED_FIELDS
	if not include_self_edit:
		excluded |= set(conf.self_edit_fields)
	return {
		df.fieldname: df
		for df in meta.fields
		if df.fieldtype not in no_value_fields
		and not df.read_only
		and not df.hidden
		and not df.get("is_virtual")
		and not cint(df.permlevel)
		and df.fieldname not in excluded
	}


def _text(value) -> str:
	return "" if value is None else cstr(value)


def _clean_value(df, value):
	"""The requested value typed for the field; refused when the field could not hold it."""
	value = cstr(value).strip()
	if not value:
		return 0 if df.fieldtype in INT_TYPES | FLOAT_TYPES else ""
	label = _(df.label or df.fieldname)
	if df.fieldtype in INT_TYPES:
		return cint(value)
	if df.fieldtype in FLOAT_TYPES:
		return flt(value)
	try:
		if df.fieldtype == "Date":
			return getdate(value)
		if df.fieldtype == "Datetime":
			return get_datetime(value)
	except (ValueError, frappe.ValidationError):
		frappe.clear_last_message()
		frappe.throw(_("{0}: {1} is not a valid date.").format(label, value))
	if df.fieldtype == "Select" and value not in (df.options or "").split("\n"):
		frappe.throw(_("{0}: {1} is not one of the options.").format(label, value))
	if df.fieldtype == "Link" and not frappe.db.exists(df.options, value):
		frappe.throw(_("{0}: {1} does not exist.").format(label, value))
	return value


@frappe.whitelist()
def requestable_fields(employee: str) -> list[dict]:
	"""The fields the "Request Change" dialog offers; empty unless it is the caller's own record and they
	are restricted."""
	user = frappe.session.user
	if not is_restricted(user) or employee not in scope.own_employees(user):
		return []
	return [
		{"fieldname": df.fieldname, "label": _(df.label or df.fieldname), "fieldtype": df.fieldtype}
		for df in _requestable(frappe.get_meta(EMPLOYEE)).values()
	]


def _uploaded_file(attachment: str | None, user: str) -> str | None:
	"""The caller's own, not yet attached File with this URL (refused otherwise)."""
	if not attachment:
		return None
	name = frappe.db.get_value(
		"File", {"file_url": attachment, "owner": user, "attached_to_name": ("is", "not set")}, "name"
	)
	if not name:
		frappe.throw(_("Attach a file you have uploaded."))
	return name


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=REQUEST_CHANGE_LIMIT, seconds=60 * 60, user_based=True, ip_based=False)
def request_change(
	employee: str, changes: list[dict] | str, reason: str = "", attachment: str | None = None
) -> str:
	"""Make a Pending Employee Profile Request for the caller's own employee. changes: [{fieldname, value}].
	Returns the request name."""
	user = frappe.session.user
	if not access_settings().enabled:
		frappe.throw(_("Employee Access is off."))
	if not is_restricted(user):
		frappe.throw(_("HR can edit the Employee directly."))
	if employee not in scope.own_employees(user):
		raise frappe.PermissionError(_("You can request changes to your own profile only."))
	changes = frappe.parse_json(changes) if isinstance(changes, str) else changes
	if not changes:
		frappe.throw(_("Pick at least one field to change."))
	record = frappe.get_doc(EMPLOYEE, employee)
	requestable = _requestable(record.meta)
	self_edit = set(access_settings().self_edit_fields)
	items, seen = [], set()
	for change in changes:
		fieldname = cstr((change or {}).get("fieldname")).strip()
		label = _(record.meta.get_label(fieldname)) if record.meta.has_field(fieldname) else fieldname
		if fieldname in self_edit:
			frappe.throw(_("{0} can be edited directly on your profile.").format(label))
		df = requestable.get(fieldname)
		if not df:
			frappe.throw(_("{0} cannot be changed through a request.").format(label))
		if fieldname in seen:
			frappe.throw(_("{0} is listed twice.").format(label))
		seen.add(fieldname)
		requested = _text(_clean_value(df, change.get("value")))
		current = _text(record.get(fieldname))
		if requested == current:
			frappe.throw(_("{0} already has that value.").format(label))
		items.append(
			{"fieldname": fieldname, "label": label, "current_value": current, "requested_value": requested}
		)
	file_name = _uploaded_file(attachment, user)
	doc = frappe.get_doc(
		{"doctype": REQUEST, "employee": employee, "status": PENDING, "reason": reason, "items": items}
	).insert(ignore_permissions=True)
	if file_name:
		frappe.db.set_value(
			"File",
			file_name,
			{"attached_to_doctype": REQUEST, "attached_to_name": doc.name, "attached_to_field": "attachment"},
		)
		doc.db_set("attachment", attachment)
	base.notify(base.hr_users(), _("Profile change requested: {0}").format(doc.employee_name), doc)
	return doc.name


def _apply(doc) -> None:
	"""Write the requested fields to Employee as one save with permissions bypassed for it; the Version
	records the change as the approver, via this request. Each row's current_value becomes the value it
	replaced."""
	record = frappe.get_doc(EMPLOYEE, doc.employee)
	applicable = _requestable(record.meta, include_self_edit=True)
	for item in doc.items:
		df = applicable.get(item.fieldname)
		if not df:
			frappe.throw(
				_("{0} can no longer be changed through a request.").format(item.label or item.fieldname)
			)
		item.current_value = _text(record.get(item.fieldname))
		record.set(item.fieldname, _clean_value(df, item.requested_value))
	record.flags.ignore_permissions = True
	record.flags.updater_reference = {
		"doctype": REQUEST,
		"docname": doc.name,
		"label": _("via Employee Profile Request"),
	}
	record.save(ignore_version=False)  # always recorded, as in the Connect approvals


@frappe.whitelist(methods=["POST"])
def decide(name: str, decision: str, remarks: str = "") -> None:
	"""HR Manager / HR User / System Manager: Approve (apply the values) or Reject a Pending request."""
	if not set(DECIDE_ROLES).intersection(frappe.get_roles()):
		raise frappe.PermissionError(_("Only HR can approve or reject a profile change request."))
	status = DECISIONS.get(decision)
	if not status:
		frappe.throw(_("Choose Approve or Reject."))
	doc = frappe.get_doc(REQUEST, name, for_update=True)  # two HR users deciding at once: one wins
	if doc.status != PENDING:
		frappe.throw(_("This request is already {0}.").format(_(doc.status)))
	if status == DECISIONS["Approve"]:
		_apply(doc)
	doc.status = status
	doc.decided_by = frappe.session.user
	doc.decided_on = now_datetime()
	doc.remarks = remarks
	doc.flags.deciding = True
	doc.save(ignore_permissions=True)
	employee_user = frappe.db.get_value(EMPLOYEE, doc.employee, "user_id")
	base.notify([employee_user], _("Your profile change request was {0}").format(_(status).lower()), doc)


def _sees_all(user: str) -> bool:
	"""HR (the unrestricted roles) sees every request, whether the switch is on or off."""
	return not is_restricted(user, ignore_switch=True)


def request_query_conditions(user: str | None = None) -> str:
	"""Employee Profile Request: the user's own requests, or all for HR."""
	user = user or frappe.session.user
	if _sees_all(user):
		return ""
	own = scope.own_employees(user)
	if not own:
		return "1=0"
	values = ", ".join(frappe.db.escape(name) for name in own)
	return f"`tab{REQUEST}`.`employee` in ({values})"


def request_has_permission(
	doc, ptype: str | None = None, user: str | None = None, debug: bool = False
) -> bool:
	"""Employee Profile Request: True leaves the role permissions to decide; a saved request is only for
	its own employee's user and HR."""
	user = user or frappe.session.user
	if _sees_all(user):
		return True
	if not doc.get("employee"):
		return not doc.get("creation")
	return doc.employee in scope.own_employees(user)


def guard_employee_rename(doc, method=None, old=None, new=None, merge=False) -> None:
	"""Employee before_rename: a restricted user never renames (or merges) an Employee, their own included:
	the new ID would be pushed into every linked document. HR's Group change (employee_id.change_group)
	is unrestricted and unaffected."""
	if is_restricted(frappe.session.user):
		raise frappe.PermissionError(_("Only HR can change an Employee ID."))
