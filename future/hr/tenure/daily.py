"""Daily Tenure Review job: raise, refresh, remind and cancel reviews, then tell HR what is late.

Same conventions as future/hr/resignation/exit.py: one employee at a time, a commit after each, a bad
employee is logged and the run goes on."""

import frappe
from frappe.utils import add_days, cint, getdate, nowdate

from future.hr.resignation import policy as resignation_policy
from future.hr.tenure import notify, policy

OPEN = ("Open", "Pending HR Decision")
GIVEN = ("Recommended", "Not Recommended")
SAVEPOINT = "tenure_daily"
COUNTS = ("created", "replaced", "reopened", "reminded", "cancelled")


def run(today=None) -> dict:
	"""Returns {created, replaced, reopened, reminded, cancelled}. Does nothing when switched off.

	cancelled counts every cancellation; replaced counts the reviews raised in place of one cancelled
	for a changed milestone date (those are not counted in created)."""
	counts = dict.fromkeys(COUNTS, 0)
	conf = policy.settings()
	if not cint(conf.tenure_enabled):
		return counts
	if not conf.tenure_start_from:
		# never "no cut-off": that would raise every past milestone at once
		frappe.log_error(
			title="Tenure: Start Reviews From is empty, the daily job did nothing",
			message="Set Start Reviews From in Future HR Settings.",
		)
		return counts
	previous = frappe.session.user
	frappe.set_user("Administrator")
	try:
		day = getdate(today or nowdate())
		for employee in _employees():
			_guarded(counts, employee, day)
		_guarded_digest(day)
	finally:
		frappe.set_user(previous)
	return counts


def _employees() -> list[str]:
	"""Active employees, plus anyone else who still has an open review (to cancel it)."""
	names = set(frappe.get_all("Employee", {"status": "Active"}, pluck="name"))
	names.update(frappe.get_all("Tenure Review", {"status": ("in", OPEN)}, pluck="employee"))
	return sorted(names)


def _guarded(counts: dict, employee: str, day) -> None:
	"""One broken employee never stops the rest."""
	frappe.db.savepoint(SAVEPOINT)
	try:
		mine = dict.fromkeys(COUNTS, 0)
		_process(employee, day, mine)
		frappe.db.commit()  # a later deadlock then loses at most the current employee
		for key, value in mine.items():
			counts[key] += value
	except Exception:  # noqa: BLE001 - logged below, the loop goes on
		try:
			frappe.db.rollback(save_point=SAVEPOINT)
		except Exception:  # noqa: BLE001 - a deadlock already ended the transaction and its savepoint
			frappe.db.rollback()
		frappe.log_error(
			title=f"Tenure: daily step failed for {employee}",
			reference_doctype="Employee",
			reference_name=employee,
		)


def _process(employee: str, day, counts: dict) -> None:
	if frappe.db.get_value("Employee", employee, "status") != "Active":
		for name in _open_names(employee):
			_cancel(name, "Employee is no longer active", counts)
		return
	due = {m.review_type: m.milestone_date for m in policy.milestones(employee)}
	replaced = set()
	for name, review_type, milestone in _open_rows(employee):
		current = due.get(review_type)
		if current is None:
			_cancel(name, "This review no longer applies", counts)
		elif getdate(milestone) != current:
			_cancel(name, f"Milestone date changed to {current}", counts)
			replaced.add(review_type)
	for name in _open_names(employee):
		_refresh_recommenders(frappe.get_doc("Tenure Review", name), counts)
	start_from = getdate(policy.settings().tenure_start_from)
	for review_type, milestone in due.items():
		if milestone < start_from or day < add_days(milestone, -policy.lead_days(review_type)):
			continue
		if frappe.db.exists(
			"Tenure Review",
			{
				"employee": employee,
				"review_type": review_type,
				"milestone_date": milestone,
				"status": ("!=", "Cancelled"),
			},
		):
			continue
		create_review(employee, review_type, milestone, day)
		counts["replaced" if review_type in replaced else "created"] += 1
	for name in _open_names(employee):
		_remind(frappe.get_doc("Tenure Review", name), day, counts)


def _open_names(employee: str) -> list[str]:
	return frappe.get_all("Tenure Review", {"employee": employee, "status": ("in", OPEN)}, pluck="name")


def _open_rows(employee: str) -> list:
	return frappe.get_all(
		"Tenure Review",
		{"employee": employee, "status": ("in", OPEN)},
		["name", "review_type", "milestone_date"],
		as_list=True,
	)


# creating


