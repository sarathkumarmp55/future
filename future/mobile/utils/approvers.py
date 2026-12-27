"""Who may approve an employee's leave, by HRMS's own definition, and the guard that keeps
`Leave Application.leave_approver` within it.

`leave_approver` is a permlevel-0 field the Employee role can write (desk, REST), and HRMS never
checks it server-side. Trusting it alone would let an employee route their leave to themselves or
to a colleague and have it approved. So hr_api checks the routing against the approvers HRMS
offers for that employee (Employee.leave_approver plus the leave approvers of the employee's
department and its parent departments).

That set is only trustworthy if employees cannot edit it either. HRMS's "Employee Self Service"
role writes the user's own Employee record at permlevel 0, where leave_approver, department and
reports_to live, and HRMS's Employee on_update (update_approver_role) then grants the Leave
Approver role to whoever is named. Plain HRMS has the same exposure through the desk. The
Employee validate hook below closes it on every path (desk, REST, hr_api), because it is a
doc_event rather than an endpoint check.

Departments feed the set too (their approver tables, and their place in the tree, since
approvers are inherited from parent departments). Stock ERPNext gives the non-HR "Academics
User" role write, create and delete on Department, so hr_api keeps those HR-only as well,
whatever role permissions a site grants, on every path that can change them:
- the Department validate hook: approver tables, parent, disabled, and the nested-set position
  (lft, rgt, old_parent), which HRMS reads directly to find parent departments;
- a Department Approver hook for rows saved or deleted on their own (REST
  /api/resource/Department Approver, frappe.client.save), which never run the Department hook;
- Department before_rename and after_rename hooks against merging, which moves Employee.department
  links in SQL and re-parents child departments without any validate hook. after_rename is the one
  that always runs: `rename(validate_rename=False)` skips before_rename.

Sites whose HR staff hold a custom role instead of HR User / HR Manager list it in HR App Settings
(routing_admin_roles); `_is_privileged` adds those roles to the stock set.

When HR changes routing (an Employee's leave approver or department, or a department's leave
approvers, parent or disabled flag), open drafts routed to someone who is no longer one of the
employee's approvers would drop out of every queue. `reroute_open_leave` moves them to the
employee's current default approver.

Shift Requests are routed the same way, by HRMS's own narrower rule (Plan 3 D4): the approver must
be Employee.shift_request_approver or a shift approver of the employee's own department, with no
parent departments (ShiftRequest.validate_approver). The same routing edits re-route their open
drafts (`reroute_open_shift`). Their `status` is permlevel 0, so the Shift Request validate hook
keeps it the approver's decision (validate_shift_request_status, D5).

Expense Claims are routed by HRMS's leave-like rule (Plan 4 PD3): Employee.expense_approver plus
the expense approvers of the employee's department and its parent departments, which is what HRMS
offers (hrms.api.get_expense_approval_details). HRMS never checks `expense_approver` server-side,
so validate_expense_approver keeps it within that set, and guard_expense_approval_status keeps
`approval_status` (permlevel 1, which every Expense Approver may write on every claim) the
decision of the employee's legitimate approver. The same routing edits re-route open claims
(`reroute_open_claims`)."""

from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass

import frappe
import frappe.share
from frappe import _
from frappe.utils import cint, flt
from frappe.utils.caching import request_cache
from frappe.utils.nestedset import get_root_of
from hrms.api import get_department_approvers
from hrms.hr.doctype.leave_application.leave_application import get_leave_approver

from future.mobile.utils.session import get_session_employee

HR_ROLES = {"HR User", "HR Manager"}
# Roles that may route a Leave Application to anyone (desk administration).
REASSIGN_ROLES = HR_ROLES | {"System Manager"}
LEAVE_APPROVER_ROLE = "Leave Approver"
AUDIT_ROLES = ("System Manager", "HR Manager")
# Employee fields that decide who approves what for that employee.
EMPLOYEE_ROUTING_FIELDS = (
	"leave_approver",
	"expense_approver",
	"shift_request_approver",
	"department",
	"reports_to",
	"user_id",
	# Future Connect approval chain levels 1 to 4 (connect.chain; the last level is reports_to), and the
	# per-employee HOD (future.hr.hod).
	"custom_hod",
	"custom_approval_level_1",
	"custom_approval_level_2",
	"custom_approval_level_3",
	"custom_approval_level_4",
)
# System contexts without a meaningful session user. Not in_import: Data Import runs as a real
# user, so the role check below decides (HR imports pass; a non-HR importer must not).
SYSTEM_FLAGS = ("in_install", "in_migrate", "in_patch")
# Department child tables (HRMS custom fields, all of type Department Approver) and structure.
DEPARTMENT_APPROVER_TABLES = ("leave_approvers", "expense_approvers", "shift_request_approver")
DEPARTMENT_STRUCTURE_FIELDS = ("parent_department", "disabled")
# The nested-set position. HRMS finds parent departments by lft/rgt alone, and NestedSet only
# recomputes them when the parent changes (or both are 0), so client-sent values would stick.
DEPARTMENT_TREE_FIELDS = ("lft", "rgt", "old_parent")
# Employee and Department fields whose change can leave an open draft with an illegitimate approver.
EMPLOYEE_LEAVE_ROUTING_FIELDS = ("leave_approver", "department")
EMPLOYEE_SHIFT_ROUTING_FIELDS = ("shift_request_approver", "department")
EXPENSE_ROUTING_FIELDS = ("expense_approver", "department")
# The Department approver table (Department Approver parentfield) of each routing.
LEAVE_APPROVER_TABLE = "leave_approvers"
SHIFT_APPROVER_TABLE = "shift_request_approver"
EXPENSE_APPROVER_TABLE = "expense_approvers"
EXPENSE_APPROVER_ROLE = "Expense Approver"
# Stored in English on the re-routed request; the request timeline translates it when read
# (LeaveKind / ShiftKind system_comments).
REROUTED_COMMENT = "Re-routed to the employee's current leave approver"
SHIFT_REROUTED_COMMENT = "Re-routed to the employee's current shift approver"
REROUTED_CLAIM_COMMENT = "Re-routed to the employee's current expense approver"
REROUTE_SAVEPOINT = "hr_api_reroute"


def legitimate_leave_approvers(employee: str | None) -> set[str]:
	"""Users HRMS offers as leave approvers for `employee` (cf. hrms.api.get_leave_approval_details)."""
	if not employee:
		return set()
	row = frappe.db.get_value("Employee", employee, ["leave_approver", "department"], as_dict=True)
	if not row:
		return set()
	approvers = {a.name for a in get_department_approvers(row.department, LEAVE_APPROVER_TABLE)}
	if row.leave_approver:
		approvers.add(row.leave_approver)
	return approvers


def legitimate_expense_approvers(employee: str | None) -> set[str]:
	"""Users HRMS offers as expense approvers for `employee` (PD3; hrms.api.get_expense_approval_details):
	Employee.expense_approver plus the expense approvers of the employee's department and its
	enabled parent departments."""
	if not employee:
		return set()
	row = frappe.db.get_value("Employee", employee, ["expense_approver", "department"], as_dict=True)
	if not row:
		return set()
	approvers = {a.name for a in get_department_approvers(row.department, EXPENSE_APPROVER_TABLE)}
	if row.expense_approver:
		approvers.add(row.expense_approver)
	return approvers


