"""The "Apply Travel Defaults" HR action (Future HR Settings): fills the travel policy's tables (FHP001)
where they are empty, creates the four Employee Grades and the travel Expense Claim Types when missing,
and maps designations to grades from Annexure 1.

Run it as a dry run first: it then only says what it would change. It never changes a value HR has
set, and it remembers what it applied (`travel_defaults_applied`): an entry it applied that HR has since
changed or deleted is kept as HR left it. It never turns the travel policy on."""

import json
import re

import frappe
from frappe import _
from frappe.utils import cint, escape_html, flt

from future.hr.travel.policy import (
	ASSOCIATES,
	CLAIM_TYPES,
	GRADES,
	MIDDLE,
	PRIMARY,
	SETTINGS,
	TABLES,
	TOP,
)

APPLIED_FIELD = "travel_defaults_applied"
CREATED = "__created__"  # entry field: the action created this record
ROW = "__row__"  # entry field: the action added this table row (or, in the matrix, this nature's rows)
MANAGER_ROLES = ("HR Manager", "System Manager")
CLAIM_TYPE = "Expense Claim Type"
GRADE = "Employee Grade"
MATRIX = "travel_approval_matrix"

# -- the policy's values ---------------------------------------------------------------------------

# Annexure 1: grade -> entries; an entry is its Annexure wording followed by the other names that
# match it (abbreviations, singulars). Designations are matched without regard to case or spacing.
ANNEXURE = {
	TOP: (
		("Chairman",),
		("Managing Director", "MD"),
		("CEO", "Chief Executive Officer"),
		("COO", "Chief Operating Officer"),
		("CFO", "Chief Financial Officer"),
		("CTO", "Chief Technology Officer"),
		("Director",),
		("Senior Vice President", "SVP"),
		("Vice President", "VP"),
		("Associate Vice President", "AVP"),
	),
	MIDDLE: (
		("General Manager", "GM"),
		("Deputy General Manager", "DGM"),
		("Associate General Manager", "AGM"),
	),
	PRIMARY: (
		("Senior Manager",),
		("Manager",),
		("Associate Manager",),
		("Assistant Manager",),
		("Academic Director",),
		("Academic/Zonal Head", "Academic Head", "Zonal Head"),
		("Academic/Zonal Coordinator", "Academic Coordinator", "Zonal Coordinator"),
		("Faculties", "Faculty"),
	),
	ASSOCIATES: (
		("Team Leads", "Team Lead", "Team Leader"),
		("Senior Associates / Executives", "Senior Associate", "Senior Executive"),
		("Associates / Executives", "Associate", "Executive"),
		("Junior Associates / Executives", "Junior Associate", "Junior Executive"),
	),
}

# City classification; each city followed by other names it goes by. Any other city is category C.
CITIES = {
	"A": (
		("Bengaluru", "Bangalore"),
		("Chennai", "Madras"),
		(
			"Delhi NCR",
			"Delhi",
			"New Delhi",
			"Gurugram",
			"Gurgaon",
			"Noida",
			"Greater Noida",
			"Ghaziabad",
			"Faridabad",
		),
		("Hyderabad",),
		("Kolkata", "Calcutta"),
		("Mumbai", "Bombay"),
		("Pune",),
		("Ahmedabad",),
	),
	"B": (
		("Kochi", "Cochin", "Ernakulam"),
		("Thiruvananthapuram", "Trivandrum"),
		("Kozhikode", "Calicut"),
		("Coimbatore",),
		("Mysuru", "Mysore"),
		("Indore",),
		("Jaipur",),
		("Lucknow",),
		("Bhubaneswar",),
		("Chandigarh",),
		("Nagpur",),
		("Visakhapatnam", "Vizag"),
		("Vijayawada",),
	),
}

# Local conveyance: (grade, vehicle, rate per km, km limit per day, odometer photos required).
# The policy groups Middle and Primary Management; Associates have no four-wheeler rate.
CONVEYANCE = (
	(TOP, "Four-Wheeler", 12, 100, 0),
	(TOP, "Two-Wheeler", 7, 50, 0),
	(MIDDLE, "Four-Wheeler", 10, 100, 1),
	(MIDDLE, "Two-Wheeler", 5, 50, 1),
	(PRIMARY, "Four-Wheeler", 10, 100, 1),
	(PRIMARY, "Two-Wheeler", 5, 50, 1),
	(ASSOCIATES, "Two-Wheeler", 6, 50, 1),
)

