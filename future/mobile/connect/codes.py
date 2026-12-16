"""Leave codes of Future Connect: the short code, label and colour the app shows per leave type.

The codes live in the Leave Codes table of Future Connect Settings. A leave type that is not in
the table (added after the patch seeded it) still gets a distinct code, never a catch-all.
"""

import re

import frappe

from future.hr.consultant.policy import mco_leave_type
from future.mobile.connect.context import get_settings

LOP = "LOP"
MCO_CODE = "MCO"
MCO_LABEL = "Consultant Off"
# Settings field -> code, for the types a site has not put in the table yet
SETTING_CODES = {
	"cl_leave_type": "CL",
	"sl_leave_type": "SL",
	"el_leave_type": "EL",
	"dot_leave_type": "DOT",
	"comp_off_leave_type": "COFF",
}
# Every other code the calendar emits (attendance, holiday, regularisation) and the retired catch-all:
# a derived leave code never takes one of them.
CALENDAR_CODES = ("PR", "AB", "OD", "WO", "H", "RG", "LV")
RESERVED = frozenset({LOP, MCO_CODE, *SETTING_CODES.values(), *CALENDAR_CODES})


def _rows() -> list:
	return get_settings().get("leave_codes") or []


def code_map() -> dict[str, str]:
	"""leave_type -> code, from the table."""
	return {r.leave_type: r.code for r in _rows() if r.leave_type and r.code}


def initials(name: str, taken: set[str]) -> str:
	"""Initials of the words ("Maternity Leave" -> "ML"); when those are taken, or a single letter,
	the first three letters ("Paternity Leave" -> "PAT"); a number is added when even that is taken."""
	taken = set(taken) | RESERVED
	words = re.findall(r"[A-Za-z0-9]+", name or "")
	code = "".join(w[0] for w in words).upper()
	if len(code) < 2 or code in taken:
		code = "".join(words)[:3].upper()
	base, n = code, 1
	while not code or code in taken:
		n += 1
		code = f"{base}{n}"
	return code


def code_for(leave_type: str | None, lwps: set) -> str:
	"""The code of a leave type: LOP for leave without pay, the table's code, the settings' mapped
	type, MCO, else initials that clash with no other code."""
	if not leave_type:
		return ""
	if leave_type in lwps or leave_type == "Leave Without Pay":
		return LOP
	mapped = code_map()
	if leave_type in mapped:
		return mapped[leave_type]
	settings = get_settings()
	for field, code in SETTING_CODES.items():
		if settings.get(field) == leave_type:
			return code
	if leave_type == mco_leave_type():
		return MCO_CODE
	derived = _derived(mapped, lwps)
	return derived.get(leave_type) or initials(leave_type, set(mapped.values()) | set(derived.values()))


def _derived(mapped: dict, lwps: set) -> dict[str, str]:
	"""Codes of the leave types the table and the settings do not cover, in name order, so that two
	types with the same initials get distinct codes and the same ones every time."""
	settings = get_settings()
	known = set(mapped) | {settings.get(f) for f in SETTING_CODES} | {mco_leave_type(), "Leave Without Pay"}
	taken, out = set(mapped.values()), {}
	for name in sorted(frappe.get_all("Leave Type", filters={"is_lwp": 0}, pluck="name")):
		if name in known or name in lwps:
			continue
		out[name] = initials(name, taken)
		taken.add(out[name])
	return out


def label_for(leave_type: str) -> str:
	"""What the app calls a leave type: the table's label, "Consultant Off" for MCO, else its name."""
	if leave_type and leave_type == mco_leave_type():
		return MCO_LABEL
	for r in _rows():
		if r.leave_type == leave_type and r.label:
			return r.label
	return leave_type


def legend() -> list[dict]:
	"""One item per code of the table, for the calendar legend."""
	return [
		{"code": r.code, "label": label_for(r.leave_type), "colour": r.colour or ""}
		for r in _rows()
		if r.leave_type and r.code
	]
