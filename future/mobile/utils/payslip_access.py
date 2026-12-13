"""Salary Slip isolation (Plan 4 PD9): outside HR, a user sees only their own submitted slips, on
every path.

Stock HRMS lets the Employee role read and print every Salary Slip (salary_slip.json), so without
these hooks isolation rests on each site's User Permissions, and HRMS's download_salary_slip takes
any name. frappe's hooks can only narrow what roles already allow (permissions.py
has_controller_permissions denies on the first falsy answer, None included on frappe 16; True
leaves stock permissions):

- has_permission (Salary Slip): the document paths. frappe.has_permission, so frappe.get_doc +
  check_permission, frappe.client.get, frappe.desk.form.load.getdoc, printview and
  frappe.utils.print_format.download_pdf (validate_print_permission), and HRMS
  download_salary_slip (through download_pdf).
- permission_query_conditions (Salary Slip): the list paths. frappe.get_list and everything on
  DatabaseQuery: frappe.client.get_list / get_count / get_value, frappe.desk.reportview (list,
  report view, counts, export), link search.
- permission_query_conditions (the slip's child tables, SLIP_CHILD_TABLES): earnings and
  deductions (Salary Detail), leave balances (Salary Slip Leave), timesheets (Salary Slip
  Timesheet) and loan repayments (Salary Slip Loan). A child table query (frappe.client.get_list("Salary Detail", parent="Salary
  Slip")) checks only the parent doctype's role permission and has no parent filter at all, so
  without these a user who may read Salary Slip reads every slip's rows, and (Salary Detail is
  shared) every Salary Structure's rows, formulas included.

Payslip admins keep stock permissions: HR User, HR Manager, system contexts (install, migrate,
patch) and Administrator, plus the roles a System Manager lists in HR App Settings
`payslip_admin_roles` (opt-in, e.g. Accounts User for a payroll accounts team). System Manager
and the routing admin roles are deliberately not admins here: seeing everyone's pay is narrower
than administering approver routing. Payroll processing by HR (Payroll Entry creating and
submitting slips; its background jobs run as the user who enqueued them) is unaffected.

Not covered by hooks (stock frappe/HRMS behaviour, out of hr_api's reach; see the README's
onboarding checklist): a slip explicitly shared with a user (shares bypass the controller hook), a
Document Share Key passed to printview, and HRMS script reports that query with frappe.qb (they
need the Salary Slip "report" permission, which Employee does not have on stock).

Edfuture salary privacy (future.hr.salary_privacy) is the authority on who sees other people's
pay: while it is active, in a web request, "sees every slip" means its unlocked custodian
(salary_privacy.can_view_all: Salary Viewer role, approved PIN, unlocked), not the payslip admin
roles. Frappe ANDs both apps' hooks, and salary privacy never lets HR User/HR Manager through, so
using the HR roles here would leave nobody but the employee able to open a slip. Outside web
requests salary privacy does not apply (payroll jobs run as the HR user who enqueued them), and
neither does this rule: the payslip admin roles decide there, as they do when privacy is off."""

import frappe
from frappe import _
from frappe.utils.caching import request_cache

from future.hr import salary_privacy
from future.mobile.utils.approvers import HR_ROLES, SYSTEM_FLAGS, _require_roles

DOCTYPE = "Salary Slip"
# Salary Slip Loan is filled by the Lending app's loans table (a custom field) where installed.
SLIP_CHILD_TABLES = ("Salary Detail", "Salary Slip Leave", "Salary Slip Timesheet", "Salary Slip Loan")
PAYSLIP_ADMIN_FIELD = "payslip_admin_roles"


@request_cache
def payslip_admin_roles() -> frozenset[str]:
	"""HR User and HR Manager plus the site's HR App Settings payslip_admin_roles, read once per
	request. HRAppSettings.on_update clears the cache."""
	try:
		extra = frappe.get_all(
			"HR App Routing Role",
			filters={"parenttype": "HR App Settings", "parentfield": PAYSLIP_ADMIN_FIELD},
			pluck="role",
		)
	except frappe.db.ProgrammingError as e:
		if not frappe.db.is_table_missing(e):  # code deployed, migrate not run yet
			raise
		extra = []
	return frozenset(HR_ROLES.union(r for r in extra if r))