# per day (DA) and per night incl. taxes (hotel), by city category A / B / C
DA = {
	TOP: (1500, 1250, 1000),
	MIDDLE: (1000, 1000, 800),
	PRIMARY: (750, 600, 600),
	ASSOCIATES: (600, 500, 500),
}
HOTEL = {
	TOP: (8000, 6000, 4500),
	MIDDLE: (3500, 3000, 2500),
	PRIMARY: (2500, 2500, 2000),
	ASSOCIATES: (2000, 2000, 1750),
}

# Travel entitlement matrix: the classes each grade may use, its entitled class and every cheaper one
# (the policy asks for the most economical mode). (class, approval required)
NO_VANDE_BHARAT = "Excluding Vande Bharat trains"
RAIL = ("AC 1-Tier", "AC 2-Tier", "AC 3-Tier", "Sleeper")
FARES = {
	TOP: {
		"Air": (("Business", 0), ("Economy", 0)),
		"Rail": [(c, 0) for c in RAIL],
		"Bus": [
			(c, 0)
			for c in ("Volvo", "AC Sleeper", "Multi-Axle", "Semi-Sleeper", "AC Seater", "Non-AC Sleeper")
		],
	},
	MIDDLE: {
		"Air": (("Economy", 0),),
		"Rail": [(c, 0) for c in RAIL[1:]],
		"Bus": [(c, 0) for c in ("Volvo", "AC Sleeper", "Semi-Sleeper", "AC Seater", "Non-AC Sleeper")],
	},
	PRIMARY: {
		"Air": (("Economy", 1),),
		"Rail": [(c, 0) for c in RAIL[2:]],
		"Bus": [(c, 0) for c in ("AC Sleeper", "Semi-Sleeper", "AC Seater", "Non-AC Sleeper")],
	},
	ASSOCIATES: {
		"Air": (("Economy", 1),),
		"Rail": [(c, 0) for c in RAIL[3:]],
		"Bus": [(c, 0) for c in ("AC Seater", "Semi-Sleeper", "Non-AC Sleeper")],
	},
}

# Approval matrix: nature -> approvers in order
APPROVALS = {
	"Local Conveyance": ("Reporting Manager / Department Head",),
	"Inland Travel": ("Department Head", "HR Head"),
	"Travel Advance": ("Department Head", "HR Head", "Finance Head"),
	"Policy Exception": ("HR Head", "Management"),
	"Upgrade": ("HR Head / Management",),
}

# table field -> (key fields, value fields)
TABLE_FIELDS = {
	"travel_designation_grades": (("designation",), ("grade",)),
	"travel_city_categories": (("city",), ("category",)),
	"travel_conveyance_rates": (("grade", "vehicle"), ("rate", "km_limit", "odometer_required")),
	"travel_da_rates": (("grade", "city_category"), ("amount",)),
	"travel_hotel_limits": (("grade", "city_category"), ("amount",)),
	"travel_fare_entitlements": (("grade", "mode", "travel_class"), ("approval_required", "remarks")),
}


def _norm(value) -> str:
	return re.sub(r"\s*/\s*", "/", " ".join(str(value or "").lower().split()))


def annexure_grade(designation) -> str | None:
	"""The Annexure 1 grade of a designation name, matched without regard to case or spacing."""
	key = _norm(designation)
	for grade, entries in ANNEXURE.items():
		if any(_norm(name) == key for entry in entries for name in entry):
			return grade
	return None


def _policy_rows(designations) -> dict:
	"""table field -> [values dict], from the policy (and the site's designations for the grade map)."""
	categories = ("A", "B", "C")
	return {
		"travel_designation_grades": [
			{"designation": d, "grade": annexure_grade(d)} for d in designations if annexure_grade(d)
		],
		"travel_city_categories": [
			{"city": city, "category": category}
			for category, entries in CITIES.items()
			for entry in entries
			for city in entry
		],
		"travel_conveyance_rates": [
			{"grade": g, "vehicle": v, "rate": r, "km_limit": km, "odometer_required": odo}
			for g, v, r, km, odo in CONVEYANCE
		],
		"travel_da_rates": [
			{"grade": g, "city_category": c, "amount": a}
			for g, amounts in DA.items()
			for c, a in zip(categories, amounts, strict=True)
		],
		"travel_hotel_limits": [
			{"grade": g, "city_category": c, "amount": a}
			for g, amounts in HOTEL.items()
			for c, a in zip(categories, amounts, strict=True)
		],
		"travel_fare_entitlements": [
			{
				"grade": g,
				"mode": mode,
				"travel_class": cls,
				"approval_required": approval,
				"remarks": NO_VANDE_BHARAT if mode == "Rail" and g in (PRIMARY, ASSOCIATES) else "",
			}
			for g, modes in FARES.items()
			for mode, classes in modes.items()
			for cls, approval in classes
		],
	}