def create_review(employee: str, review_type: str, milestone_date, day=None) -> str:
	"""Raise a review for a milestone and tell the first recommender (or HR when nobody can recommend)."""
	rm_user, hod_user, reasons = resignation_policy.recommenders(employee)
	emp = frappe.db.get_value(
		"Employee", employee, ["employee_name", "department", "designation", "employment_type"], as_dict=True
	)
	doc = frappe.get_doc(
		{
			"doctype": "Tenure Review",
			"employee": employee,
			"employee_name": emp.employee_name,
			"department": emp.department,
			"designation": emp.designation,
			"employment_type": emp.employment_type,
			"review_type": review_type,
			"milestone_date": getdate(milestone_date),
			"due_on": getdate(day or nowdate()),
			"status": "Open",
			"rm_user": rm_user,
			"rm_recommendation": "Pending" if rm_user else "Skipped",
			"hod_user": hod_user,
			"hod_recommendation": "Pending" if hod_user else "Skipped",
		}
	)
	doc.flags.from_flow = True
	if not (rm_user or hod_user):
		doc.status = "Pending HR Decision"
	doc.insert(ignore_permissions=True)
	if reasons and not (rm_user and hod_user):
		doc.add_comment("Comment", "Recommendation step skipped: " + "; ".join(reasons) + ".")
	if doc.status == "Pending HR Decision":
		notify.hr_managers(doc, notify.no_manager_message(doc))
	else:
		notify.recommender(doc, rm_user or hod_user, notify.due_message(doc))
	return doc.name


# keeping open reviews current


def _cancel(name: str, reason: str, counts: dict) -> None:
	doc = frappe.get_doc("Tenure Review", name)
	doc.flags.from_flow = True
	doc.status = "Cancelled"
	doc.cancel_reason = reason
	doc.save(ignore_permissions=True)
	doc.add_comment("Comment", f"Review cancelled: {reason}.")
	counts["cancelled"] += 1


def _refresh_recommenders(doc, counts: dict) -> None:
	"""While nobody has recommended and HR has not decided, look the recommenders up again."""
	if doc.decision or doc.rm_recommendation in GIVEN or doc.hod_recommendation in GIVEN:
		return
	rm_user, hod_user, _reasons = resignation_policy.recommenders(doc.employee)
	before = (doc.rm_user, doc.hod_user, doc.rm_recommendation, doc.hod_recommendation, doc.status)
	was_hr = doc.status == "Pending HR Decision"
	doc.rm_user, doc.rm_recommendation = rm_user, "Pending" if rm_user else "Skipped"
	doc.hod_user, doc.hod_recommendation = hod_user, "Pending" if hod_user else "Skipped"
	if rm_user or hod_user:
		doc.status = "Open"
	else:
		doc.status = "Pending HR Decision"
	if before == (doc.rm_user, doc.hod_user, doc.rm_recommendation, doc.hod_recommendation, doc.status):
		return
	doc.flags.from_flow = True
	doc.save(ignore_permissions=True)
	if was_hr and doc.status == "Open":
		counts["reopened"] += 1
	if doc.status == "Pending HR Decision" and not was_hr:
		notify.hr_managers(doc, notify.no_manager_message(doc))
	# only the recommender whose turn it is, and only when they are new to this review
	turn = _pending_user(doc)
	if turn and doc.status == "Open" and turn not in (before[0], before[1]):
		notify.recommender(doc, turn, notify.due_message(doc))


def _pending_user(doc) -> str | None:
	"""The recommender whose turn it is: the reporting manager first, then the HOD."""
	if doc.rm_recommendation == "Pending" and doc.rm_user:
		return doc.rm_user
	if doc.rm_recommendation in ("Skipped", "Recommended", "Not Recommended") and (
		doc.hod_recommendation == "Pending" and doc.hod_user
	):
		return doc.hod_user
	return None


def _remind(doc, day, counts: dict) -> None:
	# a review opened today was just announced: its reminder is for a later day
	if (
		doc.status != "Open"
		or doc.reminded_on
		or getdate(doc.milestone_date) > day
		or getdate(doc.due_on) >= day
	):
		return
	user = _pending_user(doc)
	if not user:
		return
	doc.flags.from_flow = True
	doc.reminded_on = day
	doc.save(ignore_permissions=True)
	notify.recommender(doc, user, notify.reminder_message(doc))
	counts["reminded"] += 1


# digest


def _guarded_digest(day) -> None:
	frappe.db.savepoint(SAVEPOINT)
	try:
		rows = frappe.get_all(
			"Tenure Review",
			{"status": ("in", OPEN), "milestone_date": ("<", day)},
			["name", "employee_name", "review_type", "milestone_date", "status"],
			order_by="milestone_date, name",
		)
		overdue = {r.name for r in rows}
		opened = frappe.get_all(
			"Tenure Review",
			{"due_on": day, "status": ("!=", "Cancelled")},
			["name", "employee_name", "review_type", "milestone_date", "status"],
			order_by="milestone_date, name",
		)
		lines = [notify.digest_line(frappe._dict(r)) for r in rows]
		lines += [notify.new_line(frappe._dict(r)) for r in opened if r.name not in overdue]
		notify.hr_digest(lines, day)
		frappe.db.commit()
	except Exception:  # noqa: BLE001 - the reviews are already saved; the digest is retried tomorrow
		try:
			frappe.db.rollback(save_point=SAVEPOINT)
		except Exception:  # noqa: BLE001
			frappe.db.rollback()
		frappe.log_error(title="Tenure: HR digest failed")
