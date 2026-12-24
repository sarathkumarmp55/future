"""Who can see which Lead / Opportunity.

Salespeople compete with each other, so a record is private to the people
working it and to their line managers:

- Administrator and the roles in Lead Settings > "Roles that see all leads"
  (System Manager, Sales Manager by default) ........... everything
- Lead Manager (Team Heirarchy) ....................... own + their team leads + those team leads' users
- Team Lead (Team Heirarchy) .......................... own + their active team users
- Everyone else (Lead User) ........................... only records assigned to them
- Lead uploader role (Lead Settings) .................. also, read-only, the leads they uploaded
- Converted-lead roles (Lead Settings) ................ also, read-only, every lead and opportunity
  in a converted status (e.g. the Admission team once the sale is done)

"Own" means assigned to the user (`_assign`), or set as the record's
Team Lead / Lead Manager, or created by them while nobody is assigned. A creator
loses sight of a lead once it is handed to someone else, so leads moved from one
salesperson to another really move.

A Lead's current salesperson is its Lead User (`custom_lead_user`). Once that is set it
alone decides which salesperson sees the lead: `_assign` no longer counts, so when a lead
is re-assigned with "Assign To" the previous salesperson loses it even while their old
follow-up task is still open (they can still close that task from their ToDo list).
"""

import frappe

UNRESTRICTED_ROLES = {"System Manager", "Sales Manager"}

# custom_lead_user always holds the current salesperson: hand-overs, auto-assign and every new
# Lead User assignment (lead_management.on_todo_insert) update it. It is used instead of
# `_assign` because Frappe drops a user from `_assign` when their ToDo is Closed (completing a
# follow-up would take the lead away), and keeps the previous salesperson in `_assign` while
# their old ToDo is open (a re-assigned lead would stay visible to both).
LEAD_OWNER_FIELD = "custom_lead_user"
LEAD_PEOPLE_FIELDS = ("custom_team_leader", "custom_lead_manager_name")
OPPORTUNITY_PEOPLE_FIELDS = ("opportunity_owner",)


UPLOADER_ROLE = "Lead Uploader"
READ_ONLY = ("read", "print", "email", "report", "export")


def _lead_setting(field):
	cache = getattr(frappe.local, "future_lead_settings", None)
	if cache is None:
		cache = frappe.local.future_lead_settings = {}
	if field not in cache:
		cache[field] = frappe.db.get_single_value("Lead Settings", field)
	return cache[field]


def full_access_roles():
	roles = {r.strip() for r in (_lead_setting("full_access_roles") or "").splitlines() if r.strip()}
	return roles or UNRESTRICTED_ROLES


def is_uploader(user=None):
	role = _lead_setting("uploader_role") or UPLOADER_ROLE
	return role in frappe.get_roles(user or frappe.session.user)


def _lines(field):
	return [r.strip() for r in (_lead_setting(field) or "").splitlines() if r.strip()]


def converted_statuses(user=None):
	"""Lead statuses `user` may read on every lead (Lead Settings > Roles that see converted leads),
	or an empty list."""
	roles = set(_lines("converted_lead_roles"))
	if not roles or not roles & set(frappe.get_roles(user or frappe.session.user)):
		return []
	return _lines("converted_lead_statuses")


def is_unrestricted(user=None):
	user = user or frappe.session.user
	if user == "Administrator":
		return True
	return bool(full_access_roles() & set(frappe.get_roles(user)))


def _team_of(head, role):
	return frappe.db.sql_list(
		"""
		select tht.user
		from `tabTeam Heirarchy` th
		inner join `tabTeam Heirarchy Table` tht on tht.parent = th.name
		where th.user = %s and th.role = %s and ifnull(tht.active, 0) = 1 and ifnull(tht.user, '') != ''
		""",
		(head, role),
	)


def get_visible_users(user=None):
	"""Users whose records `user` may see, or None when `user` sees everything."""
	user = user or frappe.session.user
	if is_unrestricted(user):
		return None

	cache = getattr(frappe.local, "future_visibility_cache", None)
	if cache is None:
		cache = frappe.local.future_visibility_cache = {}
	if user in cache:
		return cache[user]

	users = {user}
	team_leads = _team_of(user, "Lead Manager")
	users.update(team_leads)
	for tl in team_leads:
		users.update(_team_of(tl, "Team Lead"))
	users.update(_team_of(user, "Team Lead"))

	cache[user] = users
	return users


