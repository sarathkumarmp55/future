"""Salary privacy: salary figures open only for the employee they belong to and for approved,
PIN-unlocked Salary Viewers. System Managers are blocked like everyone else.

Configured in Salary Privacy Settings (off until enabled). When it is on:

- Protected document types (Salary Slip, Salary Structure Assignment, Payroll Entry, ...), their
  child tables (Salary Detail, ...), and the copies of their data kept in Version, Deleted Document,
  Communication and Prepared Report are readable only by
    a) the employee the record belongs to (record's `employee` -> Employee.user_id), read-only, and
    b) a "custodian": a user with the Salary Viewer role, an approved Salary Access PIN record, and
       an active unlock (they typed their 6-digit PIN within the last N minutes).
  This runs in the permission hooks, so the list, form, REST API, Report Builder, exports, prints,
  link search and group-by counts all go through it.
- Protected reports (Salary Register, ...) and any Query/Script Report that reads a protected
  table run only for custodians.
- System Console, backup downloads, and sharing salary documents are locked.
- Changing who can view is itself guarded: the Salary Viewer role (on a User or a Role Profile),
  approving a PIN, role permissions of protected types, these settings, and every document type
  that holds code or templates able to read any table (Server Script, Report, Print Format, ...)
  can be changed only by Administrator or an unlocked custodian. A custodian cannot approve
  themselves, so a new viewer always needs a second person.
- Every view, unlock, wrong PIN, block and change goes to Salary Access Log, and the important ones
  are emailed to the alert addresses.

Not covered (cannot be from inside the app): the built-in Administrator account (Frappe skips every
permission check for it), people with database or Frappe Cloud dashboard access, and whoever deploys
code. Keep the Administrator password and the dashboard with the owner; Administrator logins are
alerted.

Permission hooks are enforced only for web requests. Background jobs (e.g. payroll creating salary
slips for many employees) are started by code that was itself checked.
"""

import re

import frappe
from frappe import _
from frappe.utils import add_to_date, cint, get_datetime, now_datetime
from frappe.utils.password import (
	check_password,
	remove_encrypted_password,
	update_password,
)

SETTINGS = "Salary Privacy Settings"
PIN_DT = "Salary Access PIN"
LOG_DT = "Salary Access Log"
DEFAULT_VIEWER_ROLE = "Salary Viewer"
NEVER_VIEWER_ROLES = {
	"Administrator", "System Manager", "All", "Guest", "Desk User", "Employee", "Employee Self Service",
	"HR Manager", "HR User",
}
READ_PTYPES = {"read", "print", "email", "report", "export", "select"}
# Documents that keep a copy of another document's data, and the field naming that document's type.
SHADOW_DOCTYPES = {
	"Version": "ref_doctype",
	"Deleted Document": "deleted_doctype",
	"Communication": "reference_doctype",
	# PIN reset links are emailed; Email Queue keeps the message, so it must be hidden too.
	"Email Queue": "reference_doctype",
}
OWN_DOCTYPES = {SETTINGS, PIN_DT, LOG_DT}
# names the protected_reports default once got wrong, mapped to the real report
REPORT_SPELLING = {"Employee CTC Break Up": "Employee CTC Break-up"}
WEAK_PINS = {"123456", "654321", "012345", "543210", "123123", "112233", "121212"}


# ---------------------------------------------------------------- settings and state


def _lines(value):
	return [line.strip() for line in (value or "").splitlines() if line.strip()]


def _memo():
	memo = getattr(frappe.local, "salary_privacy_memo", None)
	if memo is None:
		memo = frappe.local.salary_privacy_memo = {}
	return memo


def clear_memo():
	frappe.local.salary_privacy_memo = {}


def get_settings():
	"""The settings as a dict when salary privacy is enabled, else None."""
	memo = _memo()
	if "settings" not in memo:
		memo["settings"] = _load_settings()
	return memo["settings"]


def _load_settings():
	try:
		doc = frappe.get_cached_doc(SETTINGS)
	except (frappe.DoesNotExistError, ImportError):
		return None  # app not migrated yet
	if not cint(doc.enabled):
		return None
	protected = {dt for dt in _lines(doc.protected_doctypes) if frappe.db.exists("DocType", dt)}
	return frappe._dict(
		viewer_role=doc.viewer_role or DEFAULT_VIEWER_ROLE,
		protected=protected,
		children=_child_tables(protected),
		reports={REPORT_SPELLING.get(name, name) for name in _lines(doc.protected_reports)},
		locked=set(_lines(doc.locked_doctypes)),
		unlock_minutes=cint(doc.unlock_minutes) or 15,
		extend_while_active=cint(doc.extend_while_active),
		max_unlock_hours=cint(doc.max_unlock_hours) or 4,
		allow_email_reset=cint(doc.allow_email_reset),
		reset_requires_password=cint(doc.reset_requires_password),
		reset_link_minutes=cint(doc.reset_link_minutes) or 15,
		pin_expiry_days=cint(doc.pin_expiry_days),
		expiry_reminder_days=cint(doc.expiry_reminder_days),
		max_attempts=cint(doc.max_attempts) or 5,
		lockout_minutes=cint(doc.lockout_minutes) or 30,
		block_console=cint(doc.block_system_console),
		block_backups=cint(doc.block_backup_download),
		block_sharing=cint(doc.block_sharing),
		alert_emails=_lines(doc.alert_emails),
		alert_admin_login=cint(doc.alert_on_administrator_login),
	)