def legitimate_shift_approvers(employee: str | None) -> set[str]:
	"""Users HRMS accepts as `approver` of `employee`'s Shift Requests (D4): exactly what
	ShiftRequest.validate_approver accepts, Employee.shift_request_approver plus the shift approvers
	of the employee's own department (no parent departments, no disabled check)."""
	if not employee:
		return set()
	row = frappe.db.get_value("Employee", employee, ["shift_request_approver", "department"], as_dict=True)
	if not row:
		return set()
	approvers = set(department_shift_approvers(row.department))
	if row.shift_request_approver:
		approvers.add(row.shift_request_approver)
	return approvers


def department_shift_approvers(department: str | None) -> list[str]:
	"""The users of `department`'s own shift approver rows, in row order (as HRMS reads them: by
	parent and parentfield)."""
	if not department:
		return []
	return [
		user
		for user in frappe.get_all(
			"Department Approver",
			filters={"parent": department, "parentfield": SHIFT_APPROVER_TABLE},
			order_by="idx asc",
			pluck="approver",
		)
		if user
	]


def default_shift_approver(employee: str | None) -> str | None:
	"""Who a new Shift Request of `employee` goes to: Employee.shift_request_approver, else the
	shift approver rows of the employee's own department in order, never the employee's own user
	(Plan 4 I2: a request routed to its applicant waits forever); None when nobody else is left."""
	if not employee:
		return None
	row = frappe.db.get_value(
		"Employee", employee, ["shift_request_approver", "department", "user_id"], as_dict=True
	)
	if not row:
		return None
	candidates = [row.shift_request_approver, *department_shift_approvers(row.department)]
	return next((user for user in candidates if user and user != row.user_id), None)


def is_hr(user: str) -> bool:
	return bool(HR_ROLES.intersection(frappe.get_roles(user)))


def applicant_user(employee: str | None) -> str | None:
	"""The User of `employee` (Employee.user_id): a request is never routed to its own applicant,
	whose queue leaves it out and who may not decide it (Plan 4 I2)."""
	return (employee and frappe.db.get_value("Employee", employee, "user_id")) or None


# --- Where a user is named as an approver (bootstrap's is_approver, the shift Approvals segment)

# Employee fields that name an approver (HRMS routes leave, expenses and shift requests by them).
APPROVER_FIELDS = ("leave_approver", "expense_approver", "shift_request_approver")
_SHARED_LOOKUPS = "hr_api_approver_lookups"


@contextmanager
def shared_approver_lookups():
	"""Within this block each lookup below runs at most once per user. bootstrap asks the same
	questions twice (the shift Approvals segment, then is_approver), on every app start.

	Scoped to the block rather than frappe's request_cache: that cache lives as long as
	frappe.local (a whole test run, a console session), while routing may change in between."""
	outer = getattr(frappe.local, _SHARED_LOOKUPS, None)
	if outer is None:
		setattr(frappe.local, _SHARED_LOOKUPS, {})
	try:
		yield
	finally:
		if outer is None:
			delattr(frappe.local, _SHARED_LOOKUPS)


def _shared(key: tuple, lookup: Callable[[], object]):
	shared = getattr(frappe.local, _SHARED_LOOKUPS, None)
	if shared is None:
		return lookup()
	if key not in shared:
		shared[key] = lookup()
	return shared[key]


def named_on_employee(user: str, field: str) -> bool:
	"""An Active Employee names `user` in `field` (one of APPROVER_FIELDS)."""
	return _shared(
		("employee", user, field),
		lambda: bool(frappe.db.exists("Employee", {field: user, "status": "Active"})),
	)


def department_approver_tables(user: str) -> frozenset[str]:
	"""The Department approver tables (Department Approver parentfield) that list `user`."""
	return _shared(
		("department", user),
		lambda: frozenset(
			frappe.get_all(
				"Department Approver", filters={"approver": user}, pluck="parentfield", distinct=True
			)
		),
	)


def is_named_approver(user: str) -> bool:
	"""Some Employee or Department names `user` as an approver of any kind (leave, expense, shift),
	or `user` holds a level of some employee's approval chain (connect.chain)."""
	return (
		any(named_on_employee(user, field) for field in APPROVER_FIELDS)
		or bool(department_approver_tables(user))
		or _chain().is_chain_approver(user)
	)


def _chain():
	"""future.mobile.connect.chain (imported late: it imports this module)."""
	from future.mobile.connect import chain

	return chain


def is_shift_approver(user: str) -> bool:
	"""`user` is some Active Employee's shift_request_approver or in a Department's shift approver
	table: whom HRMS routes shift requests to (D4; HRMS has no shift approver role)."""
	return named_on_employee(user, "shift_request_approver") or (
		SHIFT_APPROVER_TABLE in department_approver_tables(user)
	)


def _legitimate(legitimate: Callable[[str], set[str]], employee: str, cache: dict | None) -> set[str]:
	"""legitimate(employee), through the caller's per-listing `cache` (employee -> approvers) when
	one is given."""
	if cache is None:
		return legitimate(employee)
	if employee not in cache:
		cache[employee] = legitimate(employee)
	return cache[employee]


def hr_may_open(user: str, doctype: str, doc) -> bool:
	"""The HR-by-role path to a request: an HR role, and frappe's own read check on it (role
	permissions, User Permissions, shares). The role alone would let an HR user restricted to one
	company or employee open every other request's detail, timeline and context. `doc` is a loaded
	row; one without a name (a bare row in a unit check) gets frappe's doctype-level check."""
	return is_hr(user) and bool(
		frappe.has_permission(doctype, "read", doc=doc.get("name") or None, user=user)
	)


def hr_readable(user: str, doctype: str, names) -> set[str]:
	"""hr_may_open for many rows at once: the `names` an HR `user` may read, in one frappe.get_list
	query (role permissions, User Permissions, shares) instead of one document load per row. Empty
	for a user without an HR role, and for no names."""
	names = [n for n in names if n]
	if not names or not is_hr(user):
		return set()
	return set(
		frappe.get_list(
			doctype, filters={"name": ("in", names)}, pluck="name", limit_page_length=0, user=user
		)
	)


def can_decide_leave(user: str, doc, cache: dict | None = None) -> bool:
	"""HR decides any request it may read (hr_may_open); anyone else as approver_decides_leave.

	`cache` (employee -> approvers), when given, is shared across calls by the caller, e.g. one
	queue listing; it is never kept beyond that.

	A request in the approval chain (connect.chain): its current level's approver, or HR Manager /
	System Manager on their behalf (chain.can_act)."""
	if _chain().is_chain_doc(doc, "Leave Application"):
		return _chain().can_act(user, doc, "Leave Application")
	return hr_may_open(user, "Leave Application", doc) or approver_decides_leave(user, doc, cache)


def approver_decides_leave(user: str, doc, cache: dict | None = None) -> bool:
	"""The approver's path to a leave request: the Leave Approver role, one of the employee's
	legitimate approvers, on a request routed to one of them too. In the approval chain: the
	current level's approver (chain.is_current_approver)."""
	if _chain().is_chain_doc(doc, "Leave Application"):
		return _chain().is_current_approver(user, doc, "Leave Application")
	if LEAVE_APPROVER_ROLE not in frappe.get_roles(user):
		return False
	legitimate = _legitimate(legitimate_leave_approvers, doc.employee, cache)
	return user in legitimate and doc.leave_approver in legitimate


def can_decide_shift(user: str, doc, cache: dict | None = None) -> bool:
	"""HR decides any Shift Request it may read (hr_may_open); anyone else as
	approver_decides_shift (`cache` as in can_decide_leave)."""
	return hr_may_open(user, "Shift Request", doc) or approver_decides_shift(user, doc, cache)


