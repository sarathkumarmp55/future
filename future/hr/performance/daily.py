"""Daily appraisal reminder: N days (appraisal_reminder_days) before an In Progress cycle ends, remind the
employees who have not self-submitted and the appraisers with an evaluation pending. At most one
reminder per person per appraisal per day, however often the job runs."""

import frappe
from frappe.utils import cint, date_diff, getdate, nowdate

from future.hr.performance import notify, policy

DOCTYPE = "Performance Appraisal"
SAVEPOINT = "performance_daily"


def run(today=None) -> dict:
	"""Returns {"reminded": n}. Does nothing while Performance is switched off."""
	counts = {"reminded": 0}
	conf = policy.settings()
	if not cint(conf.performance_enabled):
		return counts
	day = getdate(today or nowdate())
	days = cint(conf.appraisal_reminder_days)
	previous = frappe.session.user
	frappe.set_user("Administrator")
	try:
		for cycle in frappe.get_all(
			"Appraisal Cycle", {"status": "In Progress", "end_date": ("is", "set")}, ["name", "end_date"]
		):
			if date_diff(cycle.end_date, day) != days:
				continue
			for row in frappe.get_all(
				DOCTYPE,
				{"appraisal_cycle": cycle.name, "status": ("in", ("Not Started", "Self Submitted"))},
				pluck="name",
			):
				_guarded(counts, row, cycle.end_date, day)
	finally:
		frappe.set_user(previous)
	return counts


def _guarded(counts: dict, name: str, end_date, day) -> None:
	"""One broken appraisal never stops the rest."""
	frappe.db.savepoint(SAVEPOINT)
	try:
		doc = frappe.get_doc(DOCTYPE, name)
		user = notify.employee_user(doc) if doc.status == "Not Started" else notify.appraiser_user(doc)
		if notify.remind(doc, user, end_date, day):
			counts["reminded"] += 1
	except Exception:  # noqa: BLE001 - logged below, the loop goes on
		frappe.db.rollback(save_point=SAVEPOINT)
		frappe.log_error(
			title=f"Performance: reminder failed for {name}", reference_doctype=DOCTYPE, reference_name=name
		)