def _child_tables(protected):
	"""{child doctype: [protected parents that use it]}"""
	children = {}
	for parent in protected:
		for df in frappe.get_meta(parent).get_table_fields():
			children.setdefault(df.options, [])
			if parent not in children[df.options]:
				children[df.options].append(parent)
	return children


def in_setup():
	flags = frappe.flags
	return bool(flags.in_install or flags.in_install_db or flags.in_migrate or flags.in_patch
		or flags.in_fixtures or flags.in_setup_wizard)


def active():
	"""Settings when the rules apply right now, else None."""
	settings = get_settings()
	if not settings or in_setup():
		return None
	return settings


def in_request():
	return bool(getattr(frappe.local, "request", None))


def _unlock_key(user):
	return f"salary_privacy:unlocked:{user}"


def has_viewer_role(user, settings):
	return settings.viewer_role in frappe.get_roles(user)


def _pin_record(user):
	return frappe.db.get_value(
		PIN_DT, {"user": user},
		["name", "user", "disabled", "approved_by", "failed_attempts", "locked_until", "pin_set_on"],
		as_dict=True,
	)


def can_view_all(user=None):
	"""True for Administrator, when salary privacy is off, and for an unlocked custodian."""
	user = user or frappe.session.user
	if user == "Administrator":
		return True
	settings = get_settings()
	if not settings:
		return True
	cache = _memo().setdefault("can_view", {})
	if user not in cache:
		allowed = False
		if has_viewer_role(user, settings):
			rec = _pin_record(user)
			allowed = bool(rec and not rec.disabled and rec.pin_set_on and rec.approved_by
				and _unlock_state(user))
		if allowed and user == frappe.session.user and in_request():
			_extend_unlock(user, settings)
		cache[user] = allowed
	return cache[user]


def _may_approve(user=None):
	"""Approving PINs: Administrator always; otherwise an unlocked custodian while privacy is on.
	While it is off nobody but Administrator can approve, so the first custodian comes from them."""
	user = user or frappe.session.user
	return user == "Administrator" or bool(get_settings() and can_view_all(user))


def _esc(value):
	return frappe.db.escape(value)


def _own_condition(doctype, user, alias=None):
	table = alias or f"`tab{doctype}`"
	if frappe.get_meta(doctype).has_field("employee"):
		return f"{table}.`employee` in (select `name` from `tabEmployee` where `user_id` = {_esc(user)})"
	return "1=0"


def is_own(doc, user):
	employee = doc.get("employee")
	return bool(employee) and frappe.db.get_value("Employee", employee, "user_id") == user


# ---------------------------------------------------------------- permission hooks


def has_permission(doc, ptype=None, user=None, debug=False):
	"""has_permission hook for every doctype ("*"). Controllers can only deny, so True = no objection."""
	settings = active()
	if not settings or not in_request():
		return True
	user = user or frappe.session.user
	doctype = doc.doctype
	if doctype in settings.protected:
		if can_view_all(user):
			return True
		if (ptype or "read") in READ_PTYPES and is_own(doc, user):
			return True
		_log_blocked(user, doctype, doc.name, f"{ptype or 'read'} blocked")
		return False
	field = SHADOW_DOCTYPES.get(doctype)
	if field and doc.get(field) in _shadowed(settings):
		return can_view_all(user)
	if doctype == "Prepared Report" and doc.get("report_name") in settings.reports:
		return can_view_all(user)
	if doctype == PIN_DT:
		return can_view_all(user)
	if doctype == LOG_DT:
		return (ptype or "read") in READ_PTYPES
	return True