def approver_decides_shift(user: str, doc, cache: dict | None = None) -> bool:
	"""The approver's path to a Shift Request: one of the employee's legitimate shift approvers (D4;
	HRMS has no shift approver role), on a request routed to one of them too."""
	legitimate = _legitimate(legitimate_shift_approvers, doc.employee, cache)
	return user in legitimate and doc.approver in legitimate


def can_decide_expense(user: str, doc, cache: dict | None = None) -> bool:
	"""HR decides any Expense Claim it may read (hr_may_open); anyone else as
	approver_decides_expense (`cache` as in can_decide_leave); in the approval chain as
	can_decide_leave."""
	if _chain().is_chain_doc(doc, "Expense Claim"):
		return _chain().can_act(user, doc, "Expense Claim")
	return hr_may_open(user, "Expense Claim", doc) or approver_decides_expense(user, doc, cache)


def approver_decides_expense(user: str, doc, cache: dict | None = None) -> bool:
	"""The approver's path to an Expense Claim: the Expense Approver role, one of the employee's
	legitimate expense approvers (PD3), on a claim routed to one of them too. In the approval chain:
	the current level's approver (chain.is_current_approver)."""
	if _chain().is_chain_doc(doc, "Expense Claim"):
		return _chain().is_current_approver(user, doc, "Expense Claim")
	if EXPENSE_APPROVER_ROLE not in frappe.get_roles(user):
		return False
	legitimate = _legitimate(legitimate_expense_approvers, doc.employee, cache)
	return user in legitimate and doc.expense_approver in legitimate


@request_cache
def routing_admin_roles() -> frozenset[str]:
	"""The stock roles that administer approver routing plus the site's own (HR App Settings
	routing_admin_roles), read once per request. HRAppSettings.on_update clears the cache."""
	try:
		extra = frappe.get_all(
			"HR App Routing Role",
			filters={"parenttype": "HR App Settings", "parentfield": "routing_admin_roles"},
			pluck="role",
		)
	except frappe.db.ProgrammingError as e:
		if not frappe.db.is_table_missing(e):  # code deployed, migrate not run yet
			raise
		extra = []
	return frozenset(REASSIGN_ROLES.union(r for r in extra if r))


def clear_routing_admin_roles_cache() -> None:
	cache = getattr(frappe.local, "request_cache", None)
	if cache is not None:
		cache.pop(routing_admin_roles.__wrapped__, None)


def _is_system_context() -> bool:
	"""install / migrate / patch, or Administrator."""
	return any(frappe.flags.get(flag) for flag in SYSTEM_FLAGS) or frappe.session.user == "Administrator"


def _is_privileged() -> bool:
	"""System contexts, Administrator and the roles that administer approver routing."""
	return _is_system_context() or bool(routing_admin_roles().intersection(frappe.get_roles()))


def _is_hr_or_system() -> bool:
	"""Who decides Attendance Requests (Plan 3 D1, D2): the HR roles, or a system context. Narrower
	than _is_privileged, which also admits System Manager and the routing admin roles (who may
	still delete one in desk: guard_attendance_request_delete)."""
	return _is_system_context() or is_hr(frappe.session.user)


def validate_employee_routing(doc, method=None):
	"""doc_events hook (Employee, validate): only HR may change approvers, department or
	reporting line (see the module docstring for the self-service escalation this closes).

	Creating an Employee with any of these fields set is an HR action too, so a non-HR user's
	insert is rejected when one of them has a value."""
	if _is_privileged():
		return
	before = None if doc.is_new() else doc.get_doc_before_save()
	if before is None:
		changed = [f for f in EMPLOYEE_ROUTING_FIELDS if doc.get(f)]
	else:
		# None and "" are both "empty" (REST clients may send either).
		changed = [f for f in EMPLOYEE_ROUTING_FIELDS if (doc.get(f) or None) != (before.get(f) or None)]
	if changed:
		frappe.throw(_("Only HR can change approvers, department or reporting line."))


def validate_department_routing(doc, method=None):
	"""doc_events hook (Department, validate): only HR may change a department's approver tables,
	its parent, whether it is disabled, or its nested-set position. Approver tables are compared as
	sets of users, so reordering rows is not a change. The position is compared with the database,
	not with the doc's before-save copy; HR moves still work, because NestedSet writes lft/rgt
	straight to the database after validate. A new department from a non-HR user may have no
	approvers, no position of its own (NestedSet assigns it) and may only sit under the root
	(ERPNext's controller sets that parent by default)."""
	if _is_privileged():
		return
	before = None if doc.is_new() else doc.get_doc_before_save()
	if before is None:
		changed = (
			any(_approver_users(doc, t) for t in DEPARTMENT_APPROVER_TABLES)
			or (doc.parent_department and doc.parent_department != get_root_of("Department"))
			or _tree_position(doc) != (0, 0, None)
		)
	else:
		stored = frappe.db.get_value("Department", doc.name, DEPARTMENT_TREE_FIELDS, as_dict=True)
		changed = (
			any(_approver_users(doc, t) != _approver_users(before, t) for t in DEPARTMENT_APPROVER_TABLES)
			or any((doc.get(f) or None) != (before.get(f) or None) for f in DEPARTMENT_STRUCTURE_FIELDS)
			or _tree_position(doc) != _tree_position(stored)
		)
	if changed:
		_deny_department_change()


def guard_department_approver_row(doc, method=None):
	"""doc_events hook (Department Approver, validate and on_trash): a row saved, inserted or
	deleted on its own never runs the Department validate hook (and REST update_doc saves the row
	before its parent, so the parent's before-save copy already holds the change). HR edits
	approvers through the Department; outside HR, a department's rows cannot be written directly.
	A parent save does not run its rows' hooks, so this never fires for Department saves."""
	if _is_privileged():
		return
	stored = frappe.db.get_value(doc.doctype, doc.name, "parenttype") if doc.name else None
	if "Department" in (doc.parenttype, stored):
		_deny_department_change()


def guard_department_merge(doc, method=None, old=None, new=None, merge=False):
	"""doc_events hook (Department, before_rename and after_rename): merging moves
	Employee.department links in SQL and re-parents child departments, with no validate hook on
	either side, so only HR may merge. A plain rename keeps the same department under a new name
	and stays allowed.

	after_rename matters most: `Document.rename(..., validate_rename=False)` (whitelisted, so
	reachable through run_doc_method) skips before_rename and frappe's own rename checks, but
	after_rename always runs, after the SQL moves and before the source is deleted. Throwing there
	rolls the whole merge back."""
	if merge and not _is_privileged():
		_deny_department_change()


def after_department_rename(doc, method=None, old=None, new=None, merge=False):
	"""doc_events hook (Department, after_rename): the merge guard, then (for an allowed merge)
	re-route open drafts of the employees the merge moved into this department."""
	guard_department_merge(doc, method, old, new, merge)
	if merge:
		_reroute_for_hr(_employees_under(doc.name))


def _deny_department_change():
	frappe.throw(_("Only HR can change department approvers or structure."))


def _tree_position(row) -> tuple[int, int, str | None]:
	return (cint(row.get("lft")), cint(row.get("rgt")), row.get("old_parent") or None)


def _approver_users(doc, table: str) -> set[str]:
	return {row.approver for row in doc.get(table) or [] if row.approver}


