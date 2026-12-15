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
from future.mobile.tests.seed import run

PAGE = 30


def dump(out_dir: str) -> list[str]:
	seed = run()
	os.makedirs(out_dir, exist_ok=True)
	manager, employee = seed["manager_user"], seed["employee_user"]
	today = getdate(nowdate())
	month = get_first_day(today).strftime("%Y-%m")
	created = None
	written = {}
	try:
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
	finally:
		frappe.set_user("Administrator")
		if created:
			_remove_leave(created)
		frappe.db.commit()
	paths = []
	for key, value in written.items():
		path = os.path.join(out_dir, f"{key}.json")
		with open(path, "w") as f:
			f.write(frappe.as_json(value, indent=2))
			f.write("\n")
		paths.append(path)
	return paths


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