def _quote_json_member(user):
	"""LIKE pattern matching `"user"` inside a JSON list (the quotes stop a@x.com matching aa@x.com)."""
	escaped = user.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
	return frappe.db.escape(f'%"{escaped}"%')


def record_condition(table, users, people_fields=(), owner_field=None):
	"""SQL condition limiting `table` (e.g. "`tabLead`" or an alias) to records of `users`.

	With `owner_field`, a record whose owner field is set belongs to that user only; `_assign`
	and the creator count just for records where it is still empty."""
	if not users:
		return "1 = 0"

	in_list = ", ".join(frappe.db.escape(u) for u in sorted(users))
	loose = [f"{table}.`_assign` like {_quote_json_member(u)}" for u in sorted(users)]
	loose.append(f"({table}.`owner` in ({in_list}) and ifnull({table}.`_assign`, '') in ('', '[]'))")
	parts = [f"{table}.`{field}` in ({in_list})" for field in people_fields]
	if owner_field:
		parts.append(f"{table}.`{owner_field}` in ({in_list})")
		parts.append(f"(ifnull({table}.`{owner_field}`, '') = '' and ({' or '.join(loose)}))")
	else:
		parts += loose
	return "(" + " or ".join(parts) + ")"


def lead_condition(table="`tabLead`", user=None):
	"""Condition for raw SQL on Lead; None when the user sees everything."""
	users = get_visible_users(user)
	if users is None:
		return None
	return record_condition(table, users, LEAD_PEOPLE_FIELDS, LEAD_OWNER_FIELD)


def can_see(doc, users, people_fields=(), owner_field=None):
	if users is None:
		return True
	if doc.get("__islocal") or doc.is_new():
		return True
	if any(doc.get(f) in users for f in people_fields):
		return True
	if owner_field and doc.get(owner_field):
		return doc.get(owner_field) in users
	assigned = set(frappe.parse_json(doc.get("_assign") or "[]") or [])
	if assigned & users:
		return True
	if any(doc.get(f) in users for f in people_fields):
		return True
	return doc.get("owner") in users and not assigned


# ----------------------------------------------------------------------------- hooks


def lead_query_conditions(user=None):
	user = user or frappe.session.user
	condition = lead_condition("`tabLead`", user)
	if condition and is_uploader(user):
		# uploaders keep their own uploads in lists and reports; editing still follows the hierarchy
		condition = f"({condition} or `tabLead`.`owner` = {frappe.db.escape(user)})"
	if condition:
		# e.g. the Admission team: every lead whose sale is done, read only (lead_has_permission)
		condition = _with_converted(condition, "`tabLead`", user)
	return condition or ""


def lead_has_permission(doc, ptype=None, user=None, debug=False):
	# frappe treats a falsy return as "deny", so always answer True/False explicitly.
	user = user or frappe.session.user
	if can_see(doc, get_visible_users(user), LEAD_PEOPLE_FIELDS, LEAD_OWNER_FIELD):
		return True
	if (ptype or "read") in READ_ONLY and doc.get("owner") == user and is_uploader(user):
		return True
	return _converted_read(doc, ptype, user)


def _with_converted(condition, table, user):
	"""`condition` widened to every record of `table` in a converted status, for the converted-lead
	roles (e.g. the Admission team); lead/opportunity_has_permission keep that read only."""
	statuses = converted_statuses(user)
	if not statuses:
		return condition
	in_list = ", ".join(frappe.db.escape(s) for s in statuses)
	return f"({condition} or {table}.`status` in ({in_list}))"


def _converted_read(doc, ptype, user):
	return bool(
		(ptype or "read") in READ_ONLY and doc.get("status") and doc.get("status") in converted_statuses(user)
	)


def opportunity_query_conditions(user=None):
	users = get_visible_users(user)
	if users is None:
		return ""
	condition = record_condition("`tabOpportunity`", users, OPPORTUNITY_PEOPLE_FIELDS)
	return _with_converted(condition, "`tabOpportunity`", user)