@frappe.whitelist(methods=["GET"])
def audit_leave_routing() -> list[dict]:
	"""Open draft Leave Applications routed outside the employee's legitimate approvers, routed to
	the applicant's own user (`self_routed`: it waits in nobody's queue), or shared with users
	outside them. An onboarding / upgrade check:
	    bench --site <site> execute future.mobile.utils.approvers.audit_leave_routing"""
	return _audit(LEAVE_ROUTING)


@frappe.whitelist(methods=["GET"])
def audit_shift_routing() -> list[dict]:
	"""Open draft Shift Requests routed outside the employee's legitimate shift approvers (D4), or
	shared with users outside them; rows as audit_leave_routing's, with `approver`. These are the
	drafts re-routing could not move (no shift approver left) and any routed before hr_api
	re-routed on routing changes:
	    bench --site <site> execute future.mobile.utils.approvers.audit_shift_routing"""
	return _audit(SHIFT_ROUTING)


@frappe.whitelist(methods=["GET"])
def audit_expense_routing() -> list[dict]:
	"""Open draft Expense Claims (docstatus 0, approval_status Draft) routed outside the employee's
	legitimate expense approvers (PD3), or shared with users outside them; rows as
	audit_leave_routing's, with `expense_approver`:
	    bench --site <site> execute future.mobile.utils.approvers.audit_expense_routing"""
	return _audit(EXPENSE_ROUTING)


def _require_roles(roles) -> None:
	"""Administrator or one of `roles`, else PermissionError. Explicit: frappe.only_for is a no-op
	under tests, so it could not be tested."""
	if frappe.session.user != "Administrator" and not set(roles).intersection(frappe.get_roles()):
		frappe.throw(_("Not permitted"), frappe.PermissionError)


# The request doctypes HR opens and decides in the app.
REQUEST_DOCTYPES = ("Leave Application", "Attendance Request", "Shift Request", "Expense Claim")


@frappe.whitelist(methods=["GET"])
def audit_hr_access() -> list[dict]:
	"""HR users (HR User / HR Manager) whose own User Permissions on Employee hide other employees'
	requests from them: ERPNext gives an employee's user an Employee User Permission by default
	(Employee "Create User Permission", applied to all doctypes). In the app such an HR user then
	sees an empty attendance queue and cannot open their colleagues' leave, attendance, shift or expense
	requests, and nothing reports an error (D13: HR's own User Permissions apply). Attendance has
	no other decider, so its requests wait for good. An onboarding / upgrade check (System Manager):
	    bench --site <site> execute future.mobile.utils.approvers.audit_hr_access

	One row per such user: {"user", "full_name", "doctypes": the request doctypes affected,
	"allowed_employees": the employees the permission allows, "hidden_employees": how many active
	employees it hides, "reason": one sentence}. An HR user whose Employee permissions list every
	active employee (explicit grants) is not reported."""
	_require_roles(("System Manager",))
	users = frappe.get_all(
		"Has Role",
		filters={"role": ("in", sorted(HR_ROLES)), "parenttype": "User"},
		pluck="parent",
		distinct=True,
	)
	enabled = set(
		frappe.get_all(
			"User",
			filters={"name": ("in", users or [""]), "enabled": 1, "user_type": "System User"},
			pluck="name",
		)
	)
	active = set(frappe.get_all("Employee", filters={"status": "Active"}, pluck="name"))
	findings = []
	for user in sorted(enabled - {"Administrator", "Guest"}):
		rows = frappe.get_all(
			"User Permission",
			filters={"user": user, "allow": "Employee"},
			fields=["for_value", "apply_to_all_doctypes", "applicable_for"],
		)
		doctypes = [
			d for d in REQUEST_DOCTYPES if any(r.apply_to_all_doctypes or r.applicable_for == d for r in rows)
		]
		if not doctypes:
			continue
		allowed = sorted(
			{r.for_value for r in rows if r.apply_to_all_doctypes or r.applicable_for in doctypes}
		)
		hidden = len(active - set(allowed))
		if not hidden:
			continue
		findings.append(
			{
				"user": user,
				"full_name": frappe.db.get_value("User", user, "full_name"),
				"doctypes": doctypes,
				"allowed_employees": allowed,
				"hidden_employees": hidden,
				"reason": _(
					"A User Permission on Employee limits this HR user to {0}, so the requests of {1} other "
					"active employees are hidden from them. Remove it, or grant those employees too."
				).format(", ".join(allowed), hidden),
			}
		)
	return findings


def _audit(routing: "Routing") -> list[dict]:
	_require_roles(AUDIT_ROLES)
	field = routing.approver_field
	rows = frappe.get_all(
		routing.doctype,
		filters=dict(routing.open_filters),
		fields=["name", "employee", "employee_name", field],
		order_by="name asc",
	)
	shares = {}
	for s in frappe.get_all(
		"DocShare",
		filters={"share_doctype": routing.doctype, "share_name": ("in", [r.name for r in rows] or [""])},
		fields=["share_name", "user"],
	):
		shares.setdefault(s.share_name, set()).add(s.user)

	cache = {}
	users = _applicant_users([r.employee for r in rows])
	findings = []
	for r in rows:
		legitimate = _legitimate(routing.legitimate, r.employee, cache)
		misrouted = bool(r[field]) and r[field] not in legitimate
		self_routed = bool(r[field]) and r[field] == users.get(r.employee)
		foreign = sorted(u for u in shares.get(r.name, ()) if u and u not in legitimate)
		if misrouted or self_routed or foreign:
			findings.append(
				{
					"name": r.name,
					"employee": r.employee,
					"employee_name": r.employee_name,
					field: r[field],
					"legitimate_approvers": sorted(legitimate),
					"misrouted": misrouted,
					"self_routed": self_routed,
					"foreign_shares": foreign,
				}
			)
	return findings


def _applicant_users(employees) -> dict[str, str]:
	"""{employee: their User} for `employees`, in one query (those without a user are left out)."""
	employees = sorted({e for e in employees if e})
	if not employees:
		return {}
	return {
		e.name: e.user_id
		for e in frappe.get_all("Employee", filters={"name": ("in", employees)}, fields=["name", "user_id"])
		if e.user_id
	}


def guard_request_employee(doc, method=None):
	"""doc_events hook (before_validate) for the request doctypes (Leave Application, Attendance Request,
	Shift Request, Expense Claim, Employee Advance): outside a privileged context a request's `employee` never changes once it
	exists. Every other routing guard judges a change against the request's current employee, so
	moving a draft to a colleague for one save and back on the next would carry an approver or a
	status that is legitimate only for the colleague (e.g. a shift request "Approved" by its
	applicant, who approves that colleague's shifts; a leave application routed to the colleague's
	approver). Employee User Permissions stop the first save on the seeded site, but not on a site
	without them.

	Registered as before_validate, not validate: frappe runs a controller's validate before the
	validate doc_events, so HRMS's own checks (e.g. ShiftRequest.validate_approver) would otherwise
	refuse some moves first with their own message. before_validate also runs on saves that set
	ignore_validate."""
	if doc.is_new() or _is_privileged():
		return
	before = doc.get_doc_before_save()
	if before is not None and (doc.employee or None) != (before.employee or None):
		frappe.throw(_("You cannot change the employee of a request."))


def validate_leave_approver(doc, method=None):
	"""doc_events hook (Leave Application, validate): outside HR, the approver must be one of the
	employee's legitimate approvers, or empty where HR Settings allow that. A request in the approval
	chain is routed by the chain (connect.chain.validate guards it)."""
	if _is_privileged() or _chain().is_chain_doc(doc):
		return
	if not (doc.is_new() or doc.has_value_changed("leave_approver")):
		return
	if not doc.leave_approver:
		if not frappe.db.get_single_value("HR Settings", "leave_approver_mandatory_in_leave_application"):
			return
	elif doc.leave_approver in legitimate_leave_approvers(doc.employee):
		return
	frappe.throw(_("Please choose one of your assigned leave approvers."))


