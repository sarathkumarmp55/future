"""Performance, Goals, MRF, Job Openings and Referrals: settings, feature switches, who is who, and the after_migrate seeding."""

import frappe
from frappe import _
from frappe.utils import cint, cstr, flt

from future.hr import hod as hod_lookup

SETTINGS = "Future HR Settings"
FEATURES = ("performance", "goals", "mrf", "jobs", "referrals")
HR_ROLES = ("HR Manager", "HR User")
# the Future HR Settings fields of this feature (their defaults apply when nothing is stored)
OWNED = (
	"performance_enabled",
	"goals_enabled",
	"mrf_enabled",
	"jobs_enabled",
	"referrals_enabled",
	"website_jobs_enabled",
	"performance_management_role",
	"mrf_requester_role",
	"appraisal_quantitative_weight",
	"appraisal_reminder_days",
	"appraisal_show_appraiser_before_completed",
	"goal_setter_roles",
	"goal_rm_hod_assign",
	"goal_management_hods_only",
	"goal_weight_rule",
	"goal_amber_gap",
	"goal_update_reminder_day",
	"mrf_verifier_role",
	"mrf_director_approval",
	"mrf_hr_department",
)
DEFAULT_TAT_RULES = (("Executive", 30), ("Associate Manager", 30), ("Managerial", 90))
TEMPLATE = "Appraisal Scorecard Template"
# the doctypes the management role reads (rule added for the role named in settings)
MANAGED = ("Performance Appraisal",)
MANAGEMENT_RIGHTS = ("read", "report", "print")


def _typed(df, value):
	if df.fieldtype in ("Int", "Check"):
		return cint(value)
	if df.fieldtype in ("Float", "Percent", "Currency"):
		return flt(value)
	return value


def settings() -> frappe._dict:
	"""The settings (not cached, so a saved change applies at once). A site whose settings were saved
	before these fields existed has no stored value for them, so a missing value falls back to the
	field's default from the doctype."""
	conf = frappe._dict(frappe.get_single(SETTINGS).as_dict())
	stored = frappe.db.get_singles_dict(SETTINGS)
	for df in frappe.get_meta(SETTINGS).fields:
		if df.fieldname not in OWNED:
			continue
		if stored.get(df.fieldname) in (None, ""):
			conf[df.fieldname] = _typed(df, df.default) if df.default not in (None, "") else None
		else:
			conf[df.fieldname] = _typed(df, conf.get(df.fieldname))
	return conf


def require_enabled(feature: str) -> None:
	"""PermissionError (HTTP 403) "Not enabled" unless the feature's switch is on."""
	if feature not in FEATURES:
		raise ValueError(f"Unknown feature: {feature}")
	if not cint(settings().get(f"{feature}_enabled")):
		frappe.throw(_("Not enabled"), frappe.PermissionError)


def _roles(user: str | None) -> set[str]:
	return set(frappe.get_roles(user or frappe.session.user))


def is_hr(user: str | None = None) -> bool:
	user = user or frappe.session.user
	return user == "Administrator" or bool(_roles(user) & set(HR_ROLES))


def is_management(user: str | None = None) -> bool:
	role = settings().performance_management_role
	return bool(role) and role in _roles(user)


def _active(employee: str | None) -> bool:
	return bool(employee) and frappe.db.get_value("Employee", employee, "status") == "Active"


def appraiser_for(employee: str) -> str | None:
	"""The employee's Active reporting manager; else the Active HOD of their department, walking up the
	department tree past departments with no Active HOD (or whose HOD is the employee). Never the
	employee themself."""
	row = frappe.db.get_value("Employee", employee, ["reports_to", "department"], as_dict=True)
	if not row:
		return None
	if row.reports_to and row.reports_to != employee and _active(row.reports_to):
		return row.reports_to
	own = hod_lookup.own_hod(employee)
	if own and _active(own):
		return own
	department, seen = row.department, set()
	while department and department not in seen:
		seen.add(department)
		dept = frappe.db.get_value(
			"Department", department, ["custom_hod", "parent_department"], as_dict=True
		)
		if not dept:
			break
		if dept.custom_hod and dept.custom_hod != employee and _active(dept.custom_hod):
			return dept.custom_hod
		department = dept.parent_department
	return None


def template_for(designation: str | None) -> str | None:
	"""The enabled scorecard template listing this designation."""
	if not designation:
		return None
	rows = frappe.get_all(
		"Scorecard Template Designation",
		filters={"parenttype": TEMPLATE, "designation": designation},
		pluck="parent",
	)
	enabled = rows and frappe.get_all(TEMPLATE, filters={"name": ("in", rows), "enabled": 1}, pluck="name")
	return enabled[0] if enabled else None