def query_conditions(user=None, doctype=None):
	"""permission_query_conditions hook for every doctype ("*")."""
	settings = active()
	if not settings or not doctype or not in_request():
		return ""
	user = user or frappe.session.user
	if doctype in settings.protected:
		return "" if can_view_all(user) else _own_condition(doctype, user)
	if doctype in settings.children:
		if can_view_all(user):
			return ""
		table = f"`tab{doctype}`"
		return " and ".join(
			f"({table}.`parenttype` != {_esc(parent)} or {table}.`parent` in "
			f"(select p.`name` from `tab{parent}` p where {_own_condition(parent, user, 'p')}))"
			for parent in settings.children[doctype]
		)
	field = SHADOW_DOCTYPES.get(doctype)
	if field:
		if can_view_all(user):
			return ""
		names = ", ".join(_esc(d) for d in sorted(_shadowed(settings)))
		return f"ifnull(`tab{doctype}`.`{field}`, '') not in ({names})"
	if doctype == "Prepared Report" and settings.reports:
		if can_view_all(user):
			return ""
		names = ", ".join(_esc(r) for r in sorted(settings.reports))
		return f"ifnull(`tabPrepared Report`.`report_name`, '') not in ({names})"
	if doctype == PIN_DT:
		return "" if can_view_all(user) else "1=0"
	return ""


# ---------------------------------------------------------------- guards on changes (doc_events "*")


def on_validate(doc, method=None):
	settings = active()
	if not settings:
		return
	doctype = doc.doctype
	if doctype == "User" or doctype == "Role Profile":
		_guard_roles(doc, settings, "roles")
	elif doctype == "Role" and doc.name == settings.viewer_role:
		_require_custodian(_("change the {0} role").format(doc.name), doc)
	elif doctype == "Custom DocPerm" and doc.parent in _permission_guarded(settings):
		if not _access_seeding(doc):
			_require_custodian(_("change permissions of {0}").format(doc.parent), doc)
	elif doctype == "DocShare" and settings.block_sharing and doc.share_doctype in settings.protected:
		_log_blocked(frappe.session.user, doc.share_doctype, doc.share_name, "share blocked", alert=True)
		frappe.throw(_("Salary documents cannot be shared."), frappe.PermissionError, title=_("Salary privacy"))
	elif doctype == "Custom Field" and doc.fieldtype in ("Link", "Table", "Table MultiSelect") \
			and doc.options in (settings.protected | set(settings.children)):
		_require_custodian(_("add a field linking to {0}").format(doc.options), doc)
	elif doctype in settings.locked:
		_require_custodian(_("change a {0}").format(doctype), doc)


def on_trash(doc, method=None):
	settings = active()
	if not settings:
		return
	doctype = doc.doctype
	if (doctype == "Role" and doc.name == settings.viewer_role) \
			or (doctype == "Custom DocPerm" and doc.parent in _permission_guarded(settings)
				and not _access_seeding(doc)) \
			or doctype in settings.locked:
		_require_custodian(_("delete a {0}").format(doctype), doc)


def _access_seeding(doc):
	"""Employee Access's "Switch to scope rules" and "Restore User Permissions" (future.hr.access.switch, HR
	Manager / System Manager only) seed and revert the employee roles' rights as a system action while they
	set the flag. Only their own edits pass: rows of the employee roles (edited, or deleted by Restore), and
	the unchanged copies of the standard rows setup_custom_perms makes."""
	from future.hr.access.seed import SHARE_ROLES
	from future.hr.access.switch import SEEDING_FLAG

	if not frappe.flags.get(SEEDING_FLAG):
		return False
	if doc.role in SHARE_ROLES:
		return True
	if not doc.is_new():
		return False
	from frappe.permissions import rights

	standard = {"parent": doc.parent, "role": doc.role, "permlevel": doc.permlevel, "if_owner": doc.if_owner}
	return bool(frappe.db.exists("DocPerm", {**standard, **{right: doc.get(right) or 0 for right in rights}}))


def _shadowed(settings):
	"""Document types whose copies (versions, emails, ...) are hidden from non-custodians."""
	return settings.protected | {PIN_DT}


def _permission_guarded(settings):
	return settings.protected | set(settings.children) | OWN_DOCTYPES


def _guard_roles(doc, settings, table):
	role = settings.viewer_role
	before = doc.get_doc_before_save()
	had = bool(before) and role in {r.role for r in before.get(table, [])}
	has = role in {r.role for r in doc.get(table, [])}
	if had == has:
		return
	_require_custodian(_("give or remove the {0} role").format(role), doc)
	action = "Added" if has else "Removed"
	log("Role Change", doc.doctype, doc.name, f"{action} {role} on {doc.doctype} {doc.name}", alert=True)


def _require_custodian(what, doc=None):
	user = frappe.session.user
	if can_view_all(user):
		return
	_log_blocked(user, doc.doctype if doc else None, doc.name if doc else None, f"tried to {what}", alert=True)
	frappe.throw(
		_("Only an unlocked Salary Viewer can {0}.").format(what), frappe.PermissionError, title=_("Salary privacy")
	)


# ---------------------------------------------------------------- settings / PIN / log controllers


