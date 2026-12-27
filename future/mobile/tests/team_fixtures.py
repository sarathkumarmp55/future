"""Real responses of the My Team / Approvals endpoints, as JSON fixtures for the Flutter app:

    bench --site futuretest.local execute future.mobile.tests.team_fixtures.dump \\
        --kwargs "{'out_dir': '<dir>'}"

The team and approvals endpoints and home.bootstrap are called as the seed manager; requests.mine
and requests.get as the seed employee (the applicant), who gets one open Leave Application when she
has none (removed again afterwards, so the site is left as it was)."""

import os

import frappe
from frappe.utils import add_days, get_first_day, getdate, nowdate

from future.mobile.api.v1 import approvals, leave, requests
from future.mobile.connect import home, team
from future.mobile.tests.seed import drop_level_employees, level_employee, run

PAGE = 30


def dump(out_dir: str) -> list[str]:
	seed = run()
	os.makedirs(out_dir, exist_ok=True)
	manager, employee = seed["manager_user"], seed["employee_user"]
	today = getdate(nowdate())
	month = get_first_day(today).strftime("%Y-%m")
	created = None
	written = {}
	punches: list[str] = []
	team_leave = None
	try:
		frappe.set_user("Administrator")
		punches = _temp_punches(seed["employee"], today)
		team_leave = _temp_team_leave(seed["employee"], today)
		frappe.set_user(manager)
		written["team.summary"] = team.summary()
		written["team.members"] = team.members()
		written["team.member"] = team.member(seed["employee"], month)
		written["team.attendance"] = team.attendance(str(today))
		written["team.attendance_month"] = team.attendance_month(month)
		written["team.leave"] = team.leave()
		written["approvals.dashboard"] = approvals.dashboard()
		written["home.bootstrap"] = home.bootstrap()

		frappe.set_user(employee)
		if not frappe.db.exists(
			"Leave Application", {"employee": seed["employee"], "status": "Open", "docstatus": 0}
		):
			from future.mobile.tests.test_leave import _free_week

			day = str(add_days(_free_week(seed), 0))
			created = leave.apply("Annual Leave", day, day, reason="Fixture request")["name"]
		written["requests.mine"] = requests.mine("leave", status="Open")
		name = next(r["name"] for r in written["requests.mine"])
		written["requests.get"] = requests.get("leave", name)
		written["requests.get.chain"] = _chained_rejection(seed)
	finally:
		frappe.set_user("Administrator")
		if created:
			_remove_leave(created)
		if team_leave:
			_remove_leave(team_leave)
		for name in punches:
			frappe.db.delete("Employee Checkin", name)
		frappe.db.commit()
	paths = []
	for key, value in written.items():
		path = os.path.join(out_dir, f"{key}.json")
		with open(path, "w") as f:
			f.write(frappe.as_json(value, indent=2))
			f.write("\n")
		paths.append(path)
	return paths


def _temp_punches(employee: str, today) -> list[str]:
	"""Today's IN and OUT punches for the team member, 09:10 and 17:30: the seed shift is 08:00-17:00,
	so the day is late. Returns the check-in names, deleted by the caller."""
	names = []
	for time, log_type in (("09:10:00", "IN"), ("17:30:00", "OUT")):
		doc = frappe.get_doc(
			{
				"doctype": "Employee Checkin",
				"employee": employee,
				"time": f"{today} {time}",
				"log_type": log_type,
			}
		)
		doc.flags.ignore_validate = True  # no geolocation on a fixture punch
		doc.insert(ignore_permissions=True)
		names.append(doc.name)
	return names


def _temp_team_leave(employee: str, today) -> str | None:
	"""A submitted, approved one-day Casual Leave inside the look-ahead window, so team.leave has an
	on_leave row. Tries each day of the window until one is accepted; None if none is. Removed by the
	caller with _remove_leave."""
	leave_type = frappe.db.get_single_value("Future Connect Settings", "cl_leave_type")
	if not leave_type:
		return None
	for offset in range(1, 8):
		day = str(add_days(today, offset))
		doc = frappe.get_doc(
			{
				"doctype": "Leave Application",
				"employee": employee,
				"leave_type": leave_type,
				"from_date": day,
				"to_date": day,
				"status": "Approved",
				"description": "Fixture team leave",
			}
		)
		try:
			doc.insert(ignore_permissions=True)
			doc.submit()
		except frappe.ValidationError:
			frappe.db.rollback()
			continue
		return doc.name
	return None


def _remove_leave(name: str) -> None:
	frappe.db.delete("Attendance", {"leave_application": name})
	for doctype, field in (
		("Comment", "reference_name"),
		("Version", "docname"),
		("Leave Ledger Entry", "transaction_name"),
		("PWA Notification", "reference_document_name"),
		("DocShare", "share_name"),
	):
		frappe.db.delete(doctype, {field: name})
	frappe.db.delete("Leave Application", name)


CHAIN_FIELDS = ("custom_approval_level_1", "custom_approval_level_2", "reports_to")
FIXTURE_USERS = ("fixture.admin@alnoor.test", "fixture.lead@alnoor.test")


def _chained_rejection(seed: dict) -> dict:
	"""requests.get of a 3-level chained leave: level 1 approved, level 2 rejected with a reason.
	Temporary users, chain fields and request; all removed / restored afterwards."""
	from future.mobile.tests.test_approvals import _ensure_user
	from future.mobile.tests.test_leave import _free_week

	admin, lead = FIXTURE_USERS
	employee = seed["employee"]
	original = frappe.db.get_value("Employee", employee, CHAIN_FIELDS, as_dict=True)
	name = None
	frappe.set_user("Administrator")
	try:
		_ensure_user(admin, "Aisha", ["Employee"])
		_ensure_user(lead, "Lateef", ["Employee"])
		frappe.db.set_value(
			"Employee",
			employee,
			{
				"custom_approval_level_1": level_employee(admin),
				"custom_approval_level_2": level_employee(lead),
				"reports_to": seed["manager"],
			},
		)
		frappe.set_user(seed["employee_user"])
		day = str(add_days(_free_week(seed), 2))
		name = leave.apply("Annual Leave", day, day, reason="Family visit")["name"]
		for user, decision, reason in ((admin, "approve", ""), (lead, "reject", "Peak season")):
			frappe.set_user(user)
			approvals.act("leave", name, decision, reason=reason)
		frappe.set_user(seed["employee_user"])
		return requests.get("leave", name)
	finally:
		frappe.set_user("Administrator")
		if name:
			_remove_leave(name)
		frappe.db.set_value("Employee", employee, dict(original))
		drop_level_employees(FIXTURE_USERS)
		for user in FIXTURE_USERS:
			frappe.delete_doc("User", user, force=1, ignore_permissions=True)