def guard_withdrawn_leave(doc, method=None):
	"""doc_events hook (Leave Application, validate): a withdrawn request (a draft whose stored
	status is Cancelled) is final outside HR. Without this, a Leave Approver (permlevel-1 write on
	status, and submit) could set it back to Approved in desk and submit it, or a workflow action
	could, consuming leave the employee gave back. HR may still correct it."""
	if doc.is_new() or _is_privileged():
		return
	before = doc.get_doc_before_save()
	if before and before.docstatus == 0 and before.status == "Cancelled":
		frappe.throw(_("This request was withdrawn and can no longer be changed."))


def guard_attendance_rejection(doc, method=None):
	"""doc_events hook (Attendance Request, validate): the rejection flag (hr_api_rejected, Plan 3
	D2) is HR's decision. The field is read-only only in the form; REST and frappe.client.save
	write it like any other, so outside HR a new request may not carry it and a save may not
	change it (setting it would hide the request from HR's queue; clearing it would reopen a
	rejected one)."""
	if _is_hr_or_system():
		return
	before = None if doc.is_new() else doc.get_doc_before_save()
	if before is None:
		changed = bool(cint(doc.get("hr_api_rejected")))
	else:
		changed = cint(doc.get("hr_api_rejected")) != cint(before.get("hr_api_rejected"))
	if changed:
		frappe.throw(_("Only HR can reject attendance requests."))


def guard_attendance_request_delete(doc, method=None):
	"""doc_events hook (Attendance Request, on_trash): outside a privileged context (HR, System
	Manager, the site's routing admin roles, system), a delete is a withdrawal (D3), so only the
	session employee's own draft may go. HRMS gives the Employee role delete with no if_owner, so on
	a site without Employee User Permissions anyone could otherwise delete a colleague's draft (REST
	DELETE, desk) or their own cancelled request with its history.

	Deleting is desk administration, so it follows _is_privileged like the other routing guards
	(System Manager holds delete on Attendance Request in HRMS). Deciding stays with the HR roles
	(D1: can_decide, guard_attendance_rejection)."""
	_guard_withdrawal(doc, doc.docstatus == 0)


def _guard_withdrawal(doc, is_open: bool) -> None:
	"""What the delete guards share: outside a privileged context a delete is a withdrawal, so only
	the session employee's own open request may go."""
	if _is_privileged():
		return
	if doc.employee != get_session_employee(required=False):
		frappe.throw(_("You can only withdraw your own requests."), frappe.PermissionError)
	if not is_open:
		frappe.throw(_("Only open requests can be withdrawn."))


def guard_expense_claim_delete(doc, method=None):
	"""doc_events hook (Expense Claim, on_trash): guard_attendance_request_delete's twin. HRMS gives
	the Expense Approver role delete on every claim, and a site's self-service role may give it to
	employees (PD7). Outside a privileged context a delete is a withdrawal, so only the session
	employee's own undecided draft may go, never a colleague's claim or a decided one."""
	_guard_withdrawal(doc, doc.docstatus == 0 and (doc.approval_status or "Draft") == "Draft")


def guard_employee_advance_delete(doc, method=None):
	"""doc_events hook (Employee Advance, on_trash): guard_expense_claim_delete's twin. HRMS gives
	the Expense Approver role delete on every advance, and a site's self-service role may give it to
	employees (PD7). Outside a privileged context a delete is a withdrawal, so only the session
	employee's own draft may go, never a colleague's advance or a submitted one."""
	_guard_withdrawal(doc, doc.docstatus == 0)


def validate_shift_request_status(doc, method=None):
	"""doc_events hook (Shift Request, validate; D5): `status` is permlevel 0, so the Employee role
	could otherwise mark their own request Approved (REST, frappe.client.set_value, bulk update,
	data import: every path saves, so validate runs) and an approver submit it unseen. Outside a
	privileged context (HR, routing admins, system): a new request must be a Draft, and only a
	legitimate shift approver (D4) who is not the applicant may change the status."""
	if _is_privileged():
		return
	if doc.is_new():
		if doc.status != "Draft":
			frappe.throw(_("A new shift request must be a draft."))
		return
	before = doc.get_doc_before_save()
	if before is None or (doc.status or None) == (before.status or None):
		return
	user = frappe.session.user
	if user in legitimate_shift_approvers(doc.employee) and user != frappe.db.get_value(
		"Employee", doc.employee, "user_id"
	):
		return
	frappe.throw(_("Only the approver can change a shift request's status."))


def validate_expense_approver(doc, method=None):
	"""doc_events hook (Expense Claim, validate): validate_leave_approver's twin. Outside a
	privileged context the approver must be one of the employee's legitimate expense approvers
	(PD3) other than the employee's own user (Plan 4 I2: nobody decides their own claim, PD5, and
	their queue leaves it out), or empty where HR Settings allow that. A claim in the approval chain
	is routed by the chain (connect.chain.validate guards it)."""
	if _is_privileged() or _chain().is_chain_doc(doc):
		return
	if not (doc.is_new() or doc.has_value_changed("expense_approver")):
		return
	if not doc.expense_approver:
		if not frappe.db.get_single_value("HR Settings", "expense_approver_mandatory_in_expense_claim"):
			return
	elif doc.expense_approver in legitimate_expense_approvers(doc.employee):
		if doc.expense_approver == applicant_user(doc.employee):
			_deny_self_routing()
		return
	frappe.throw(_("Please choose one of your assigned expense approvers."))


def validate_shift_approver(doc, method=None):
	"""doc_events hook (Shift Request, validate): HRMS keeps `approver` within the legitimate shift
	approvers (ShiftRequest.validate_approver); outside a privileged context it may not be the
	applicant's own user either (Plan 4 I2): nobody decides their own shift request (D6), and their
	queue leaves it out, so it would wait forever."""
	if _is_privileged():
		return
	if not (doc.is_new() or doc.has_value_changed("approver")):
		return
	if doc.approver and doc.approver == applicant_user(doc.employee):
		_deny_self_routing()


def _deny_self_routing():
	frappe.throw(_("You cannot be the approver of your own request."))


def guard_expense_approval_status(doc, method=None):
	"""doc_events hook (Expense Claim, validate): `approval_status` is permlevel 1, which HRMS lets
	every Expense Approver write on every claim, with no routing condition. Outside a privileged
	context: a new claim must be a Draft (so an approver cannot file their own claim approved), and
	only who can_decide_expense admits as the approver (approver_decides_expense: the Expense
	Approver role, a legitimate expense approver of the claim's employee (PD3), on a claim routed to
	a legitimate approver) and who is not that employee may change it. Every write path (desk, REST, client.set_value, import) saves, so validate runs."""
	if _is_privileged():
		return
	if doc.is_new():
		if (doc.approval_status or "Draft") != "Draft":
			_deny_expense_status()
		return
	before = doc.get_doc_before_save()
	if before is None or (doc.approval_status or "Draft") == (before.approval_status or "Draft"):
		return
	user = frappe.session.user
	if approver_decides_expense(user, doc) and user != frappe.db.get_value(
		"Employee", doc.employee, "user_id"
	):
		return
	_deny_expense_status()


def _deny_expense_status():
	frappe.throw(_("Only the approver can approve or reject an expense claim."))


