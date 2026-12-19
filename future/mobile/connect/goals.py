"""Goals in the app: the caller's own goals and progress updates, and for RMs, HODs, HR and management
their team's goals, the goals dashboard, assigning goals and closing them.

Desk's User Permissions follow reports_to, so an HOD who is not the RM could not list their department's
goals through permissions: this module reads with the goals rule (future.hr.goals.permissions /
policy: own, RM over reportees, HOD over the department subtree, HR / management all) and
ignore_permissions. Writes go through future.hr.goals.flow (and Goal Assignment's validate), which check
the caller. 403 "Not enabled" while Goals is off."""

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate, today

from future.hr.goals import flow, policy, scoring, sources
from future.hr.goals.permissions import goal_has_permission
from future.hr.performance.policy import require_enabled
from future.mobile.connect.context import connect_api, current_employee

FEATURE = "goals"
ASSIGNMENT = "Goal Assignment"
UNITS = ("Number", "Amount (₹)", "Percent")
SOURCES = ("Manual", sources.ADMISSIONS, sources.FEE_REVENUE)
# what the app may give when assigning
ASSIGN_FIELDS = (
	"goal_name",
	"scope",
	"employee",
	"department",
	"designation",
	"start_date",
	"end_date",
	"target_value",
	"unit",
	"measurement",
	"source",
	"weight",
)
GOAL_FIELDS = (
	"name",
	"goal_name",
	"employee",
	"employee_name",
	"start_date",
	"end_date",
	"status",
	"progress",
	"custom_target_value",
	"custom_achieved_value",
	"custom_unit",
	"custom_measurement",
	"custom_source",
	"custom_assignment",
	"custom_assigned_by",
	"custom_closure_remarks",
	"custom_result",
	"custom_next_step",
	"custom_weight",
)
MAX_PAGE = 100


# the caller's own


@connect_api(methods=["GET"])
def mine(from_date: str | None = None, to_date: str | None = None):
	"""All the caller's goals, whatever the period: open ones first (nearest deadline first), then closed
	ones. Old app builds (no from_date and no X-Future-ESS-Version header) get the plain list; newer ones
	{"goals", "score", "weight_total"} where the score is over the goals meeting from_date..to_date (the
	current quarter when no from_date is given; a goal with no dates counts; Archived ones do not)."""
	require_enabled(FEATURE)
	rows = frappe.get_all(
		"Goal",
		filters={"employee": current_employee().name, "is_group": 0},
		fields=list(GOAL_FIELDS),
		order_by="end_date asc, creation asc",
	)
	_attach_queries(rows)
	ctx = _Ctx()
	goals = _sorted([goal_row(r, ctx) for r in rows])
	if not from_date and not _ess_version():
		return goals
	if from_date:
		first, last = getdate(from_date), getdate(to_date) if to_date else None
	else:
		first, last = scoring.quarter_bounds(today())
	total = _score_parts([r for r in rows if _meets(r, first, last)])
	return {"goals": goals, **total}


@connect_api(methods=["GET"])
def get(name: str) -> dict:
	"""One goal the caller may see, with its updates; an Admissions / Fee Revenue goal also with what its
	figure is calculated from."""
	require_enabled(FEATURE)
	doc = _readable(name)
	out = goal_row(doc)
	out["updates"] = [
		{
			"date": str(row.date) if row.date else None,
			"value": flt(row.value),
			"note": row.note or None,
			"by": row.by,
			"by_name": _user_name(row.by),
		}
		for row in reversed(doc.get("custom_updates") or [])
	]
	out["calculated_from"] = _calculated_from(name) if doc.custom_source in sources.AUTO else None
	return out


@connect_api(methods=["POST"])
def update(name: str, value: float, note: str | None = None) -> dict:
	"""A progress update (the new achieved total) on a Manual goal: the employee, their RM or HOD."""
	flow.add_update(name, value, (note or "").strip())
	return get(name)


# the team


