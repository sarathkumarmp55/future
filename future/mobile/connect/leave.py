"""Leave screen extras for Future Connect: the leave types with their policy role, hint and balance."""

import frappe
from frappe.utils import flt

from future.mobile.api.v1 import leave as leave_api
from future.mobile.connect.context import connect_api, get_settings

# role -> the Future Connect Settings field holding that role's leave type
ROLE_FIELDS = (
	("CL", "cl_leave_type"),
	("SL", "sl_leave_type"),
	("EL", "el_leave_type"),
	("DOT", "dot_leave_type"),
	("COFF", "comp_off_leave_type"),
)


def fmt_days(value) -> str:
	"""1.0 -> "1", 1.5 -> "1.5"."""
	value = flt(value)
	return str(int(value)) if value == int(value) else str(value)


def role_of(leave_type: str, settings) -> str | None:
	for role, field in ROLE_FIELDS:
		if settings.get(field) and settings.get(field) == leave_type:
			return role
	return None


def hint_for(role: str | None, settings) -> str | None:
	if role == "CL":
		return f"{fmt_days(settings.cl_days_per_month)} per month"
	if role == "SL":
		return f"{fmt_days(settings.sl_days_per_month)} per month"
	if role == "EL":
		return f"{fmt_days(settings.el_min_days)}–{fmt_days(settings.el_max_days)} days"
	if role == "COFF":
		return f"Valid {fmt_days(settings.comp_off_valid_days)} days"
	return None


@connect_api(methods=["GET"])
def types() -> list[dict]:
	"""The leave types of api.v1.leave.types (same order, with their code, label and is_lwp) plus the
	policy role, hint and balance."""
	settings = get_settings()
	balances = {b["leave_type"]: b["balance"] for b in leave_api.balances()}
	rows = []
	for row in leave_api.types():
		name = row["leave_type"]
		role = role_of(name, settings)
		rows.append(
			{
				"leave_type": name,
				"code": row["code"],
				"label": row["label"],
				"is_lwp": row["is_lwp"],
				"role": role,
				"hint": hint_for(role, settings),
				"balance": balances.get(name),
			}
		)
	return rows