def guard_claim_payment_terms(doc, method=None):
	"""doc_events hook (Expense Claim, validate; Plan 4 I1): what a claim books besides its expense
	rows (taxes, "is paid" with its mode of payment, a payable account other than the Company
	default) is HR's or finance's to set. These are permlevel 0, so the Employee role (desk, REST
	with the app's token) and every Expense Approver could otherwise set them, and an approval would
	post amounts or a payment the approver never saw (the app shows the expense rows only;
	ExpenseKind refuses to decide a claim that carries any of them).

	Allocated advances are left to the employee: HRMS's desk form fills them in itself, they only
	reduce what is paid out, and HRMS checks each against the employee's own paid, unclaimed
	advance (ExpenseClaim.validate_advances). The app still sends a claim carrying them to the desk.

	Outside a privileged context (HR, the routing admins, system) and outside finance (Accounts User
	/ Accounts Manager, on a claim that is not their own), a new claim carries none of them and a
	save changes none of them. A claim HR or finance set them on can still be edited otherwise."""
	if _is_privileged():
		return
	user = frappe.session.user
	if FINANCE_ROLES.intersection(frappe.get_roles(user)) and user != applicant_user(doc.employee):
		return
	default_payable = doc.company and frappe.get_cached_value(
		"Company", doc.company, "default_expense_claim_payable_account"
	)
	before = None if doc.is_new() else doc.get_doc_before_save()
	baseline = (0, "", default_payable or "", ()) if before is None else claim_payment_terms(before)
	if claim_payment_terms(doc) != baseline:
		frappe.throw(
			_("Only HR or finance can set taxes, a payment or the payable account on an expense claim.")
		)


def claim_payment_terms(doc) -> tuple:
	"""(is_paid, mode_of_payment, payable account (empty is the Company default), tax rows),
	comparable between two versions of a claim. A tax row's amount counts only for a fixed (rate 0)
	row: with a rate, HRMS recomputes it from the sanctioned total."""
	default_payable = doc.company and frappe.get_cached_value(
		"Company", doc.company, "default_expense_claim_payable_account"
	)

	def amount(row, field):
		return str(flt(row.get(field), row.precision(field)))

	taxes = tuple(
		sorted(
			(
				str(t.account_head or ""),
				amount(t, "rate"),
				"" if flt(t.rate) else amount(t, "tax_amount"),
				str(t.cost_center or ""),
			)
			for t in doc.get("taxes") or []
		)
	)
	return (
		cint(doc.get("is_paid")),
		doc.get("mode_of_payment") or "",
		doc.get("payable_account") or default_payable or "",
		taxes,
	)


# What a decision on an Expense Claim is about: each row's amounts, type, date and where it books,
# and the totals (which also move with taxes and allocated advances).
FROZEN_CLAIM_ROW_FIELDS = (
	"expense_type",
	"expense_date",
	"amount",
	"sanctioned_amount",
	"default_account",
	"cost_center",
)
FROZEN_CLAIM_TOTALS = (
	"total_claimed_amount",
	"total_sanctioned_amount",
	"total_taxes_and_charges",
	"total_advance_amount",
	"grand_total",
)
# What the claim's legitimate approver may still change on a decided draft: the sanction, and the
# totals that follow from it (taxes are a rate of the sanctioned total). Never the claimed amounts.
APPROVER_MAY_CHANGE = frozenset(
	{"sanctioned_amount", "total_sanctioned_amount", "total_taxes_and_charges", "grand_total"}
)
# What finance may still correct: where a row books.
FINANCE_ROLES = frozenset({"Accounts User", "Accounts Manager"})
FINANCE_MAY_CHANGE = frozenset({"default_account", "cost_center"})


def guard_decided_claim_items(doc, method=None):
	"""doc_events hook (Expense Claim, validate): once a draft claim's `approval_status` is no longer
	Draft (decided in desk, not yet submitted), what was decided is frozen. Its expense rows (added,
	removed, type, date, amounts, accounts) and totals change only for a privileged user (HR, the
	routing admins), or within limits:
	- the claim's legitimate approver who is not its employee (whom guard_expense_approval_status
	  lets decide): the sanctioned amounts and the totals that follow from them, never the claimed
	  amounts;
	- with the travel policy on, on a claim with travel lines, HR Head, Finance Head and Management
	  (future.hr.travel.claim.is_travel_approver) as the approver above;
	- Accounts User / Accounts Manager: the rows' expense account and cost center.
	Without this the employee (who keeps write on their draft) could raise an amount after the
	approver's "Approved" save, and the approver's submit would post the new amount.

	Submitted claims are frappe's business (only allow_on_submit fields change)."""
	if doc.is_new() or _is_privileged():
		return
	before = doc.get_doc_before_save()
	if before is None or before.docstatus != 0:
		return
	if (before.approval_status or "Draft") == "Draft" and (doc.approval_status or "Draft") == "Draft":
		return
	changed = _claim_changes(before, doc)
	if not changed:
		return
	user = frappe.session.user
	allowed = set()
	if FINANCE_ROLES.intersection(frappe.get_roles(user)):
		allowed |= FINANCE_MAY_CHANGE
	if changed - allowed and (
		(
			approver_decides_expense(user, doc)
			and user != frappe.db.get_value("Employee", doc.employee, "user_id")
		)
		or _travel_claim().is_travel_approver(user, doc)
	):
		allowed |= APPROVER_MAY_CHANGE
	if changed - allowed:
		frappe.throw(_("This claim has been decided. Its expenses and amounts can no longer be changed."))


def _travel_claim():
	"""future.hr.travel.claim, imported when used (it imports this module)."""
	from future.hr.travel import claim

	return claim


def _claim_changes(before, doc) -> set[str]:
	"""The FROZEN_CLAIM_ROW_FIELDS and FROZEN_CLAIM_TOTALS that differ between `before` and `doc`,
	plus "rows" when an expense row was added or removed (rows are matched by row name). Amounts
	are compared at their field precision."""

	def value(row, field):
		return (
			flt(row.get(field), row.precision(field))
			if field.endswith("amount")
			else str(row.get(field) or "")
		)

	old = {r.name: r for r in before.get("expenses") or []}
	new = {r.name: r for r in doc.get("expenses") or []}
	changed = {"rows"} if set(old) != set(new) or None in new else set()
	for name in set(old) & set(new):
		changed.update(f for f in FROZEN_CLAIM_ROW_FIELDS if value(old[name], f) != value(new[name], f))
	changed.update(f for f in FROZEN_CLAIM_TOTALS if value(before, f) != value(doc, f))
	return changed


def ensure_leave_approver_index() -> None:
	"""Index Leave Application (leave_approver, docstatus) for the approval queue and its count,
	which bootstrap asks for on every app start. Same pattern as
	future.mobile.auth.ensure_refresh_token_index: after_install and after_migrate, idempotent."""
	frappe.db.add_index("Leave Application", ["leave_approver", "docstatus"])


# --- Re-routing open drafts after a routing change


def default_leave_approver(employee: str) -> str | None:
	"""Who a new application of `employee` would be routed to, among the legitimate approvers:
	HRMS's choice (Employee.leave_approver, else the first approver of the employee's own
	department), else the first approver of the nearest enabled parent department; never the
	employee's own user (Plan 4 I2), so a head listed first in their own department goes to the
	next row or the parent department's approver. None when nobody else is left."""
	legitimate = legitimate_leave_approvers(employee) - {applicant_user(employee)}
	if not legitimate:
		return None
	choice = get_leave_approver(employee)
	if choice in legitimate:
		return choice
	return _nearest_department_approver(employee, LEAVE_APPROVER_TABLE, legitimate)