def validate_settings(doc):
	role = doc.viewer_role or DEFAULT_VIEWER_ROLE
	if role in NEVER_VIEWER_ROLES:
		frappe.throw(_("Use a dedicated role such as Salary Viewer, not {0}.").format(role))
	missing = [dt for dt in _lines(doc.protected_doctypes) if not frappe.db.exists("DocType", dt)]
	if missing:
		frappe.msgprint(_("Not found, ignored: {0}").format(", ".join(missing)), indicator="orange")
	if in_setup():
		return
	if get_settings() and not can_view_all():
		_require_custodian(_("change Salary Privacy Settings"), doc)
	if cint(doc.enabled) and not frappe.db.exists(PIN_DT, {"disabled": 0, "pin_set_on": ("is", "set")}):
		frappe.msgprint(
			_("Nobody can view salaries yet (except each employee their own). Log in as Administrator and create a Salary Access PIN for the first Salary Viewer."),
			indicator="orange",
		)


def settings_changed(doc):
	clear_memo()
	if not in_setup():
		log("Settings Change", SETTINGS, SETTINGS, "Enabled" if cint(doc.enabled) else "Disabled", alert=True)


def validate_pin_record(doc):
	if in_setup() or doc.flags.salary_privacy_internal:
		return
	actor = frappe.session.user
	if not _may_approve(actor):
		_require_custodian(_("approve salary PINs"), doc)  # throws unless Administrator/custodian
		frappe.throw(_("Only Administrator can approve the first Salary Viewer."), frappe.PermissionError)
	before = doc.get_doc_before_save()
	# PIN date and lock-out counters change only through set_pin / unlock / reset_pin.
	for field in ("pin_set_on", "failed_attempts", "locked_until", "approved_by", "approved_on"):
		doc.set(field, before.get(field) if before else None)
	newly_approved = doc.is_new() or (before and cint(before.disabled) and not cint(doc.disabled))
	if newly_approved:
		if doc.user == actor and actor != "Administrator":
			frappe.throw(_("You cannot approve yourself. Ask another Salary Viewer or Administrator."))
		doc.approved_by = actor
		doc.approved_on = now_datetime()
		log("PIN Approved", PIN_DT, doc.user, f"{doc.user} approved by {actor}", alert=True)
	elif before and not cint(before.disabled) and cint(doc.disabled):
		frappe.cache.delete_value(_unlock_key(doc.user))
		log("PIN Reset", PIN_DT, doc.user, f"{doc.user} disabled by {actor}", alert=True)


def guard_pin_delete(doc):
	if in_setup():
		return
	if not _may_approve():
		_require_custodian(_("delete salary PINs"), doc)
	frappe.cache.delete_value(_unlock_key(doc.user))
	remove_encrypted_password(PIN_DT, doc.name, "pin")
	log("PIN Reset", PIN_DT, None, f"PIN record of {doc.user} deleted", alert=True)


def guard_log_delete(doc):
	if frappe.session.user != "Administrator":
		frappe.throw(_("Salary Access Log entries cannot be deleted."), frappe.PermissionError)


# ---------------------------------------------------------------- unlock API


def _viewer_record():
	settings = get_settings()
	if not settings:
		frappe.throw(_("Salary privacy is not enabled."))
	user = frappe.session.user
	if not has_viewer_role(user, settings):
		frappe.throw(_("You do not have the {0} role.").format(settings.viewer_role), frappe.PermissionError)
	name = frappe.db.get_value(PIN_DT, {"user": user})
	doc = frappe.get_doc(PIN_DT, name) if name else None
	if not doc or cint(doc.disabled) or not doc.approved_by:
		frappe.throw(
			_("You are not approved to view salaries yet. Ask an existing Salary Viewer to create a Salary Access PIN for you."),
			frappe.PermissionError,
		)
	return settings, doc


def _check_pin_format(pin):
	pin = str(pin or "")
	if not re.fullmatch(r"\d{6}", pin):
		frappe.throw(_("The PIN must be exactly 6 digits."))
	if len(set(pin)) == 1 or pin in WEAK_PINS:
		frappe.throw(_("This PIN is too easy to guess. Choose another."))
	return pin


def _verify(user, pin):
	"""The PIN is hashed in __Auth (like user passwords), never in the document."""
	if not pin:
		return False
	try:
		check_password(user, str(pin), doctype=PIN_DT, fieldname="pin", delete_tracker_cache=False)
		return True
	except frappe.AuthenticationError:
		return False


def _save_internal(doc):
	doc.flags.salary_privacy_internal = True
	doc.flags.ignore_permissions = True
	doc.save()


def _unlock_state(user):
	"""{"until": datetime, "started": datetime} while unlocked, else None."""
	state = frappe.cache.get_value(_unlock_key(user))
	if not isinstance(state, dict) or get_datetime(state["until"]) <= now_datetime():
		return None
	return state


def _save_unlock(user, started, until):
	seconds = max(int((until - now_datetime()).total_seconds()), 1)
	frappe.cache.set_value(_unlock_key(user), {"started": str(started), "until": str(until)}, expires_in_sec=seconds)


