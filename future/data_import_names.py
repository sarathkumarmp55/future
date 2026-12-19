"""Data Import: map Link values written as a record's title (e.g. a user's full name) to the record.

Frappe's importer matches Link values by name only, so a sheet with "Amegha CS" in a Link-to-User
column (Lead User, Team Leader, Lead Manager, ...) stops at Fix Issues and asks to map or skip
every row. After Frappe fills the Value Mappings table on save, this fills each empty mapping whose
value equals the title of exactly ONE record of the linked DocType (case and spaces ignored).
Ambiguous or unknown values stay empty, so the user still maps or skips them as before.
"""

import frappe
from frappe.utils import cint, cstr


def _key(value) -> str:
	return " ".join(cstr(value).split()).casefold()


def _title_matches(doctype: str, values: set[str]) -> dict[str, str]:
	"""{normalised title: name} for titles that match exactly one record."""
	meta = frappe.get_meta(doctype)
	title_field = meta.title_field
	if not title_field or title_field == "name" or not meta.has_field(title_field):
		return {}

	filters = {title_field: ("in", sorted(values))}
	if doctype == "User":
		filters["enabled"] = 1
	elif meta.has_field("disabled"):
		filters["disabled"] = 0

	found: dict[str, list[str]] = {}
	for row in frappe.get_all(doctype, filters=filters, fields=["name", title_field]):
		found.setdefault(_key(row.get(title_field)), []).append(row.name)
	return {key: names[0] for key, names in found.items() if len(names) == 1}


def fill_title_mappings(doc, method=None) -> None:
	"""Data Import validate hook: pre-fill Value Mappings whose source is a unique record title."""
	pending: dict[str, list] = {}
	for row in doc.get("value_mappings") or []:
		if row.fieldtype != "Link" or not row.link_doctype or cint(row.create_new):
			continue
		if cstr(row.target_value).strip() or not cstr(row.source_value).strip():
			continue
		pending.setdefault(row.link_doctype, []).append(row)

	changed = False
	for doctype, rows in pending.items():
		# Match case-insensitively: query the values as written, the DB collation does the rest.
		values = {" ".join(cstr(r.source_value).split()) for r in rows}
		matches = _title_matches(doctype, values)
		for row in rows:
			name = matches.get(_key(row.source_value))
			if name:
				row.target_value = name
				changed = True

	# Saved warnings were built before these mappings; drop them so Fix Issues is re-checked.
	if changed and doc.get("template_warnings"):
		doc.template_warnings = ""