def clear_payslip_admin_roles_cache() -> None:
	cache = getattr(frappe.local, "request_cache", None)
	if cache is not None:
		cache.pop(payslip_admin_roles.__wrapped__, None)


def is_payslip_admin(user: str | None = None) -> bool:
	"""Whether `user` (default: the session user) sees every slip: a system context,
	Administrator, or a payslip admin role."""
	user = user or frappe.session.user
	if user == "Administrator" or any(frappe.flags.get(flag) for flag in SYSTEM_FLAGS):
		return True
	return bool(payslip_admin_roles().intersection(frappe.get_roles(user)))


def sees_every_slip(user: str | None = None) -> bool:
	"""Whether `user` may see other employees' slips: a system context or Administrator; else,
	with salary privacy active in a web request, an unlocked salary privacy custodian; else a
	payslip admin (see the module docstring)."""
	user = user or frappe.session.user
	if user == "Administrator" or any(frappe.flags.get(flag) for flag in SYSTEM_FLAGS):
		return True
	if salary_privacy.active() and salary_privacy.in_request():
		return salary_privacy.can_view_all(user)
	return is_payslip_admin(user)


def ensure_salary_viewer_payslip_admin() -> None:
	"""after_install / after_migrate: the salary privacy viewer role (Salary Privacy Settings
	viewer_role, default Salary Viewer) is a payslip admin role, added once if missing, so
	custodians keep their access outside web requests too."""
	role = (
		frappe.db.get_single_value(salary_privacy.SETTINGS, "viewer_role")
		or salary_privacy.DEFAULT_VIEWER_ROLE
	)
	if not frappe.db.exists("Role", role):
		return
	settings = frappe.get_single("HR App Settings")
	if any(row.role == role for row in settings.get(PAYSLIP_ADMIN_FIELD) or []):
		return
	settings.append(PAYSLIP_ADMIN_FIELD, {"role": role})
	settings.flags.ignore_permissions = True
	settings.save()


@request_cache
def _employee_of(user: str) -> str | None:
	"""`user`'s Active Employee (get_session_employee's rule, for any user), once per request."""
	return frappe.db.get_value("Employee", {"user_id": user, "status": "Active"}, "name")


def has_permission(doc, ptype=None, user=None, **kwargs) -> bool:
	"""has_permission hook (Salary Slip): True (no objection: stock permissions decide; frappe 16
	reads None as a denial) for admins, else whether the
	slip is the user's own and submitted. Applies to every ptype, so a non-admin creates, edits
	and cancels no slip either."""
	user = user or frappe.session.user
	if sees_every_slip(user):
		return True
	employee = _employee_of(user)
	return bool(employee) and doc.get("employee") == employee and doc.get("docstatus") == 1


def _own_submitted_slips(employee: str) -> str:
	return (
		f"select `tab{DOCTYPE}`.name from `tab{DOCTYPE}` "
		f"where `tab{DOCTYPE}`.employee = {frappe.db.escape(employee)} and `tab{DOCTYPE}`.docstatus = 1"
	)


def query_conditions(user=None, doctype=None) -> str:
	"""permission_query_conditions hook (Salary Slip): "" for admins, else the user's own
	submitted slips ("1=0" without an Active Employee)."""
	user = user or frappe.session.user
	if sees_every_slip(user):
		return ""
	employee = _employee_of(user)
	if not employee:
		return "1=0"
	return f"(`tab{DOCTYPE}`.employee = {frappe.db.escape(employee)} and `tab{DOCTYPE}`.docstatus = 1)"