def _start_unlock(user, settings):
	now = now_datetime()
	_save_unlock(user, now, add_to_date(now, minutes=settings.unlock_minutes))
	clear_memo()


def _extend_unlock(user, settings):
	"""Extend while active: each salary request restarts the idle timer, up to max_unlock_hours
	after the PIN was typed. Rewrites the cache at most once a minute."""
	if not settings.extend_while_active:
		return
	state = _unlock_state(user)
	if not state:
		return
	now = now_datetime()
	started = get_datetime(state["started"])
	until = min(add_to_date(now, minutes=settings.unlock_minutes), add_to_date(started, hours=settings.max_unlock_hours))
	if (until - get_datetime(state["until"])).total_seconds() >= 60:
		_save_unlock(user, started, until)


def _locked_out(doc):
	return bool(doc.locked_until and get_datetime(doc.locked_until) > now_datetime())


def _wrong_pin(doc, settings):
	"""Counts a failed attempt (committed: the call returns instead of throwing)."""
	doc.failed_attempts = cint(doc.failed_attempts) + 1
	if doc.failed_attempts >= settings.max_attempts:
		doc.locked_until = add_to_date(now_datetime(), minutes=settings.lockout_minutes)
		doc.failed_attempts = 0
		_save_internal(doc)
		log("PIN Lock-out", PIN_DT, doc.name, f"Locked for {settings.lockout_minutes} min after {settings.max_attempts} wrong PINs", alert=True)
		return _result(False, _("Too many wrong PINs. Locked for {0} minutes.").format(settings.lockout_minutes))
	_save_internal(doc)
	log("Wrong PIN", PIN_DT, doc.name)
	left = settings.max_attempts - doc.failed_attempts
	return _result(False, _("Wrong PIN. {0} attempt(s) left.").format(left))


def _result(ok, message=None):
	return {"ok": ok, "message": message, "status": status()}


@frappe.whitelist()
def status():
	settings = get_settings()
	user = frappe.session.user
	if not settings or user == "Guest":
		return {"enabled": 0}
	rec = _pin_record(user)
	return {
		"enabled": 1,
		"protected": sorted(settings.protected),
		"reports": sorted(settings.reports),
		"is_viewer": int(has_viewer_role(user, settings)),
		"approved": int(bool(rec and not rec.disabled and rec.approved_by)),
		"pin_set": int(bool(rec and rec.pin_set_on)),
		"unlocked_until": (_unlock_state(user) or {}).get("until"),
		"extend_while_active": settings.extend_while_active,
		"unlock_minutes": settings.unlock_minutes,
		"allow_email_reset": settings.allow_email_reset,
		"reset_requires_password": settings.reset_requires_password,
		"pin_expires_on": str(_expires_on(rec, settings) or "") or None,
		"pin_expired": int(_pin_expired(rec, settings)),
	}


@frappe.whitelist(methods=["POST"])
def set_pin(pin, current_pin=None):
	settings, doc = _viewer_record()
	if _locked_out(doc):
		return _result(False, _("Locked after wrong PINs. Try again after {0}.").format(doc.locked_until))
	changing = bool(doc.pin_set_on)
	if changing and not current_pin:
		# A stale screen asked to "set" a PIN that already exists: nothing was verified, so this is
		# not a wrong attempt. The browser switches to the unlock box from the returned status.
		return _result(False, _("You already have a salary PIN. Enter it to unlock."))
	if changing and not _verify(doc.user, current_pin):
		return _wrong_pin(doc, settings)
	pin = _check_pin_format(pin)
	if changing and pin == str(current_pin):
		return _result(False, _("The new PIN must be different from the old one."))
	_store_pin(doc, pin)
	log("PIN Changed" if changing else "PIN Set", PIN_DT, doc.name, alert=True)
	_start_unlock(doc.user, settings)
	return _result(True, _("PIN saved. Salary figures are unlocked for {0} minutes.").format(settings.unlock_minutes))


@frappe.whitelist(methods=["POST"])
def unlock(pin):
	settings, doc = _viewer_record()
	if not doc.pin_set_on:
		return _result(False, _("Set your PIN first."))
	if _locked_out(doc):
		return _result(False, _("Locked after wrong PINs. Try again after {0}.").format(doc.locked_until))
	if not _verify(doc.user, pin):
		return _wrong_pin(doc, settings)
	if _pin_expired(doc, settings):
		return _result(False, _("Your PIN has expired. Choose a new one."))
	if cint(doc.failed_attempts):
		doc.failed_attempts = 0
		_save_internal(doc)
	_start_unlock(doc.user, settings)
	log("Unlock", PIN_DT, doc.name)
	return _result(True, _("Unlocked for {0} minutes.").format(settings.unlock_minutes))


@frappe.whitelist(methods=["POST"])
def lock():
	frappe.cache.delete_value(_unlock_key(frappe.session.user))
	clear_memo()
	if get_settings():
		log("Lock", PIN_DT, frappe.session.user)
	return status()