@connect_api(methods=["GET"])
def team(
	department: str | None = None, status: str | None = None, start: int = 0, page_length: int = 30
) -> list[dict]:
	"""The goals of the caller's team (reportees; the departments they head; everyone for HR and
	management), never the caller's own. status: a Goal status, "Open" or "Overdue"."""
	require_enabled(FEATURE)
	filters = _team_filters(department)
	if filters is None:
		return []
	_status_filter(filters, status)
	rows = frappe.get_all(
		"Goal",
		filters=filters,
		fields=list(GOAL_FIELDS),
		order_by="end_date asc, employee_name asc, name asc",
		limit_start=max(cint(start), 0),
		limit_page_length=min(max(cint(page_length), 1), MAX_PAGE),
	)
	_attach_queries(rows)
	ctx = _Ctx()
	return [goal_row(r, ctx) for r in rows]


@connect_api(methods=["GET"])
def dashboard(
	department: str | None = None, from_date: str | None = None, to_date: str | None = None
) -> dict:
	"""Totals over the team's goals whose start..end meets from_date..to_date: count, completed, pending
	(open), overdue (open and past the deadline), and target / achieved sums by unit; and the same per
	employee."""
	require_enabled(FEATURE)
	filters = _team_filters(department)
	rows = []
	if filters is not None:
		if from_date:
			filters["end_date"] = (">=", getdate(from_date))
		if to_date:
			filters["start_date"] = ("<=", getdate(to_date))
		rows = frappe.get_all(
			"Goal", filters=filters, fields=list(GOAL_FIELDS), order_by="employee_name asc, name asc"
		)
	amber = scoring.amber_gap()
	totals = _totals_zero()
	by_person: dict[str, list] = {}
	for row in rows:
		by_person.setdefault(row.employee, []).append(row)
	people: dict[str, dict] = {}
	departments = _departments_of({r.employee for r in rows})
	for row in rows:
		person = people.setdefault(
			row.employee,
			{
				"employee": row.employee,
				"employee_name": row.employee_name,
				"department": departments.get(row.employee),
				**_totals_zero(),
			},
		)
		for bucket in (totals, person):
			_add(bucket, row, amber)
	for bucket in (totals, *people.values()):
		_percent(bucket)
	for employee, person in people.items():
		person.update(_score_parts(by_person[employee]))
	totals.update(_score_parts(rows))
	return {"totals": totals, "by_employee": list(people.values())}


@connect_api(methods=["POST"])
def assign(values) -> dict:
	"""A Goal Assignment (Individual: employee; Team: the caller's reportees; Department; Designation) and
	its goals, one per person. Its validate checks the caller may assign to that scope (403 otherwise)."""
	require_enabled(FEATURE)
	values = frappe.parse_json(values) or {}
	doc = frappe.get_doc({"doctype": ASSIGNMENT, **{f: values.get(f) for f in ASSIGN_FIELDS}})
	doc.unit = doc.unit or UNITS[0]
	doc.source = doc.source or SOURCES[0]
	doc.insert(ignore_permissions=True)  # validate: policy.can_create
	flow.apply_assignment(doc.name)
	goals = frappe.get_all("Goal", filters={"custom_assignment": doc.name}, pluck="name", order_by="name")
	return {"assignment": doc.name, "goals": goals, "count": len(goals)}


@connect_api(methods=["POST"])
def close(name: str, remarks: str, final_value: float | None = None, next_step: str | None = None) -> dict:
	"""Close a goal (an HOD over the employee, or HR); a final value becomes its figure. The result
	(Achieved / Not Achieved) is set by the server; Not Achieved needs remarks and a next step."""
	flow.close(name, remarks, None if final_value in (None, "") else flt(final_value), next_step)
	return get(name)


@connect_api(methods=["POST"])
def ask(name: str, question: str) -> dict:
	"""Ask details on a goal (its setter, HR or management)."""
	flow.ask(name, question)
	return get(name)


@connect_api(methods=["POST"])
def answer(name: str, answer: str) -> dict:
	"""Answer the latest open question on a goal (its owner or an HOD over them)."""
	flow.answer(name, answer)
	return get(name)