def default_expense_approver(employee: str) -> str | None:
	"""Who a new claim of `employee` goes to, among the legitimate expense approvers (PD3): HRMS's
	choice (get_expense_approval_details: Employee.expense_approver, else the first expense approver
	row of the employee's own department), else the first expense approver of the nearest enabled
	parent department; never the employee's own user (Plan 4 I2: a claim routed to its applicant
	waits forever, PD5), so it falls through to the next row or parent department. None when nobody
	else is left."""
	legitimate = legitimate_expense_approvers(employee) - {applicant_user(employee)}
	if not legitimate:
		return None
	row = frappe.db.get_value("Employee", employee, ["expense_approver", "department"], as_dict=True)
	choice = row.expense_approver or (
		row.department
		and frappe.db.get_value(
			"Department Approver",
			{"parent": row.department, "parentfield": EXPENSE_APPROVER_TABLE, "idx": 1},
			"approver",
		)
	)
	if choice in legitimate:
		return choice
	return _nearest_department_approver(employee, EXPENSE_APPROVER_TABLE, legitimate)


def _nearest_department_approver(employee: str, table: str, legitimate: set[str]) -> str | None:
	"""The first `legitimate` approver in `table` rows of the employee's department or its nearest
	enabled ancestor (rows in order, nearest department first)."""
	department = frappe.db.get_value("Employee", employee, "department")
	position = department and frappe.db.get_value("Department", department, ["lft", "rgt"], as_dict=True)
	if not position:
		return None
	dept = frappe.qb.DocType("Department")
	row = frappe.qb.DocType("Department Approver")
	ordered = (
		frappe.qb.from_(row)
		.join(dept)
		.on(row.parent == dept.name)
		.select(row.approver)
		.where(
			(row.parenttype == "Department")
			& (row.parentfield == table)
			& (dept.lft <= position.lft)
			& (dept.rgt >= position.rgt)
			& (dept.disabled == 0)
		)
		.orderby(dept.lft, order=frappe.qb.desc)
		.orderby(row.idx)
	).run(pluck=True)
	return next((user for user in ordered if user in legitimate), None)


@dataclass(frozen=True)
class Routing:
	"""How one request doctype is routed to its approver: what re-routing and the audit need."""

	doctype: str
	approver_field: str
	open_filters: dict  # an open draft, the only kind of request re-routing moves
	employee_fields: tuple[str, ...]  # Employee fields whose change can orphan an open draft
	department_table: str  # the Department's approver table (Department Approver parentfield)
	inherited: bool  # parent departments' approvers count too, so the tree and disabled matter
	legitimate: Callable[[str], set[str]]
	default: Callable[[str], str | None]  # the employee's current default approver
	comment: str  # Info comment on a moved draft (English; the kind translates it on read)
	failed_message: str  # msgprint to HR, {0}: the drafts that could not move
	failed_title: str
	# Tell the new approver as HRMS does for a new request (PWANotificationsMixin.notify_approver,
	# sent only after_insert, so a moved draft would otherwise reach their queue unannounced; for
	# leave, HRMS's on_update sends only its optional email).
	notify_new_approver: bool = False


LEAVE_ROUTING = Routing(
	doctype="Leave Application",
	approver_field="leave_approver",
	open_filters={"docstatus": 0, "status": "Open"},
	employee_fields=EMPLOYEE_LEAVE_ROUTING_FIELDS,
	department_table=LEAVE_APPROVER_TABLE,
	inherited=True,
	legitimate=legitimate_leave_approvers,
	default=default_leave_approver,
	comment=REROUTED_COMMENT,
	notify_new_approver=True,
	failed_message="These leave requests could not be moved to the employee's current approver: {0}. "
	"See the Error Log, then reassign them by hand.",
	failed_title="Some leave requests were not re-routed",
)
SHIFT_ROUTING = Routing(
	doctype="Shift Request",
	approver_field="approver",
	open_filters={"docstatus": 0, "status": "Draft"},
	employee_fields=EMPLOYEE_SHIFT_ROUTING_FIELDS,
	department_table=SHIFT_APPROVER_TABLE,
	inherited=False,
	legitimate=legitimate_shift_approvers,
	default=default_shift_approver,
	comment=SHIFT_REROUTED_COMMENT,
	failed_message="These shift requests could not be moved to the employee's current approver: {0}. "
	"See the Error Log, then reassign them by hand.",
	failed_title="Some shift requests were not re-routed",
	notify_new_approver=True,
)
EXPENSE_ROUTING = Routing(
	doctype="Expense Claim",
	approver_field="expense_approver",
	# An undecided draft: HRMS's PWA queue (status Draft) and approval_status not yet set.
	open_filters={"docstatus": 0, "approval_status": "Draft"},
	employee_fields=EXPENSE_ROUTING_FIELDS,
	department_table=EXPENSE_APPROVER_TABLE,
	inherited=True,
	legitimate=legitimate_expense_approvers,
	default=default_expense_approver,
	comment=REROUTED_CLAIM_COMMENT,
	failed_message="These expense claims could not be moved to the employee's current approver: {0}. "
	"See the Error Log, then reassign them by hand.",
	failed_title="Some expense claims were not re-routed",
	notify_new_approver=True,
)
ROUTINGS = (LEAVE_ROUTING, SHIFT_ROUTING, EXPENSE_ROUTING)


def reroute_open_leave(employees=(), *, names=None) -> dict[str, list[str]]:
	"""Move open draft Leave Applications (docstatus 0, status Open) whose leave_approver is no
	longer legitimate to the employee's default approver (see reroute_open)."""
	return reroute_open(LEAVE_ROUTING, employees, names=names)


def reroute_open_shift(employees=(), *, names=None) -> dict[str, list[str]]:
	"""Move open draft Shift Requests (docstatus 0, status Draft) whose approver is no longer
	legitimate (D4) to the employee's default shift approver (see reroute_open)."""
	return reroute_open(SHIFT_ROUTING, employees, names=names)


def reroute_open_claims(employees=(), *, names=None) -> dict[str, list[str]]:
	"""Move open draft Expense Claims (docstatus 0, approval_status Draft) whose expense_approver is
	no longer legitimate (PD3) to the employee's default expense approver (see reroute_open)."""
	return reroute_open(EXPENSE_ROUTING, employees, names=names)