def opportunity_has_permission(doc, ptype=None, user=None, debug=False):
	if can_see(doc, get_visible_users(user), OPPORTUNITY_PEOPLE_FIELDS):
		return True
	return _converted_read(doc, ptype, user)


# ----------------------------------------------------------------------------- contacts & addresses
#
# ERPNext links a Contact to every Lead. Without this, any Sales User could
# read every lead's name and phone number from the Contact list.


def _linked_condition(parent_doctype, table, user):
	users = get_visible_users(user)
	if users is None:
		return ""
	visible_leads = record_condition("l", users, LEAD_PEOPLE_FIELDS, LEAD_OWNER_FIELD)
	return f"""(not exists (
			select 1 from `tabDynamic Link` dl
			where dl.parent = {table}.name and dl.parenttype = '{parent_doctype}' and dl.link_doctype = 'Lead')
		or exists (
			select 1 from `tabDynamic Link` dl inner join `tabLead` l on l.name = dl.link_name
			where dl.parent = {table}.name and dl.parenttype = '{parent_doctype}' and dl.link_doctype = 'Lead'
			and {visible_leads}))"""


def _linked_visible(doc, user):
	users = get_visible_users(user)
	if users is None or doc.is_new():
		return True
	leads = [l.link_name for l in doc.get("links") or [] if l.link_doctype == "Lead"]
	if not leads:
		return True
	return any(
		can_see(frappe.get_doc("Lead", lead), users, LEAD_PEOPLE_FIELDS, LEAD_OWNER_FIELD)
		for lead in leads
		if frappe.db.exists("Lead", lead)
	)


def contact_query_conditions(user=None):
	return _linked_condition("Contact", "`tabContact`", user)


def contact_has_permission(doc, ptype=None, user=None, debug=False):
	return _linked_visible(doc, user)


def address_query_conditions(user=None):
	return _linked_condition("Address", "`tabAddress`", user)


def address_has_permission(doc, ptype=None, user=None, debug=False):
	return _linked_visible(doc, user)


# ----------------------------------------------------------------------------- lead hand-overs
#
# A hand-over lists lead names, so it is private like the leads: visible to the
# people who made or requested it and to their heads.


def handover_query_conditions(user=None):
	users = get_visible_users(user)
	if users is None:
		return ""
	in_list = ", ".join(frappe.db.escape(u) for u in sorted(users))
	return (
		f"(`tabLead Handover`.owner in ({in_list}) or `tabLead Handover`.requested_by in ({in_list}) "
		f"or `tabLead Handover`.handed_over_by in ({in_list}))"
	)


def handover_has_permission(doc, ptype=None, user=None, debug=False):
	users = get_visible_users(user)
	if users is None or doc.is_new():
		return True
	return bool({doc.owner, doc.get("requested_by"), doc.get("handed_over_by")} & users)


# ----------------------------------------------------------------------------- owner-scoped money documents
#
# Discount approvals, refund and transfer requests name students and amounts. Their
# makers and the makers' heads see them; Sales / System Managers see all.


def _sees_all_money_documents(user=None):
	"""Accounts, and the converted-lead roles (Admission's final discount approval)."""
	roles = set(frappe.get_roles(user or frappe.session.user))
	return bool({"Accounts Manager", "Accounts User", *_lines("converted_lead_roles")} & roles)


def owner_query_conditions(doctype, user=None):
	users = get_visible_users(user)
	if users is None:
		return ""
	if _sees_all_money_documents(user):
		return ""
	in_list = ", ".join(frappe.db.escape(u) for u in sorted(users))
	return f"`tab{doctype}`.owner in ({in_list})"


def owner_has_permission(doc, ptype=None, user=None, debug=False):
	users = get_visible_users(user)
	if users is None or doc.is_new():
		return True
	if _sees_all_money_documents(user):
		return True
	return doc.owner in users


def discount_log_query_conditions(user=None):
	return owner_query_conditions("Discount Approval Log", user)


def refund_query_conditions(user=None):
	return owner_query_conditions("Fee Refund Request", user)


def transfer_query_conditions(user=None):
	return owner_query_conditions("Fee Transfer Request", user)
