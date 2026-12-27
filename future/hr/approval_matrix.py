"""Import HR's HOD and approval matrix sheet ("HOD and Leave Approval") onto Employees.

One row per employee, found by the "New ID" column (the Employee ID). Columns are found by their
header, in any order, on the first rows of the first sheet:
- "Hod ID" -> custom_hod, "RM ID" -> reports_to, "L1 ID" .. "L4 ID" -> custom_approval_level_1 .. 4:
  the matrix, set exactly as the sheet says (an empty cell clears the field);
- "Division", "Function", "Programme" -> custom_division / custom_function / custom_programme: filled
  only from a non-empty cell ("NA" counts as empty), never cleared; a missing master value is created.

Never creates employees, never changes status, department or anything else. Rows whose employee does
not exist are skipped; a cell naming an employee who does not exist, or the employee themself as
reporting manager or approval level, is left out (the rest of the row still applies). An employee named
as their own HOD is kept: it marks a head (future.hr.hod).

Dry run by default: `apply=0` reports what would change; `apply=1` saves each Employee (with its hooks:
routing guard, open requests re-pointed) and reports what changed."""

import io

import frappe
from frappe import _
from frappe.utils import cint

MANAGER_ROLES = ("System Manager", "HR Manager")
ID_HEADER = "new id"
EMPLOYEE_COLUMNS = {
	"hod id": "custom_hod",
	"rm id": "reports_to",
	"l1 id": "custom_approval_level_1",
	"l2 id": "custom_approval_level_2",
	"l3 id": "custom_approval_level_3",
	"l4 id": "custom_approval_level_4",
}
MASTER_COLUMNS = {
	"division": ("custom_division", "Employee Division", "division_name"),
	"function": ("custom_function", "Employee Function", "function_name"),
	"programme": ("custom_programme", "Employee Programme", "programme_name"),
}
EMPTY = {"", "na", "n/a", "-", "nil", "none"}
# Fields where the employee themself is never a valid value.
NOT_SELF = {"reports_to", *(f"custom_approval_level_{n}" for n in range(1, 5))}
SAVEPOINT = "approval_matrix_row"


def _text(value) -> str:
	if value is None:
		return ""
	return " ".join(str(value).split())


def _empty(value: str) -> bool:
	return value.strip().lower() in EMPTY


def read_rows(content: bytes) -> tuple[dict[str, int], list[tuple]]:
	"""({header: column index}, data rows) of the first sheet: the header row is the first of the first
	ten rows with a "New ID" cell."""
	from openpyxl import load_workbook

	sheet = load_workbook(io.BytesIO(content), read_only=True, data_only=True).worksheets[0]
	rows = list(sheet.iter_rows(values_only=True))
	for index, row in enumerate(rows[:10]):
		headers = {_text(cell).lower(): i for i, cell in enumerate(row) if _text(cell)}
		if ID_HEADER in headers:
			return headers, rows[index + 1 :]
	frappe.throw(_('No "New ID" column found in the first rows of the first sheet.'))


def plan(content: bytes) -> dict:
	"""What the sheet would change: {"changes": [{employee, name, set: {field: [old, new]}}],
	"skipped": [...], "problems": [...], "new_masters": {doctype: [values]}}."""
	headers, rows = read_rows(content)
	id_col = headers[ID_HEADER]
	matrix = {field: headers[h] for h, field in EMPLOYEE_COLUMNS.items() if h in headers}
	masters = {h: spec for h, spec in MASTER_COLUMNS.items() if h in headers}
	fields = ["name", "employee_name", *matrix, *(spec[0] for spec in masters.values())]
	existing = {e.name: e for e in frappe.get_all("Employee", fields=fields)}
	known_masters = {spec[1]: set(frappe.get_all(spec[1], pluck="name")) for spec in masters.values()}
	result = {"changes": [], "skipped": [], "problems": [], "new_masters": {}}
	seen = set()
	for row in rows:
		employee = _text(row[id_col]) if id_col < len(row) else ""
		if not employee or _empty(employee):
			continue
		if employee in seen:
			result["problems"].append(_("{0}: listed more than once; the first row is used").format(employee))
			continue
		seen.add(employee)
		current = existing.get(employee)
		if not current:
			result["skipped"].append(employee)
			continue
		updates = {}
		for field, col in matrix.items():
			value = _text(row[col]) if col < len(row) else ""
			value = "" if _empty(value) else value
			if value and value not in existing:
				result["problems"].append(
					_("{0}: {1} {2} is not an employee; left out").format(employee, _label(field), value)
				)
				value = ""
			if value == employee and field in NOT_SELF:
				result["problems"].append(
					_("{0}: cannot be their own {1}; left out").format(employee, _label(field))
				)
				value = ""
			if (current.get(field) or "") != value:
				updates[field] = [current.get(field) or "", value]
		for header, (field, doctype, _title) in masters.items():
			col = headers[header]
			value = _text(row[col]) if col < len(row) else ""
			if _empty(value):
				continue
			if value not in known_masters[doctype]:
				result["new_masters"].setdefault(doctype, [])
				if value not in result["new_masters"][doctype]:
					result["new_masters"][doctype].append(value)
			if (current.get(field) or "") != value:
				updates[field] = [current.get(field) or "", value]
		if updates:
			result["changes"].append({"employee": employee, "name": current.employee_name, "set": updates})
	return result


def _label(field: str) -> str:
	return {
		"custom_hod": "HOD",
		"reports_to": "Reporting Manager",
		**{f"custom_approval_level_{n}": f"Approval Level {n}" for n in range(1, 5)},
	}.get(field, field)


def apply_plan(result: dict) -> dict:
	"""Create the missing master values, then save each changed Employee (one savepoint each: a row
	that fails is reported in "failed" and the others still apply)."""
	for doctype, values in result["new_masters"].items():
		title = next(spec[2] for spec in MASTER_COLUMNS.values() if spec[1] == doctype)
		for value in values:
			if not frappe.db.exists(doctype, value):
				frappe.get_doc({"doctype": doctype, title: value}).insert()
	applied, failed = [], []
	for change in result["changes"]:
		frappe.db.savepoint(SAVEPOINT)
		try:
			doc = frappe.get_doc("Employee", change["employee"])
			for field, (_old, new) in change["set"].items():
				doc.set(field, new or None)
			doc.save()
			applied.append(change["employee"])
		except (frappe.QueryDeadlockError, frappe.QueryTimeoutError):
			raise
		except Exception as error:  # noqa: BLE001 - one row failing must not stop the rest; reported
			frappe.db.rollback(save_point=SAVEPOINT)
			frappe.clear_messages()
			failed.append({"employee": change["employee"], "error": str(error)[:300]})
	return {"applied": applied, "failed": failed}


@frappe.whitelist(methods=["POST"])
def import_matrix(file_url: str, apply: int = 0) -> dict:
	"""Read an uploaded sheet (a File's file_url) and report (apply=0) or apply (apply=1) the matrix.
	HR Manager / System Manager only."""
	frappe.only_for(MANAGER_ROLES)
	file = frappe.get_doc("File", {"file_url": file_url})
	with open(file.get_full_path(), "rb") as handle:
		result = plan(handle.read())
	summary = {
		"to_change": len(result["changes"]),
		"skipped_not_found": result["skipped"],
		"problems": result["problems"],
		"new_masters": result["new_masters"],
		"changes": result["changes"],
	}
	if cint(apply):
		summary.update(apply_plan(result))
	return summary