@connect_api(methods=["GET"])
def scopes() -> dict:
	"""What the caller may assign goals to: the scopes, the employees (Individual), departments and
	designations, and the units and sources."""
	require_enabled(FEATURE)
	user = frappe.session.user
	own = policy.own_employees(user)
	if policy.is_setter(user) and not policy.hods_only(user):
		unrestricted, departments, names = True, _all_departments(), None
		allowed = list(policy.SCOPES)
	elif policy.is_setter(user):
		# management-only: HODs, and a Team of HOD reportees
		unrestricted, departments = False, []
		hods = policy.hod_employees()
		names = (
			set(
				frappe.get_all(
					"Employee", {"status": policy.ACTIVE, "name": ("in", sorted(hods))}, pluck="name"
				)
			)
			- set(own)
			if hods
			else set()
		)
		allowed = [s for s in ("Individual", "Team") if s == "Individual" or policy.hod_reportees(user)]
	elif cint(policy.base.settings().goal_rm_hod_assign):
		unrestricted = False
		departments = policy.hod_departments(user)
		reportees = policy.reportees(user)
		allowed = []
		if reportees or departments:
			allowed.append("Individual")
		if reportees:
			allowed.append("Team")
		if departments:
			allowed += ["Department", "Designation"]
		names = set(reportees)
		if departments:
			names.update(
				frappe.get_all(
					"Employee", {"status": policy.ACTIVE, "department": ("in", departments)}, pluck="name"
				)
			)
		names -= set(own)
	else:
		unrestricted, departments, names, allowed = False, [], set(), []
	employees = []
	if names is None or names:
		filters = {"status": policy.ACTIVE, "name": ("not in", own or [""])}
		if names is not None:
			filters["name"] = ("in", sorted(names))
		employees = frappe.get_all(
			"Employee",
			filters=filters,
			fields=["name", "employee_name", "designation", "department"],
			order_by="employee_name asc, name asc",
		)
	return {
		"can_assign": bool(allowed),
		"scopes": allowed,
		"employees": employees,
		"departments": _department_rows(departments),
		"designations": _designations(unrestricted, departments),
		"units": list(UNITS),
		"sources": list(SOURCES),
		"weight_rule": policy.base.settings().goal_weight_rule,
	}


# the dicts


class _Ctx:
	"""Per-request facts goal_row would otherwise look up for every row."""

	def __init__(self):
		self.user = frappe.session.user
		self.own = set(policy.own_employees(self.user))
		self.amber = scoring.amber_gap()
		self.hr = policy.base.is_hr(self.user)
		self.unrestricted = self.hr or policy.unrestricted(self.user)
		self._hods: dict[str, set] = {}
		self._reports_to: dict[str, str | None] = {}
		self._names: dict[str, str | None] = {}

	def hods(self, employee: str) -> set:
		if employee not in self._hods:
			self._hods[employee] = set(policy.hods_of(employee))
		return self._hods[employee]

	def user_name(self, user: str | None) -> str | None:
		if user not in self._names:
			self._names[user] = _user_name(user)
		return self._names[user]

	def can_answer(self, row) -> bool:
		if policy.open_query(row) is None or not self.own:
			return False
		return row.employee in self.own or bool(self.hods(row.employee) & self.own)

	def can_ask(self, row) -> bool:
		if row.status in policy.CLOSED:
			return False
		return (bool(row.custom_assigned_by) and row.custom_assigned_by == self.user) or self.unrestricted

	def can_update(self, employee: str) -> bool:
		if not self.own:
			return False
		if employee in self.own:
			return True
		if employee not in self._reports_to:
			self._reports_to[employee] = frappe.db.get_value("Employee", employee, "reports_to")
		return self._reports_to[employee] in self.own or bool(self.hods(employee) & self.own)

	def can_close(self, employee: str) -> bool:
		return self.hr or bool(self.hods(employee) & self.own)