def reroute_open(routing: Routing, employees=(), *, names=None) -> dict[str, list[str]]:
	"""Move open drafts of `routing.doctype` of `employees` (or the drafts `names`) whose approver
	is no longer one of the employee's legitimate approvers, or is the employee's own user (Plan 4
	I2), to the employee's default approver (never the employee's own user either).
	Returns {"moved": [...], "failed": [...]}.

	Runs only in a privileged context: the routing edits that call it are HR-only already, and
	the re-routing itself must never be something a non-HR user can trigger. The save skips the
	validate chain (HRMS's own checks, such as leave balance, overlap and backdating, could
	otherwise block HR's Employee or Department save over an old draft, and the forgery guards
	have nothing to check: the new approver comes from the routing itself). on_update still runs,
	so HRMS shares the draft with the new approver, unshares it from the old one and, for leave,
	sends its notification. Drafts without an approver are left alone; so is a draft whose employee
	has no legitimate approver left (logged for HR; audit_leave_routing / audit_shift_routing /
	audit_expense_routing list it).

	Each draft is isolated: one that cannot be saved (a mandatory, link or workflow check on old
	data) is rolled back to its savepoint, logged in the Error Log and reported in "failed", and the
	others still move, so neither HR's save nor `bench migrate` fails because of one draft. The
	failed save's own error message is dropped from the response (HR's save succeeded; the note
	from _reroute_for_hr says what didn't move). Not caught: a deadlock, after which MariaDB has
	rolled the whole transaction back; and a lock wait timeout. With MariaDB's default
	innodb_rollback_on_timeout=OFF a timeout rolls back only the statement that waited, but the
	lock is still held by another transaction, so the caller's save fails as a whole rather than
	waiting again (and again) for the drafts that follow."""
	result = {"moved": [], "failed": []}
	employees = sorted({e for e in employees or () if e})
	if not (employees or names) or not _is_privileged():
		return result
	doctype, field = routing.doctype, routing.approver_field
	filters = dict(routing.open_filters)
	if names is not None:
		filters["name"] = ("in", list(names) or [""])
	if employees:
		filters["employee"] = ("in", employees)
	fields = ["name", "employee", field]
	# A request in the approval chain is routed by the chain (connect.chain), not re-routed here.
	in_chain = frappe.get_meta(doctype).has_field("custom_approval_level")
	if in_chain:
		fields.append("custom_approval_level")
	rows = frappe.get_all(doctype, filters=filters, fields=fields, order_by="name asc")
	if in_chain:
		rows = [r for r in rows if not cint(r.custom_approval_level)]
	cache: dict[str, set[str]] = {}
	users = _applicant_users([r.employee for r in rows])
	for r in rows:
		if not r[field] or (
			r[field] in _legitimate(routing.legitimate, r.employee, cache)
			and r[field] != users.get(r.employee)
		):
			continue
		approver = routing.default(r.employee)
		if not approver:
			frappe.logger("future.mobile").warning(
				f"{doctype} {r.name}: approver {r[field]} is no longer legitimate for "
				f"{r.employee} (or is the applicant) and there is no approver to re-route it to"
			)
			continue
		frappe.db.savepoint(REROUTE_SAVEPOINT)
		messages = len(frappe.local.message_log)
		try:
			_reroute(routing, r.name, approver)
		except (frappe.QueryDeadlockError, frappe.QueryTimeoutError):
			raise
		except Exception:
			frappe.db.rollback(save_point=REROUTE_SAVEPOINT)
			del frappe.local.message_log[messages:]  # the draft's own error, not HR's
			frappe.log_error(
				title=f"hr_api: could not re-route {doctype} {r.name}",
				reference_doctype=doctype,
				reference_name=r.name,
			)
			result["failed"].append(r.name)
		else:
			result["moved"].append(r.name)
	return result


def reroute_in_batches(routing: Routing, names: list[str], batch_size: int) -> dict[str, list[str]]:
	"""reroute_open over `names` in batches of `batch_size`, each committed (not under tests, whose
	data must roll back), so a migrate on a large site does not hold one long transaction. For the
	re-routing patches, which run with in_patch set (a privileged context)."""
	result = {"moved": [], "failed": []}
	for start in range(0, len(names), batch_size):
		batch = reroute_open(routing, names=names[start : start + batch_size])
		result["moved"] += batch["moved"]
		result["failed"] += batch["failed"]
		if not frappe.flags.in_test:
			# Patch-time batches (see docstring): each committed so a migrate holds no long transaction.
			frappe.db.commit()  # nosemgrep
	frappe.logger("future.mobile").info(
		f"Re-routed {len(result['moved'])} open {routing.doctype}(s): {result['moved']}; "
		f"could not re-route: {result['failed']}"
	)
	return result


def _reroute(routing: Routing, name: str, approver: str) -> None:
	doc = frappe.get_doc(routing.doctype, name)
	# HRMS's on_update (share_doc_with_approver) unshares the draft from the old approver with the
	# session user's own permissions, and only System Manager may delete a DocShare; HR User / HR
	# Manager would fail there whenever HRMS had shared the draft (a shift approver usually lacks
	# submit by role). The re-routing is authorised, so the share goes first, with the system's.
	old = doc.get(routing.approver_field)
	if old and old != approver:
		frappe.share.remove(
			routing.doctype, name, old, flags={"ignore_permissions": True, "ignore_share_permission": True}
		)
	doc.set(routing.approver_field, approver)
	doc.flags.ignore_permissions = True
	doc.flags.ignore_validate = True
	doc.save(ignore_version=False)
	doc.add_comment("Info", routing.comment)
	if routing.notify_new_approver:
		doc.notify_approver()


def _reroute_for_hr(employees, routings=ROUTINGS) -> None:
	"""Re-route after HR's routing edit; never fails that edit, but tells HR what didn't move."""
	for routing in routings:
		failed = reroute_open(routing, employees)["failed"]
		if failed:
			frappe.msgprint(
				_(routing.failed_message).format(", ".join(failed)),
				title=_(routing.failed_title),
				indicator="orange",
			)


def reroute_after_employee_change(doc, method=None):
	"""doc_events hook (Employee, on_update)."""
	routings = [r for r in ROUTINGS if any(doc.has_value_changed(f) for f in r.employee_fields)]
	if routings:
		_reroute_for_hr([doc.name], routings)


def reroute_after_department_change(doc, method=None):
	"""doc_events hook (Department, on_update): leave approvers are inherited down the tree, so
	every employee in this department or below it may be affected (shift approvers are not
	inherited, but the department's own employees are among them)."""
	before = doc.get_doc_before_save()
	if before is None:
		return
	moved = any((doc.get(f) or None) != (before.get(f) or None) for f in DEPARTMENT_STRUCTURE_FIELDS)
	routings = [
		r
		for r in ROUTINGS
		if _approver_users(doc, r.department_table) != _approver_users(before, r.department_table)
		or (r.inherited and moved)
	]
	if routings:
		_reroute_for_hr(_employees_under(doc.name), routings)


def reroute_after_department_approver_change(doc, method=None):
	"""doc_events hook (Department Approver, on_update and after_delete): a leave-, shift- or
	expense-approver row saved or deleted on its own (HR only, see guard_department_approver_row)."""
	if doc.parenttype != "Department" or not doc.parent:
		return
	routings = [r for r in ROUTINGS if r.department_table == doc.parentfield]
	if routings:
		_reroute_for_hr(_employees_under(doc.parent), routings)


def _employees_under(department: str) -> list[str]:
	"""Employees of `department` and of every department below it (positions read from the
	database: NestedSet updates them in SQL during the save)."""
	position = frappe.db.get_value("Department", department, ["lft", "rgt"], as_dict=True)
	if not position:
		return []
	departments = frappe.get_all(
		"Department",
		filters={"lft": (">=", position.lft), "rgt": ("<=", position.rgt)},
		pluck="name",
	)
	if not departments:
		return []
	return frappe.get_all("Employee", filters={"department": ("in", departments)}, pluck="name")


def employees_approved_by(user: str) -> set[str]:
	"""Employees for whom `user` is a legitimate leave approver: those naming them as
	Employee.leave_approver, and those in (or below) an enabled department listing them."""
	employees = set(frappe.get_all("Employee", filters={"leave_approver": user}, pluck="name"))
	departments = frappe.get_all(
		"Department Approver",
		filters={"approver": user, "parenttype": "Department", "parentfield": LEAVE_APPROVER_TABLE},
		pluck="parent",
	)
	for department in set(departments):
		if not frappe.db.get_value("Department", department, "disabled"):
			employees.update(_employees_under(department))
	return employees