def child_query_conditions(user=None, doctype=None) -> str:
	"""permission_query_conditions hook for SLIP_CHILD_TABLES (`doctype` is the table queried):
	"" for admins, else only the rows of the user's own submitted slips (so no Salary Structure
	rows either)."""
	user = user or frappe.session.user
	if sees_every_slip(user):
		return ""
	employee = _employee_of(user)
	if not employee or doctype not in SLIP_CHILD_TABLES:
		return "1=0"
	table = f"`tab{doctype}`"
	return f"({table}.parenttype = '{DOCTYPE}' and {table}.parent in ({_own_submitted_slips(employee)}))"


# --- Onboarding / upgrade audit (Plan 4 I3)

# Permissions that change slips: a non-admin holding one is refused by has_permission all the same.
PAYROLL_PTYPES = ("create", "write", "submit", "cancel", "delete", "amend")
# Doctypes whose role permissions mean "runs payroll": Payroll Entry creates and submits the slips.
PAYROLL_DOCTYPES = (DOCTYPE, "Payroll Entry")
# Roles whose read of Salary Slip is the intended one (their own slips only).
SELF_SERVICE_ROLES = frozenset({"Employee", "Employee Self Service"})


@frappe.whitelist(methods=["GET"])
def audit_payslip_access() -> list[dict]:
	"""Roles that hold Salary Slip or Payroll Entry permissions but are not payslip admin roles
	(HR User, HR Manager, HR App Settings payslip_admin_roles). The Salary Slip hooks refuse such a
	role every slip but the user's own submitted ones, on every path, so on a site that gave payroll
	rights to e.g. Accounts Manager or a custom "Payroll Officer" role, payroll fails on payday (the
	Payroll Entry's slips cannot be created or submitted) and the desk shows them no slips. An
	onboarding / upgrade check (System Manager):
	    bench --site <site> execute future.mobile.utils.payslip_access.audit_payslip_access

	One row per role: {"role", "permissions": {doctype: [ptypes]}, "users": the enabled users
	holding it, "reason": one sentence}. The role permissions are the effective ones (Custom DocPerm
	when the site customised the doctype, else the DocType's own). The Employee and Employee Self
	Service roles reading their own slips are not findings."""
	_require_roles(("System Manager",))
	admins = payslip_admin_roles() | {"Administrator"}
	held: dict[str, dict[str, set[str]]] = {}
	for doctype in PAYROLL_DOCTYPES:
		for perm in frappe.get_meta(doctype).permissions:
			if not perm.role or perm.role in admins:
				continue
			ptypes = {p for p in (*PAYROLL_PTYPES, "read") if perm.get(p)}
			if doctype != DOCTYPE:
				ptypes.discard("read")  # reading a Payroll Entry shows no pay
			if ptypes:
				held.setdefault(perm.role, {}).setdefault(doctype, set()).update(ptypes)
	findings = []
	for role in sorted(held):
		permissions = {d: sorted(p) for d, p in held[role].items()}
		runs_payroll = any(set(p) & set(PAYROLL_PTYPES) for p in permissions.values())
		if not runs_payroll and role in SELF_SERVICE_ROLES:
			continue
		if runs_payroll:
			reason = _(
				"This role may run payroll, but it is not a payslip admin role, so its users cannot "
				"create, submit or cancel salary slips. Add it to payslip admin roles in HR App "
				"Settings, or give those users HR User or HR Manager."
			)
		else:
			reason = _(
				"This role may read salary slips, but it is not a payslip admin role, so its users "
				"see only their own. Add it to payslip admin roles in HR App Settings if they need "
				"everyone's."
			)
		findings.append(
			{
				"role": role,
				"permissions": permissions,
				"users": _enabled_users_with(role),
				"reason": reason,
			}
		)
	return findings


def _enabled_users_with(role: str) -> list[str]:
	users = frappe.get_all(
		"Has Role", filters={"role": role, "parenttype": "User"}, pluck="parent", distinct=True
	)
	return sorted(
		frappe.get_all(
			"User",
			filters={
				"name": ("in", [u for u in users if u not in ("Administrator", "Guest")] or [""]),
				"enabled": 1,
			},
			pluck="name",
		)
	)