def goal_row(row, ctx: "_Ctx | None" = None) -> dict:
	ctx = ctx or _Ctx()
	user = ctx.user
	closed = row.status in policy.CLOSED
	source = row.custom_source or policy.MANUAL
	return {
		"name": row.name,
		"goal_name": row.goal_name,
		"employee": row.employee,
		"employee_name": row.employee_name,
		"start_date": str(row.start_date) if row.start_date else None,
		"end_date": str(row.end_date) if row.end_date else None,
		"status": row.status,
		"progress": flt(row.progress),
		"target_value": flt(row.custom_target_value),
		"achieved_value": flt(row.custom_achieved_value),
		"unit": row.custom_unit or None,
		"measurement": row.custom_measurement or None,
		"source": source,
		"auto": source in sources.AUTO,
		"assignment": row.custom_assignment or None,
		"assigned_by": row.custom_assigned_by or None,
		"assigned_by_name": ctx.user_name(row.custom_assigned_by),
		"closure_remarks": row.custom_closure_remarks or None,
		"result": row.custom_result or None,
		"next_step": row.custom_next_step or None,
		"weight": flt(row.get("custom_weight")),
		"rag": scoring.rag(row, amber=ctx.amber),
		"queries": [_query_dict(q, ctx) for q in row.get("custom_queries") or []],
		"can_ask": ctx.can_ask(row),
		"can_answer": ctx.can_answer(row),
		"closed": closed,
		"overdue": _overdue(row),
		"can_update": not closed and source == policy.MANUAL and ctx.can_update(row.employee),
		"can_close": not closed and ctx.can_close(row.employee),
	}


# helpers


def _ess_version() -> str | None:
	"""The X-Future-ESS-Version header of the request (None outside a request)."""
	if not getattr(frappe.local, "request", None):
		return None
	return frappe.get_request_header("X-Future-ESS-Version")


def _query_dict(q, ctx: "_Ctx | None" = None) -> dict:
	name = ctx.user_name if ctx else _user_name
	return {
		"question": q.question,
		"asked_by": q.asked_by,
		"asked_by_name": name(q.asked_by),
		"asked_on": str(q.asked_on) if q.asked_on else None,
		"answer": q.answer or None,
		"answered_by": q.answered_by,
		"answered_by_name": name(q.answered_by),
		"answered_on": str(q.answered_on) if q.answered_on else None,
	}


def _attach_queries(rows) -> None:
	"""Give list rows (get_all, no child tables) their custom_queries in one read."""
	if not rows:
		return
	queries = frappe.get_all(
		"Goal Query",
		filters={"parent": ("in", [r.name for r in rows]), "parenttype": "Goal"},
		fields=["parent", "question", "asked_by", "asked_on", "answer", "answered_by", "answered_on"],
		order_by="idx asc",
	)
	for row in rows:
		row["custom_queries"] = [q for q in queries if q.parent == row.name]


def _meets(row, first, last) -> bool:
	"""The goal's start..end meets first..last (an open end on either side meets; no dates: always)."""
	if last and row.start_date and getdate(row.start_date) > last:
		return False
	return not (first and row.end_date and getdate(row.end_date) < first)


def _score_parts(rows) -> dict:
	"""The score and weight total, Archived goals left out (as in the appraisal)."""
	total = scoring.score(r for r in rows if r.status != "Archived")
	return {"score": total["score"], "weight_total": total["weight_total"]}


def _readable(name: str):
	if not frappe.db.exists("Goal", name):
		frappe.throw(_("Goal {0} not found.").format(name), frappe.DoesNotExistError)
	doc = frappe.get_doc("Goal", name)
	if not goal_has_permission(doc, "read"):
		frappe.throw(_("You cannot see this goal."), frappe.PermissionError)
	return doc


def _calculated_from(name: str) -> dict:
	trace = sources.trace(name)
	logs, invoices = trace["logs"], trace["invoices"]
	return {
		"value": flt(trace["value"]),
		"lead_count": len(logs),
		"invoice_count": len([i for i in invoices if not cint(i.is_return)]),
		"logs": [
			{
				"name": r.name,
				"student_name": r.student_name,
				"lead": r.lead_reference,
				"approved_on": str(r.approved_on) if r.approved_on else None,
			}
			for r in logs
		],
		"invoices": [
			{
				"name": r.name,
				"posting_date": str(r.posting_date) if r.posting_date else None,
				"customer_name": r.customer_name,
				"grand_total": flt(r.grand_total),
				"is_return": bool(cint(r.is_return)),
			}
			for r in invoices
		],
	}