# -- the action ------------------------------------------------------------------------------------


@frappe.whitelist(methods=["POST"])
def apply_travel_defaults(dry_run=1) -> dict:
	"""Fill the travel policy's defaults in where they are missing and the action has not filled them
	before. As a dry run (the default) nothing changes and the result lists what would. Returns
	{dry_run, changes, kept, notes}; each change is {action, doctype, name, field, label, old, new};
	`kept` lists policy values HR has set differently, or deleted after an earlier apply (kept)."""
	frappe.only_for(MANAGER_ROLES)
	dry_run = bool(cint(dry_run))
	plan = _Plan()
	plan.build()
	if plan.changes and not dry_run:
		plan.apply()
		_comment(plan.changes, plan.notes)
	return {"dry_run": dry_run, "changes": plan.changes, "kept": plan.kept, "notes": plan.notes}


def applied_entries() -> set[tuple[str, str, str]]:
	"""The (doctype, name, field) entries the action has applied."""
	raw = frappe.db.get_single_value(SETTINGS, APPLIED_FIELD)
	try:
		return {tuple(entry) for entry in json.loads(raw or "[]")}
	except (TypeError, ValueError):
		return set()


def unmatched_designations() -> list[str]:
	"""Designations with no Designation → Grade row that match no Annexure 1 entry: HR maps them by hand."""
	mapped = {
		_norm(d)
		for d in frappe.get_all(
			TABLES["travel_designation_grades"],
			filters={"parent": SETTINGS, "parentfield": "travel_designation_grades"},
			pluck="designation",
		)
	}
	return sorted(
		d
		for d in frappe.get_all("Designation", pluck="name")
		if _norm(d) not in mapped and not annexure_grade(d)
	)


def _blank(value) -> bool:
	return value is None or value == "" or (isinstance(value, int | float) and not value)


def _same(current, policy) -> bool:
	if isinstance(policy, int | float):
		return flt(current) == flt(policy)
	return _norm(current) == _norm(policy)


def _key(values, fields) -> str:
	return " / ".join(str(values.get(f) or "") for f in fields)