def _store_pin(doc, pin):
	update_password(doc.user, pin, doctype=PIN_DT, fieldname="pin")
	doc.pin_set_on = now_datetime()
	doc.failed_attempts = 0
	doc.locked_until = None
	_save_internal(doc)


def _expires_on(rec, settings):
	if not rec or not rec.pin_set_on or not settings.pin_expiry_days:
		return None
	return add_to_date(get_datetime(rec.pin_set_on), days=settings.pin_expiry_days)


def _pin_expired(rec, settings):
	expires = _expires_on(rec, settings)
	return bool(expires and expires <= now_datetime())


def _reset_key(token):
	import hashlib

	return "salary_privacy:reset:" + hashlib.sha256(token.encode()).hexdigest()


def _pin_email(user, subject, body):
	"""Mail to the PIN owner. Tagged with Salary Access PIN so Email Queue hides it from non-custodians."""
	frappe.sendmail(
		recipients=[frappe.db.get_value("User", user, "email") or user],
		subject=subject,
		message=body,
		reference_doctype=PIN_DT,
		reference_name=user,
		now=False,
	)


@frappe.whitelist(methods=["POST"])
def request_pin_reset():
	"""Forgot PIN: email the user a one-time link (the token is kept only as a hash)."""
	settings, doc = _viewer_record()
	if not settings.allow_email_reset:
		frappe.throw(_("PIN reset by email is turned off. Ask another Salary Viewer to reset your PIN."))
	counter = f"salary_privacy:reset_requests:{doc.user}"
	count = cint(frappe.cache.get_value(counter))
	if count >= 3:
		return _result(False, _("Too many reset requests. Try again in an hour."))
	frappe.cache.set_value(counter, count + 1, expires_in_sec=3600)
	token = frappe.generate_hash(length=40)
	frappe.cache.set_value(_reset_key(token), doc.user, expires_in_sec=settings.reset_link_minutes * 60)
	link = frappe.utils.get_url(f"/app?salary_pin_reset={token}")
	try:
		_send_reset_email(doc, link, settings)
	except frappe.OutgoingEmailError:
		frappe.clear_last_message()
		return _result(False, _("Email is not set up on this site. Ask another Salary Viewer to reset your PIN."))
	log("PIN Reset Requested", PIN_DT, doc.name, alert=True)
	return _result(True, _("A reset link was sent to your email. It is valid for {0} minutes.").format(settings.reset_link_minutes))


def _send_reset_email(doc, link, settings):
	_pin_email(
		doc.user,
		_("Reset your salary PIN"),
		_("<p>You asked to reset your salary PIN on {0}.</p>"
		  "<p><a href=\"{1}\">Set a new PIN</a> (valid for {2} minutes, works once, only while logged in as you).</p>"
		  "<p>If you did not ask for this, tell your administrator.</p>").format(
			frappe.utils.get_url(), link, settings.reset_link_minutes),
	)


@frappe.whitelist(methods=["POST"])
def reset_pin_with_token(token, pin, password=None):
	settings, doc = _viewer_record()
	key = _reset_key(str(token or ""))
	if not token or frappe.cache.get_value(key) != doc.user:
		return _result(False, _("This reset link is invalid or has expired. Ask for a new one."))
	if settings.reset_requires_password:
		try:
			check_password(doc.user, str(password or ""), delete_tracker_cache=False)
		except frappe.AuthenticationError:
			tries_key = key + ":tries"
			tries = cint(frappe.cache.get_value(tries_key)) + 1
			frappe.cache.set_value(tries_key, tries, expires_in_sec=settings.reset_link_minutes * 60)
			log("Wrong PIN", PIN_DT, doc.name, "Wrong login password on PIN reset", alert=True)
			if tries >= 3:
				frappe.cache.delete_value(key)
				return _result(False, _("Wrong login password 3 times. This reset link is cancelled."))
			return _result(False, _("Wrong login password."))
	pin = _check_pin_format(pin)
	if doc.pin_set_on and _verify(doc.user, pin):
		return _result(False, _("The new PIN must be different from the old one."))
	frappe.cache.delete_value(key)
	_store_pin(doc, pin)
	log("PIN Reset", PIN_DT, doc.name, f"{doc.user} reset their PIN by email", alert=True)
	_start_unlock(doc.user, settings)
	return _result(True, _("New PIN saved. Salary figures are unlocked."))


def send_expiry_reminders():
	"""Daily: remind PIN owners N days and 1 day before their PIN expires."""
	settings = get_settings()
	if not settings or not settings.pin_expiry_days:
		return
	today = now_datetime().date()
	for rec in frappe.get_all(PIN_DT, {"disabled": 0, "pin_set_on": ("is", "set")}, ["name", "user", "pin_set_on"]):
		expires = _expires_on(rec, settings)
		days_left = (expires.date() - today).days
		if days_left not in {settings.expiry_reminder_days, 1}:
			continue
		try:
			_send_expiry_email(rec, expires, days_left)
		except frappe.OutgoingEmailError:
			frappe.clear_last_message()
			continue
		log("PIN Expiry Reminder", PIN_DT, rec.name, f"Expires {expires.date()}", user=rec.user)