def _team_filters(department: str | None) -> dict | None:
	"""Goal filters for the caller's team (None: an empty team). 403 for a caller with no team scope."""
	user = frappe.session.user
	unrestricted = policy.unrestricted(user)
	hod = policy.hod_departments(user)
	reportees = policy.reportees(user)
	if not (unrestricted or hod or reportees):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	own = policy.own_employees(user)
	filters = {"is_group": 0}
	employee_filters = {}
	if department:
		employee_filters["department"] = ("in", _subtree(department))
	if unrestricted:
		if own:
			employee_filters["name"] = ("not in", own)
		if employee_filters:
			filters["employee"] = ("in", frappe.get_all("Employee", employee_filters, pluck="name") or [""])
		return filters
	scope = set(reportees)
	if hod:
		scope.update(frappe.get_all("Employee", {"department": ("in", hod)}, pluck="name"))
	scope -= set(own)
	if department:
		scope &= set(frappe.get_all("Employee", employee_filters, pluck="name"))
	if not scope:
		return None
	filters["employee"] = ("in", sorted(scope))
	return filters


def _status_filter(filters: dict, status: str | None) -> None:
	if not status:
		return
	if status == "Open":
		filters["status"] = ("not in", policy.CLOSED)
	elif status == "Overdue":
		filters["status"] = ("not in", policy.CLOSED)
		filters["end_date"] = ("<", today())
	else:
		filters["status"] = status


def _subtree(department: str) -> list[str]:
	bounds = frappe.db.get_value("Department", department, ["lft", "rgt"], as_dict=True)
	if not bounds:
		return [""]
	return frappe.get_all(
		"Department", filters={"lft": (">=", bounds.lft), "rgt": ("<=", bounds.rgt)}, pluck="name"
	)


def _overdue(row) -> bool:
	return row.status not in policy.CLOSED and bool(row.end_date) and getdate(row.end_date) < getdate(today())


def _sorted(rows: list[dict]) -> list[dict]:
	return sorted(rows, key=lambda r: r["closed"])  # stable: keeps the deadline order within each


def _totals_zero() -> dict:
	return {
		"count": 0,
		"completed": 0,
		"pending": 0,
		"overdue": 0,
		"green": 0,
		"amber": 0,
		"red": 0,
		"target_sum": {},
		"achieved_sum": {},
	}


def _add(bucket: dict, row, amber: int) -> None:
	bucket["count"] += 1
	if row.status == flow.COMPLETED:
		bucket["completed"] += 1
	if row.status not in policy.CLOSED:
		bucket["pending"] += 1
	if _overdue(row):
		bucket["overdue"] += 1
	bucket[scoring.rag(row, amber=amber).lower()] += 1
	unit = row.custom_unit or UNITS[0]
	for key, value in (("target_sum", row.custom_target_value), ("achieved_sum", row.custom_achieved_value)):
		bucket[key][unit] = flt(bucket[key].get(unit, 0) + flt(value), 2)


def _percent(bucket: dict) -> None:
	"""% achieved per unit (achieved / target x 100, 2 decimals; None without a target)."""
	bucket["achieved_percent"] = {
		unit: flt(bucket["achieved_sum"].get(unit, 0) / target * 100, 2) if target else None
		for unit, target in bucket["target_sum"].items()
	}


def _departments_of(employees: set[str]) -> dict[str, str]:
	if not employees:
		return {}
	return dict(
		frappe.get_all(
			"Employee", filters={"name": ("in", list(employees))}, fields=["name", "department"], as_list=True
		)
	)


def _all_departments() -> list[str]:
	return frappe.get_all(
		"Department", filters={"name": ("!=", "All Departments"), "disabled": 0}, pluck="name"
	)


def _department_rows(names: list[str]) -> list[dict]:
	if not names:
		return []
	return frappe.get_all(
		"Department",
		filters={"name": ("in", names)},
		fields=["name", "department_name"],
		order_by="department_name asc, name asc",
	)


def _designations(unrestricted: bool, departments: list[str]) -> list[str]:
	"""Designations the caller may assign to: all for HR / management; else those held by active
	employees of the departments they head."""
	if unrestricted:
		return frappe.get_all("Designation", pluck="name", order_by="name asc")
	if not departments:
		return []
	return sorted(
		set(
			frappe.get_all(
				"Employee",
				filters={
					"status": policy.ACTIVE,
					"department": ("in", departments),
					"designation": ("is", "set"),
				},
				pluck="designation",
			)
		)
	)


def _user_name(user: str | None) -> str | None:
	if not user:
		return None
	return frappe.db.get_value("User", user, "full_name") or user
