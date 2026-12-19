"""Daily MRF check: an approved requisition past its TAT due date alerts HR, once per requisition."""

import frappe
from frappe.utils import cint, getdate, nowdate

from future.hr.mrf import notify
from future.hr.mrf.flow import APPROVED, DOCTYPE
from future.hr.performance.policy import settings

SAVEPOINT = "mrf_daily"


def run(today=None) -> dict:
	"""Returns {"alerted": n}. Does nothing while MRF is switched off."""
	counts = {"alerted": 0}
	if not cint(settings().get("mrf_enabled")):
		return counts
	day = getdate(today or nowdate())
	previous = frappe.session.user
	frappe.set_user("Administrator")
	try:
		# "is set" too: frappe compares an empty date as 0001-01-01, so a requisition approved before the
		# MRF flow (no TAT due) would read as overdue
		for name in frappe.get_all(
			DOCTYPE,
			[["status", "=", APPROVED], ["custom_tat_due", "is", "set"], ["custom_tat_due", "<", day]],
			pluck="name",
			order_by="name",
		):
			_guarded(counts, name)
	finally:
		frappe.set_user(previous)
	return counts


def _guarded(counts: dict, name: str) -> None:
	"""One broken requisition never stops the rest."""
	frappe.db.savepoint(SAVEPOINT)
	try:
		if notify.past_tat(frappe.get_doc(DOCTYPE, name)):
			counts["alerted"] += 1
	except Exception:  # noqa: BLE001 - logged below, the loop goes on
		frappe.db.rollback(save_point=SAVEPOINT)
		frappe.log_error(
			title=f"MRF: TAT alert failed for {name}", reference_doctype=DOCTYPE, reference_name=name
		)
