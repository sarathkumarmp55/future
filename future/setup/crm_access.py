"""Sales team access: modules that follow the role profile, and the CRM roles.

Modules follow the role profile
	A Role Profile gets a "Modules" list (custom field `custom_modules`). When a user is saved, the
	modules of all their role profiles are the only ones left open on the User form; every other
	module is blocked. A profile with an empty list leaves the user's modules alone, so users
	without such a profile keep what HR set by hand. Frappe re-saves every user of a role profile
	when the profile is saved, so changing a profile's modules updates its users too.
	Blocking a module only hides it from navigation (frappe.utils.modules.is_module_visible);
	what a user may open is still decided by the roles' permissions.

CRM roles
	CRM Lead User, CRM Team Leader, CRM Sales Manager, CRM Accounts and CRM Admission, each with a
	role profile of the same name. They are created once, when missing; after that HR owns them
	(edit roles, modules and permissions in the desk). Permissions are only ever added, never
	removed, so a site's own changes survive every migrate.
"""

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

MODULES_FIELD = "custom_modules"

CUSTOM_FIELDS = {
	"Role Profile": [
		{
			"fieldname": MODULES_FIELD,
			"label": "Modules",
			"fieldtype": "Table MultiSelect",
			"options": "Role Profile Module",
			"insert_after": "role_profile",
			"description": "Users with this role profile see only these modules; all others are blocked "
			"on their User form automatically. Leave empty to leave users' modules alone.",
		}
	]
}

LEAD_MODULES = ["future", "Future Leads", "Future Admissions", "CRM"]

# role -> (standard roles in its profile, modules of its profile)
CRM_PROFILES = {
	"CRM Lead User": (["Sales User"], LEAD_MODULES),
	"CRM Team Leader": (["Sales User"], LEAD_MODULES),
	"CRM Sales Manager": (["Sales User"], LEAD_MODULES),
	"CRM Accounts": (["Accounts User"], [*LEAD_MODULES, "Future Payments", "Accounts"]),
	"CRM Admission": (["Sales User"], [*LEAD_MODULES, "Education"]),
}

READ = ["read", "report", "print", "email"]
REQUEST = [*READ, "write", "create"]
APPROVE = [*READ, "write", "submit"]
EXPORT = ["export"]
PTYPES = (
	"read",
	"write",
	"create",
	"delete",
	"submit",
	"cancel",
	"amend",
	"report",
	"export",
	"import",
	"share",
	"print",
	"email",
)

_SALES = {
	"Lead": REQUEST,
	"Opportunity": REQUEST,
	"Customer": ["read", "create", "write"],
	"Contact": REQUEST,
	"Address": REQUEST,
	"Discount Approval Log": REQUEST,
	"Payment Approval Log": REQUEST,
	"Student": READ,
	"Sales Invoice": READ,
	"Payment Entry": READ,
	"Program": ["read"],
}

# doctype -> rights, per CRM role. Delete is given to nobody (client sheet).
CRM_PERMISSIONS = {
	"CRM Lead User": _SALES,
	"CRM Team Leader": {**_SALES, "Discount Approval Log": [*REQUEST, "submit"]},
	"CRM Sales Manager": {**_SALES, "Discount Approval Log": [*REQUEST, "submit"]},
	"CRM Accounts": {
		"Lead": [*READ, *EXPORT],
		"Opportunity": [*READ, *EXPORT],
		"Customer": [*READ, *EXPORT],
		"Discount Approval Log": [*APPROVE, *EXPORT],
		"Payment Approval Log": [*APPROVE, *EXPORT],
		"Student": [*READ, *EXPORT],
		"Sales Invoice": [*READ, *EXPORT],
		"Payment Entry": [*READ, *EXPORT],
		"Program": ["read"],
	},
	"CRM Admission": {
		"Lead": [*READ, "write"],
		"Opportunity": READ,
		"Discount Approval Log": APPROVE,
		"Payment Approval Log": READ,
		"Student": READ,
		"Sales Invoice": READ,
		"Payment Entry": READ,
		"Program": ["read"],
	},
}


# ----------------------------------------------------------------------------- modules


def allowed_modules(role_profiles):
	"""Modules opened by `role_profiles`, or None when none of them lists modules."""
	allowed = set()
	for name in role_profiles:
		if not name or not frappe.db.exists("Role Profile", name):
			continue
		allowed.update(
			frappe.get_all(
				"Role Profile Module",
				filters={"parent": name, "parenttype": "Role Profile", "parentfield": MODULES_FIELD},
				pluck="module",
			)
		)
	return allowed or None


def apply_role_profile_modules(doc, method=None):
	"""User validate: block every module the user's role profiles do not list."""
	if not frappe.get_meta("Role Profile").has_field(MODULES_FIELD):
		return
	allowed = allowed_modules([row.role_profile for row in doc.get("role_profiles") or []])
	if allowed is None:
		return
	from frappe.utils.modules import get_blockable_module_names

	blocked = [m for m in get_blockable_module_names() if m not in allowed]
	doc.module_profile = None
	doc.set("block_modules", [{"module": m} for m in blocked])


# ----------------------------------------------------------------------------- setup


def ensure_setup():
	"""after_migrate / after_install: the Modules field, then the CRM roles, profiles and permissions."""
	create_custom_fields(CUSTOM_FIELDS, ignore_validate=True)
	frappe.clear_cache(doctype="Role Profile")
	for role, (base_roles, modules) in CRM_PROFILES.items():
		if not frappe.db.exists("Role", role):
			frappe.get_doc({"doctype": "Role", "role_name": role, "desk_access": 1}).insert(
				ignore_permissions=True
			)
		if not frappe.db.exists("Role Profile", role):
			profile = frappe.new_doc("Role Profile")
			profile.role_profile = role
			for r in [*base_roles, role]:
				if frappe.db.exists("Role", r):
					profile.append("roles", {"role": r})
			for m in modules:
				if frappe.db.exists("Module Def", m):
					profile.append(MODULES_FIELD, {"module": m})
			profile.insert(ignore_permissions=True)
	for role, doctypes in CRM_PERMISSIONS.items():
		for doctype, rights in doctypes.items():
			add_rights(doctype, role, rights)


def add_rights(doctype, role, rights):
	"""Give `role` the level-0 `rights` on `doctype` (Custom DocPerm); never takes any away."""
	from frappe.permissions import add_permission, update_permission_property

	if not frappe.db.exists("DocType", doctype):
		return
	existing = frappe.db.get_value(
		"Custom DocPerm",
		{"parent": doctype, "role": role, "permlevel": 0, "if_owner": 0},
		rights,
		as_dict=True,
	)
	if not existing:
		# A new rule starts with Frappe's defaults (e.g. export, share); keep only `rights`.
		name = add_permission(doctype, role, 0)
		if name:
			frappe.db.set_value("Custom DocPerm", name, {p: int(p in rights) for p in PTYPES})
		existing = {}
	for right in rights:
		if not existing.get(right):
			update_permission_property(doctype, role, 0, right, 1, validate=False)