def _send_expiry_email(rec, expires, days_left):
	_pin_email(
		rec.user,
		_("Your salary PIN expires in {0} day(s)").format(days_left),
		_("<p>Your salary PIN on {0} expires on {1}.</p><p>Open any salary document and use <b>Change salary PIN</b>, "
		  "or you will be asked for a new PIN the next time you unlock.</p>").format(
			frappe.utils.get_url(), frappe.utils.format_date(expires)),
	)


@frappe.whitelist(methods=["POST"])
def reset_pin(user):
	if not _may_approve():
		_require_custodian(_("reset salary PINs"))
	name = frappe.db.get_value(PIN_DT, {"user": user})
	if not name:
		frappe.throw(_("No Salary Access PIN for {0}.").format(user))
	doc = frappe.get_doc(PIN_DT, name)
	remove_encrypted_password(PIN_DT, doc.name, "pin")
	doc.pin_set_on = None
	doc.failed_attempts = 0
	doc.locked_until = None
	_save_internal(doc)
	frappe.cache.delete_value(_unlock_key(user))
	log("PIN Reset", PIN_DT, name, f"PIN of {user} cleared by {frappe.session.user}", alert=True)


# ---------------------------------------------------------------- reports, console, backups


def _mentions_protected(code, settings):
	text = re.sub(r"[`'\"\s]+", " ", (code or "").lower())
	return any(" ".join(name.lower().split()) in text for name in settings.protected | set(settings.children))


def guard_report(report_name, filters=None):
	"""Protected reports run only for custodians; Employee Access lets a restricted employee run CTC Break-up /
	Income Tax Computation for their own employee (filters already guarded by future.hr.access.reports)."""
	from future.hr.access import reports as access_reports

	settings = active()
	if not settings or can_view_all():
		return
	# a Custom Report runs the root of its reference_report chain: protected when any report on it is
	chain = access_reports.report_chain(report_name)
	blocked = bool(({report_name} | {report.name for report in chain}) & settings.reports)
	source = chain[-1].name if chain else report_name
	if not blocked:
		report = frappe.db.get_value("Report", source, ["query", "report_script"], as_dict=True)
		blocked = bool(report) and _mentions_protected(f"{report.query or ''} {report.report_script or ''}", settings)
	if blocked and access_reports.own_salary_report(report_name, filters):
		return
	if blocked:
		_log_blocked(frappe.session.user, "Report", report_name, "report blocked")
		frappe.throw(_("{0} shows salary figures. Unlock with your salary PIN first.").format(report_name),
			frappe.PermissionError, title=_("Salary privacy"))


@frappe.whitelist()
def run_report(
	report_name: str,
	filters: str | dict | None = None,
	user: str | None = None,
	ignore_prepared_report: bool = False,
	custom_columns: str | list | None = None,
	is_tree: bool = False,
	parent_field: str | None = None,
	are_default_filters: bool = True,
	js_filters: str | list | None = None,
):
	from frappe.desk.query_report import run

	from future.hr.access import reports as access_reports

	# Employee Access first (restricted users: employee forced in scope, run live), then the salary guard
	filters, js_filters, run_live, are_default_filters = access_reports.guard_run(
		report_name, filters, js_filters, are_default_filters
	)
	guard_report(report_name, filters)
	custom_columns = access_reports.fixed_columns(report_name, custom_columns)
	return run(
		report_name, filters=filters, user=user, ignore_prepared_report=ignore_prepared_report or run_live,
		custom_columns=custom_columns, is_tree=is_tree, parent_field=parent_field,
		are_default_filters=are_default_filters, js_filters=js_filters,
	)


@frappe.whitelist()
def export_report():
	from frappe.desk.query_report import export_query

	from future.hr.access import reports as access_reports

	# the guarded filters go into form_dict, which export_query copies (and queues) as they are
	access_reports.guard_export(frappe.local.form_dict)
	if access_reports.self_scoped(frappe.local.form_dict.get("report_name")):
		access_reports.fixed_columns(frappe.local.form_dict.get("report_name"), None)
		frappe.local.form_dict.pop("custom_columns", None)
	guard_report(frappe.local.form_dict.get("report_name"), frappe.local.form_dict.get("filters"))

	return export_query()


def _guard_console():
	settings = active()
	if settings and settings.block_console and not can_view_all():
		_log_blocked(frappe.session.user, "System Console", None, "System Console blocked", alert=True)
		frappe.throw(_("System Console is locked by Salary Privacy Settings."), frappe.PermissionError,
			title=_("Salary privacy"))


