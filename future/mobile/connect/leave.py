"""Leave screen extras for Future Connect: the leave types with their policy role, hint and balance."""

from frappe.utils import flt

from future.mobile.api.v1 import leave as leave_api
from future.mobile.connect import leave_rules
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


def hint_for(leave_type: str, role: str | None, settings) -> str | None:
	"""The leave type's limits in a few words, from its Future Leave Rules (with the Earned / DOT Leave
	settings filling blanks, as leave_rules applies them): "3–7 days", "at least 3 days", "up to 10
	days at a time", "up to 2 days a month". A type without such rules keeps the settings text of its
	role ("1 per month", "Valid 90 days")."""
	rules = leave_rules.rules_for(leave_type, settings)
	low = flt(rules.custom_min_days_per_application)
	high = flt(rules.custom_max_days_per_application)
	per_month = flt(rules.custom_max_days_per_month)
	parts = []
	if low and high:
		parts.append(f"{fmt_days(low)}–{fmt_days(high)} days")
	elif low:
		parts.append(f"at least {_days(low)}")
	elif high:
		parts.append(f"up to {_days(high)} at a time")
	if per_month:
		parts.append(f"up to {_days(per_month)} a month")
	if parts:
		return ", ".join(parts)
	if role == "CL":
		return f"{fmt_days(settings.cl_days_per_month)} per month"
	if role == "SL":
		return f"{fmt_days(settings.sl_days_per_month)} per month"
	if role == "COFF":
		return f"Valid {fmt_days(settings.comp_off_valid_days)} days"
	return None


def _days(value) -> str:
	"""1 -> "1 day", 2.5 -> "2.5 days"."""
	return f"{fmt_days(value)} {'day' if flt(value) == 1 else 'days'}"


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
				"hint": hint_for(name, role, settings),
				"balance": balances.get(name),
			}
		)
	return rows