class _Plan:
	def __init__(self):
		self.applied = applied_entries()
		self.changes, self.kept, self.notes = [], [], []
		self.remember: set[tuple[str, str, str]] = set()
		self.new_grades: list[str] = []
		self.new_rows: dict[str, list[dict]] = {}
		self.fills: list[tuple[str, str, str, object]] = []  # (child doctype, row name, field, value)
		self.new_types: dict[str, str] = {}  # name -> item
		self.type_items: dict[str, str] = {}  # existing type -> item
		self.meta = frappe.get_meta(SETTINGS)

	# -- planning --------------------------------------------------------------------------------

	def build(self):
		self._grades()
		designations = frappe.get_all("Designation", pluck="name", order_by="name asc")
		for field, rows in _policy_rows(designations).items():
			self._table(field, rows)
		self._matrix()
		self._claim_types()
		self._notes(designations)

	def _grades(self):
		self.grades = set(frappe.get_all(GRADE, pluck="name"))
		for grade in GRADES:
			if grade in self.grades:
				continue
			if (GRADE, grade, CREATED) in self.applied:
				self.kept.append(_kept(GRADE, grade, None, _("Employee Grade (deleted)"), None, grade))
				continue
			self.new_grades.append(grade)
			self.grades.add(grade)
			self._change(
				"create", GRADE, grade, None, _("New Employee Grade"), None, grade, (GRADE, grade, CREATED)
			)

	def _existing(self, field):
		return frappe.get_all(
			TABLES[field],
			filters={"parent": SETTINGS, "parenttype": SETTINGS, "parentfield": field},
			fields=["*"],
			order_by="idx asc",
		)

	def _table(self, field, rows):
		child = TABLES[field]
		child_meta = frappe.get_meta(child)
		key_fields, value_fields = TABLE_FIELDS[field]
		table_label = _(self.meta.get_label(field))
		existing = {}
		for row in self._existing(field):
			existing.setdefault(_norm(_key(row, key_fields)), row)
		for values in rows:
			if "grade" in values and values["grade"] not in self.grades:
				continue  # its grade was deleted by HR
			key = _key(values, key_fields)
			current = existing.get(_norm(key))
			row_entry = (child, key, ROW)
			if current is None:
				if row_entry in self.applied:
					self.kept.append(
						_kept(child, key, None, _("{0} row (deleted)").format(table_label), None, key)
					)
					continue
				self.new_rows.setdefault(field, []).append(values)
				shown = ", ".join(
					f"{_(child_meta.get_label(f))} {values[f]}" for f in value_fields if not _blank(values[f])
				)
				self._change("add", child, key, None, table_label, None, shown, row_entry)
				continue
			for f in value_fields:
				policy, now = values[f], current.get(f)
				if _same(now, policy):
					continue
				label = f"{table_label}: {_(child_meta.get_label(f))}"
				remembered = row_entry in self.applied or (child, key, f) in self.applied
				fillable = child_meta.get_field(f).fieldtype != "Check"
				if _blank(now) and not remembered and fillable:
					self.fills.append((child, current.name, f, policy))
					self._change("set", child, key, f, label, now, policy, (child, key, f))
				else:
					self.kept.append(_kept(child, key, f, label, now, policy))

	def _matrix(self):
		child = TABLES[MATRIX]
		label = _(self.meta.get_label(MATRIX))
		by_nature = {}
		for row in self._existing(MATRIX):
			by_nature.setdefault(row.nature, []).append(row.level)
		for nature, levels in APPROVALS.items():
			entry = (child, nature, ROW)
			if nature in by_nature:  # HR's approvers for this nature: never added to
				if tuple(by_nature[nature]) != levels:
					self.kept.append(
						_kept(
							child, nature, "level", label, " → ".join(by_nature[nature]), " → ".join(levels)
						)
					)
				continue
			if entry in self.applied:
				self.kept.append(
					_kept(child, nature, None, _("{0} row (deleted)").format(label), None, nature)
				)
				continue
			self.new_rows.setdefault(MATRIX, []).extend({"nature": nature, "level": lv} for lv in levels)
			self._change("add", child, nature, "level", label, None, " → ".join(levels), entry)

	def _claim_types(self):
		if not frappe.get_meta(CLAIM_TYPE).has_field("custom_travel_item"):
			self.notes.append(
				_("Expense Claim Type has no Travel Item field yet (run migrate): claim types skipped.")
			)
			return
		marked = {
			t.custom_travel_item
			for t in frappe.get_all(
				CLAIM_TYPE, filters={"custom_travel_item": ("is", "set")}, fields=["custom_travel_item"]
			)
		}
		label = _(frappe.get_meta(CLAIM_TYPE).get_label("custom_travel_item"))
		for item, name in CLAIM_TYPES.items():
			if item in marked:
				continue
			created, field_entry = (CLAIM_TYPE, name, CREATED), (CLAIM_TYPE, name, "custom_travel_item")
			remembered = created in self.applied or field_entry in self.applied
			if frappe.db.exists(CLAIM_TYPE, name):
				now = frappe.db.get_value(CLAIM_TYPE, name, "custom_travel_item")
				if now:
					self.notes.append(
						_("Expense Claim Type {0} is marked {1}: no claim type is marked {2}.").format(
							name, now, item
						)
					)
				elif remembered:
					self.kept.append(_kept(CLAIM_TYPE, name, "custom_travel_item", label, now, item))
				else:
					self.type_items[name] = item
					self._change("set", CLAIM_TYPE, name, "custom_travel_item", label, now, item, field_entry)
			elif remembered:
				self.kept.append(_kept(CLAIM_TYPE, name, None, _("Expense Claim Type (deleted)"), None, name))
			else:
				self.new_types[name] = item
				self._change(
					"create", CLAIM_TYPE, name, None, _("New Expense Claim Type"), None, item, created
				)

	def _notes(self, designations):
		unmatched = unmatched_designations()
		if unmatched:
			active = dict(
				frappe.db.sql(
					"select designation, count(*) from tabEmployee where status = 'Active' "
					"and ifnull(designation, '') != '' group by designation"
				)
			)
			shown = [
				_("{0} (active employees: {1})").format(d, active[d]) if active.get(d) else d
				for d in unmatched
			]
			self.notes.append(
				_("Designations matching no Annexure 1 grade — map them in Designation → Grade: {0}.").format(
					", ".join(shown)
				)
			)
		on_site = {_norm(d) for d in designations}
		missing = [
			entry[0]
			for entries in ANNEXURE.values()
			for entry in entries
			if not any(_norm(name) in on_site for name in entry)
		]
		if missing:
			self.notes.append(
				_("Annexure 1 designations not found on this site: {0}.").format(", ".join(missing))
			)
		blank_users = [
			_(self.meta.get_label(f))
			for f in ("travel_hr_head", "travel_finance_head", "travel_management_user")
			if not frappe.db.get_single_value(SETTINGS, f)
		]
		if blank_users:
			self.notes.append(
				_("Set the approvers in Travel & Reimbursement: {0}.").format(", ".join(blank_users))
			)
		if self.new_types:
			self.notes.append(
				_(
					"Set the default expense account of each company on the new Expense Claim Types: {0}."
				).format(", ".join(self.new_types))
			)
		no_grade = frappe.db.count("Employee", {"status": "Active", "grade": ("is", "not set")})
		if no_grade:
			self.notes.append(
				_(
					"{0} active employees have no grade. With the travel policy on, an employee saved without "
					"a grade gets the grade of their designation."
				).format(no_grade)
			)
		if not cint(frappe.db.get_single_value(SETTINGS, "travel_policy_enabled")):
			self.notes.append(
				_("The travel policy is off: nothing applies until Enable Travel Policy is ticked.")
			)

	def _change(self, action, doctype, name, field, label, old, new, entry):
		self.changes.append(
			{
				"action": action,
				"doctype": doctype,
				"name": name,
				"field": field,
				"label": label,
				"old": old,
				"new": new,
			}
		)
		self.remember.add(entry)

	# -- applying --------------------------------------------------------------------------------

	def apply(self):
		for grade in self.new_grades:
			frappe.get_doc({"doctype": GRADE, "__newname": grade}).insert(ignore_permissions=True)
		for field, rows in self.new_rows.items():
			idx = cint(
				frappe.db.sql(
					f"select max(idx) from `tab{TABLES[field]}` where parent = %s and parentfield = %s",
					(SETTINGS, field),
				)[0][0]
			)
			for values in rows:
				idx += 1
				frappe.get_doc(
					{
						"doctype": TABLES[field],
						"parent": SETTINGS,
						"parenttype": SETTINGS,
						"parentfield": field,
						"idx": idx,
						**values,
					}
				).db_insert()
		for child, row, field, value in self.fills:
			frappe.db.set_value(child, row, field, value, update_modified=False)
		for name, item in self.new_types.items():
			frappe.get_doc({"doctype": CLAIM_TYPE, "expense_type": name, "custom_travel_item": item}).insert(
				ignore_permissions=True
			)
		for name, item in self.type_items.items():
			frappe.db.set_value(CLAIM_TYPE, name, "custom_travel_item", item)
		entries = self.applied | self.remember
		frappe.db.set_single_value(SETTINGS, APPLIED_FIELD, json.dumps(sorted(entries)))
		frappe.clear_document_cache(SETTINGS, SETTINGS)


def _kept(doctype, name, field, label, value, policy) -> dict:
	"""A policy value HR set differently, or deleted after the action applied it: kept as HR's."""
	return {
		"doctype": doctype,
		"name": name,
		"field": field,
		"label": label,
		"value": value,
		"policy": policy,
		"status": _("kept (HR value)"),
	}


def _comment(changes, notes):
	"""What was applied, and what HR still has to do, on the settings' timeline."""
	lines = [
		f"{c['name']}: {c['label']} → {c['new']}"
		if c["action"] != "set"
		else f"{c['name']}: {c['label']} {_shown(c['old'])} → {c['new']}"
		for c in changes
	]
	content = "<br>".join(escape_html(line) for line in [_("Applied travel policy defaults:"), *lines])
	if notes:
		content += "<br><br>" + "<br>".join(escape_html(note) for note in notes)
	frappe.get_doc(
		{
			"doctype": "Comment",
			"comment_type": "Comment",
			"reference_doctype": SETTINGS,
			"reference_name": SETTINGS,
			"content": content,
		}
	).insert(ignore_permissions=True)


def _shown(value) -> str:
	return _("(blank)") if _blank(value) else str(value)