@frappe.whitelist(methods=["POST"])
def console_execute(doc: str):
	_guard_console()
	from frappe.desk.doctype.system_console.system_console import execute_code

	return execute_code(doc)


@frappe.whitelist()
def console_processlist():
	_guard_console()
	from frappe.desk.doctype.system_console.system_console import show_processlist

	return show_processlist()


def before_request():
	request = getattr(frappe.local, "request", None)
	if not request or not (request.path or "").startswith("/backups"):
		return
	settings = active()
	if settings and settings.block_backups and not can_view_all():
		_log_blocked(frappe.session.user, None, None, f"backup download blocked: {request.path}", alert=True)
		raise frappe.PermissionError(_("Backup downloads are locked by Salary Privacy Settings."))


# ---------------------------------------------------------------- view log, login alert, boot


def on_load(doc, method=None):
	settings = active()
	if not settings or not in_request() or doc.doctype not in settings.protected:
		return
	user = frappe.session.user
	if not can_view_all(user):
		return  # an employee opening their own record
	key = f"salary_privacy:viewed:{user}:{doc.doctype}:{doc.name}"
	if frappe.cache.get_value(key):
		return
	frappe.cache.set_value(key, 1, expires_in_sec=1800)
	log("View", doc.doctype, doc.name, detached=True)


def on_login(login_manager=None):
	settings = get_settings()
	if settings and settings.alert_admin_login and frappe.session.user == "Administrator":
		log("Administrator Login", None, None, "Administrator logged in", alert=True, detached=True)


def boot_session(bootinfo):
	try:
		bootinfo.salary_privacy = status()
	except Exception:
		bootinfo.salary_privacy = {"enabled": 0}


# ---------------------------------------------------------------- log and alerts


def _log_blocked(user, doctype, name, details, alert=False):
	key = f"salary_privacy:blocked:{user}:{doctype}:{name}:{details}"
	if frappe.cache.get_value(key):
		return
	frappe.cache.set_value(key, 1, expires_in_sec=600)
	# The request is usually rolled back after a block, so write the entry from a separate job.
	log("Blocked", doctype, name, details, user=user, alert=alert, detached=True)


def log(event, reference_doctype=None, reference_name=None, details=None, user=None, alert=False, detached=False):
	fields = {
		"user": user or frappe.session.user,
		"event": event,
		"reference_doctype": reference_doctype,
		"reference_name": str(reference_name) if reference_name else None,
		"details": details,
		"ip_address": getattr(frappe.local, "request_ip", None),
	}
	if detached and not frappe.flags.in_test:
		frappe.enqueue(write_log, queue="short", enqueue_after_commit=False, fields=fields, alert=alert)
	else:
		write_log(fields, alert)


def write_log(fields, alert=False):
	entry = frappe.get_doc({"doctype": LOG_DT, **fields})
	entry.flags.ignore_links = True
	entry.insert(ignore_permissions=True)
	if alert:
		_send_alert(fields)


def _send_alert(fields):
	settings = get_settings()
	if not settings or not settings.alert_emails:
		return
	what = f"{fields['reference_doctype']} {fields['reference_name']}" if fields.get("reference_doctype") else ""
	try:
		_sendmail(settings, fields, what)
	except Exception:
		# No outgoing email account etc.: the log entry is still written; never block the action.
		frappe.clear_last_message()
		frappe.log_error("Salary privacy alert not sent")


def _sendmail(settings, fields, what):
	frappe.sendmail(
		recipients=settings.alert_emails,
		subject=f"Salary privacy: {fields['event']} by {fields['user']}",
		message=(
			f"<p><b>{frappe.utils.escape_html(fields['event'])}</b> by {frappe.utils.escape_html(fields['user'])}"
			f" on {frappe.utils.get_url()}</p>"
			f"<p>{frappe.utils.escape_html(what)}<br>{frappe.utils.escape_html(fields.get('details') or '')}</p>"
			f"<p>IP: {frappe.utils.escape_html(fields.get('ip_address') or '-')} · {now_datetime()}</p>"
		),
	)


# ---------------------------------------------------------------- install


def ensure_setup():
	if not frappe.db.exists("Role", DEFAULT_VIEWER_ROLE):
		frappe.get_doc({"doctype": "Role", "role_name": DEFAULT_VIEWER_ROLE, "desk_access": 1}).insert(
			ignore_permissions=True
		)
	# A Single added by migrate has no saved values; store the field defaults once.
	saved = set(frappe.db.sql_list("select field from `tabSingles` where doctype = %s", SETTINGS))
	for df in frappe.get_meta(SETTINGS).fields:
		if df.default is not None and df.fieldname not in saved:
			frappe.db.set_single_value(SETTINGS, df.fieldname, df.default)
	clear_memo()