# after_migrate


def ensure_roles() -> None:
	"""The management and MRF requester roles named in settings (defaults when unset), and the
	management role's read access to Performance Appraisal."""
	conf = settings()
	for role in (conf.performance_management_role, conf.mrf_requester_role):
		ensure_role(role)
	ensure_management_access(conf.performance_management_role)


def ensure_role(role: str | None) -> None:
	if role and not frappe.db.exists("Role", role):
		frappe.get_doc({"doctype": "Role", "role_name": role, "desk_access": 1}).insert(
			ignore_permissions=True
		)


def ensure_management_access(role: str | None) -> None:
	"""A Custom DocPerm (read, report, print; level 0) on each MANAGED doctype for the role named in
	settings, so the management role is whatever HR names, not one fixed in the DocType. The first
	custom rule copies the standard rules (Frappe then reads the custom ones only). A role named
	earlier keeps its rule: it may be in use for something else."""
	from frappe.permissions import setup_custom_perms

	if not role:
		return
	ensure_role(role)
	for doctype in MANAGED:
		setup_custom_perms(doctype)
		name = frappe.db.get_value(
			"Custom DocPerm", {"parent": doctype, "role": role, "permlevel": 0, "if_owner": 0}
		)
		if name:
			frappe.db.set_value("Custom DocPerm", name, {f: 1 for f in MANAGEMENT_RIGHTS})
		else:
			frappe.get_doc(
				{
					"doctype": "Custom DocPerm",
					"parent": doctype,
					"parenttype": "DocType",
					"parentfield": "permissions",
					"role": role,
					"permlevel": 0,
					**{f: 1 for f in MANAGEMENT_RIGHTS},
				}
			).insert(ignore_permissions=True)
		frappe.clear_cache(doctype=doctype)


def _clean_location(value) -> str:
	"""Whitespace (non-breaking spaces too) trimmed and runs of it made one space."""
	return " ".join(cstr(value).replace("\u00a0", " ").split())


def seed_work_locations() -> None:
	"""One Work Location per distinct (cleaned) Employee.custom_work_location not yet in the master. A
	value that cannot be made one is logged and skipped: odd employee data never fails a migrate."""
	values = frappe.db.sql_list(
		"select distinct custom_work_location from tabEmployee where ifnull(custom_work_location, '') != ''"
	)
	for location in dict.fromkeys(filter(None, map(_clean_location, values))):
		if frappe.db.exists("Work Location", location):
			continue
		frappe.db.savepoint("seed_work_location")
		try:
			frappe.get_doc({"doctype": "Work Location", "location": location, "enabled": 1}).insert(
				ignore_permissions=True
			)
		except Exception:  # noqa: BLE001 - odd employee data never fails a migrate
			frappe.db.rollback(save_point="seed_work_location")
			frappe.log_error(title=f"Performance: could not seed Work Location {location!r}")


def seed_tat_rules() -> None:
	"""Fill an empty MRF TAT table with the default category rows (no designation). A table that
	already has rows is left alone. Written directly: saving the Single would store unset numbers as 0."""
	filters = {"parent": SETTINGS, "parenttype": SETTINGS, "parentfield": "mrf_tat_rules"}
	if frappe.db.exists("MRF TAT Rule", filters):
		return
	for idx, (category, days) in enumerate(DEFAULT_TAT_RULES, 1):
		frappe.get_doc(
			{"doctype": "MRF TAT Rule", "category": category, "days": days, "idx": idx, **filters}
		).db_insert()
	frappe.clear_document_cache(SETTINGS, SETTINGS)


def store_defaults() -> None:
	"""Store the default of every owned setting with no stored value, so Desk shows what applies."""
	stored = frappe.db.get_singles_dict(SETTINGS)
	for df in frappe.get_meta(SETTINGS).fields:
		if df.fieldname in OWNED and df.default not in (None, "") and stored.get(df.fieldname) in (None, ""):
			frappe.db.set_single_value(SETTINGS, df.fieldname, df.default)
	if not stored.get("goal_setter_roles"):
		role = stored.get("performance_management_role") or "Management"
		frappe.db.set_single_value(SETTINGS, "goal_setter_roles", f"HR Manager\n{role}")
	frappe.clear_document_cache(SETTINGS, SETTINGS)


def after_migrate() -> None:
	store_defaults()
	ensure_roles()
	seed_work_locations()
	seed_tat_rules()
