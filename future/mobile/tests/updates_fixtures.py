"""Real responses of the Connect "required updates" endpoints, as JSON fixtures for the Flutter app:

    bench --site futuretest.local execute future.mobile.tests.updates_fixtures.dump \\
        --kwargs "{'out_dir': '<dir>'}"

Writes home.staff / home.staff.flags_off / home.consultant (bootstrap), leave.types.staff /
leave.types.consultant (connect.leave.types, the endpoint the app calls),
calendar.month (with its legend), compoff.availed, team.summary.team / team.summary.consultants,
team.members.team / team.members.consultants, attendance.reasons, approvals.get.attendance.reason
(a regularisation with a reason and a missed punch), approvals.get.leave.mco (a Consultant Off
request) and leave.preview.mco.this_month / leave.preview.mco.next_month (MCO previews with the days
that fall in this month from today on, and the consultant's other open MCO days this month).

It makes its own throwaway users, employees, departments, allocations, punches, leave and requests
under a database savepoint, calls the real endpoints as them, and rolls everything back (settings
included), so the site is left as it was. None of the endpoints it calls commits. Test sites only."""

import os
from contextlib import ExitStack
from datetime import datetime, timedelta
from unittest import mock

import frappe
from frappe.utils import add_days, get_first_day, get_last_day, getdate, nowdate

from future.hr.consultant.policy import consultant_group, mco_leave_type
from future.mobile.api.v1 import approvals, attendance, leave
from future.mobile.connect import calendar, compoff, home, team
from future.mobile.connect import leave as connect_leave
from future.mobile.connect.context import clear_settings_cache
from future.mobile.tests import seed

CONNECT = "Future Connect Settings"
HR_SETTINGS = "Future HR Settings"
DOMAIN = "@updfixture.test"
SAVEPOINT = "updates_fixtures"
MISSED_PUNCH = "Missed Punch (IN / OUT)"
INTER_BRANCH = "Inter-Branch Visit"
BIOMETRIC = "Biometric Device Malfunction"


def dump(out_dir: str) -> list[str]:
	if not seed.seed_allowed():
		frappe.throw("The updates fixtures can only be made on a test site.", frappe.PermissionError)
	seed.run()
	frappe.db.commit()
	os.makedirs(out_dir, exist_ok=True)
	frappe.set_user("Administrator")
	frappe.db.savepoint(SAVEPOINT)
	written = {}
	try:
		with ExitStack() as stack:
			# no real push and no mail from a fixture user
			stack.enter_context(mock.patch("future.mobile.push.sender._enqueue"))
			stack.enter_context(mock.patch("frappe.sendmail"))
			written = _build()
	finally:
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point=SAVEPOINT)
		frappe.clear_document_cache(CONNECT, CONNECT)
		frappe.clear_document_cache(HR_SETTINGS, HR_SETTINGS)
		clear_settings_cache()
	paths = []
	for key, value in written.items():
		path = os.path.join(out_dir, f"{key}.json")
		with open(path, "w") as f:
			f.write(frappe.as_json(value, indent=2))
			f.write("\n")
		paths.append(path)
	return paths


# --- the world


def _user(first, last, roles=("Employee",)) -> str:
	email = f"{first.lower()}.{last.lower()}{DOMAIN}"
	frappe.get_doc(
		{
			"doctype": "User",
			"email": email,
			"first_name": first,
			"last_name": last,
			"enabled": 1,
			"send_welcome_email": 0,
			"roles": [{"role": r} for r in roles],
		}
	).insert(ignore_permissions=True)
	return email


def _employee(first, last, designation, department=None, group="Staff", **fields) -> tuple[str, str]:
	"""(employee, user) of a throwaway employee."""
	user = _user(first, last, fields.pop("roles", ("Employee",)))
	doc = frappe.get_doc(
		{
			"doctype": "Employee",
			"custom_payroll_group": group,
			"first_name": first,
			"last_name": last,
			"gender": fields.pop("gender", "Female"),
			"date_of_birth": "1992-03-14",
			"date_of_joining": "2024-01-01",
			"company": seed.COMPANY,
			"designation": designation,
			"department": department,
			"status": "Active",
			"user_id": user,
			"holiday_list": frappe.db.get_value("Company", seed.COMPANY, "default_holiday_list"),
			**fields,
		}
	)
	doc.insert(ignore_permissions=True)
	return doc.name, user


def _department(name) -> str:
	doc = frappe.get_doc(
		{
			"doctype": "Department",
			"department_name": name,
			"company": seed.COMPANY,
			"parent_department": "All Departments",
			"is_group": 0,
		}
	)
	doc.insert(ignore_permissions=True)
	return doc.name


def _designations(*names) -> None:
	for name in names:
		if not frappe.db.exists("Designation", name):
			frappe.get_doc({"doctype": "Designation", "designation_name": name}).insert(
				ignore_permissions=True
			)


def _allocate(employee, leave_type, days, first, last) -> None:
	doc = frappe.get_doc(
		{
			"doctype": "Leave Allocation",
			"employee": employee,
			"leave_type": leave_type,
			"from_date": first,
			"to_date": last,
			"new_leaves_allocated": days,
		}
	)
	doc.insert(ignore_permissions=True)
	doc.submit()


def _approved_leave(employee, leave_type, day, reason, half_day=0):
	doc = frappe.get_doc(
		{
			"doctype": "Leave Application",
			"employee": employee,
			"leave_type": leave_type,
			"from_date": day,
			"to_date": day,
			"half_day": half_day,
			"half_day_date": day if half_day else None,
			"status": "Approved",
			"description": reason,
		}
	)
	doc.insert(ignore_permissions=True)
	doc.submit()
	return doc.name


def _attendance(employee, day, status="Present") -> None:
	doc = frappe.get_doc(
		{
			"doctype": "Attendance",
			"employee": employee,
			"attendance_date": day,
			"status": status,
			"company": seed.COMPANY,
		}
	)
	doc.insert(ignore_permissions=True)
	doc.submit()


def _regularisation(employee, day, reason, missed_punch="") -> None:
	"""An approved request, marked submitted without validation: the calendar reads only its dates and
	reason, and a real submit would mark the day present."""
	doc = frappe.get_doc(
		{
			"doctype": "Attendance Request",
			"employee": employee,
			"company": seed.COMPANY,
			"from_date": day,
			"to_date": day,
			"reason": "On Duty",
			"custom_regularisation_reason": reason,
			"custom_missed_punch": missed_punch,
		}
	)
	doc.flags.ignore_validate = True
	doc.flags.ignore_mandatory = True
	doc.insert(ignore_permissions=True)
	frappe.db.set_value("Attendance Request", doc.name, "docstatus", 1)


def _punch(employee, time, log_type) -> None:
	doc = frappe.get_doc(
		{"doctype": "Employee Checkin", "employee": employee, "time": time, "log_type": log_type}
	)
	doc.flags.ignore_validate = True  # no geolocation on a fixture punch
	doc.insert(ignore_permissions=True)


def _working_days(employee, first, last) -> list:
	"""The days of [first, last] that are neither holiday nor week off for the employee."""
	from future.mobile.api.v1.attendance import _holidays

	off = _holidays(employee, first, last)
	days, day = [], first
	while day <= last:
		if day not in off:
			days.append(day)
		day = getdate(add_days(day, 1))
	return days


def _hide_test_leftovers() -> None:
	"""Leave types other test suites left on the site ("Test ...", "P3 ...") would appear in the legend and
	the type lists: for this dump they are out of the code table and no longer unpaid, undone by the
	rollback."""
	for pattern in ("Test %", "P3 %"):
		frappe.db.delete("Connect Leave Code", {"parent": CONNECT, "leave_type": ("like", pattern)})
		frappe.db.set_value("Leave Type", {"name": ("like", pattern)}, "is_lwp", 0)
	frappe.clear_document_cache(CONNECT, CONNECT)
	clear_settings_cache()


def _build() -> dict:
	today = getdate(nowdate())
	first = getdate(get_first_day(today))
	frappe.db.set_single_value(
		CONNECT,
		{
			"comp_off_leave_type": "Compensatory Off",
			"show_regularisation_balance": 1,
			"show_comp_off_on_dashboard": 1,
		},
	)
	frappe.db.set_single_value(HR_SETTINGS, "consultant_payroll_group", "Consultant")
	_hide_test_leftovers()
	frappe.clear_document_cache(CONNECT, CONNECT)
	clear_settings_cache()
	assert consultant_group() == "Consultant"
	assert frappe.db.exists("Leave Type", "Compensatory Off")
	mco = mco_leave_type()
	assert mco, "no MCO leave type is set"

	_designations(
		"Head of Academics", "Lecturer", "Academic Counsellor", "Admission Executive", "Visiting Faculty"
	)
	academics, admissions = _department("Academics"), _department("Admissions")
	manager, manager_user = _employee(
		"Rahul", "Menon", "Head of Academics", academics, gender="Male", roles=("Employee", "Leave Approver")
	)
	hr_user = _user("Sheela", "Varghese", ("Employee", "HR Manager"))

	def staff(first, last, designation, department, **fields):
		return _employee(first, last, designation, department, reports_to=manager, **fields)

	anjali, anjali_user = staff("Anjali", "Nair", "Lecturer", academics)
	deepak, _ = staff("Deepak", "Varma", "Academic Counsellor", admissions, gender="Male")
	meera, _ = staff("Meera", "Pillai", "Admission Executive", admissions)
	sanjay, _ = staff("Sanjay", "Kurup", "Lecturer", academics, gender="Male")
	vishnu, vishnu_user = staff(
		"Vishnu", "Das", "Visiting Faculty", academics, group="Consultant", gender="Male"
	)
	nimmi, _ = staff("Nimmi", "Joseph", "Visiting Faculty", academics, group="Consultant")
	staff("Joel", "Thomas", "Visiting Faculty", academics, group="Consultant", gender="Male")

	# Anjali: casual, privilege (EL) and sick leave, and one comp-off day granted for this period
	period_end = getdate(f"{today.year}-12-31")
	year_start = getdate(f"{today.year}-01-01")
	for leave_type, days in (("Casual Leave", 12), ("Privilege Leave", 18), ("Sick Leave", 10)):
		_allocate(anjali, leave_type, days, year_start, period_end)
	_allocate(anjali, "Compensatory Off", 2, first, period_end)
	_allocate(sanjay, "Privilege Leave", 18, year_start, period_end)

	days = _working_days(anjali, first, add_days(today, -1))
	assert len(days) >= 8, "too few working days this month to build a calendar"
	cl_day, coff_day, absent_day, od_day, rg_day, missed_day = (
		days[1],
		days[3],
		days[4],
		days[2],
		days[5],
		days[-1],
	)
	_approved_leave(anjali, "Casual Leave", cl_day, "Family function")
	_approved_leave(anjali, "Compensatory Off", coff_day, "Worked on the Onam holiday")
	_regularisation(anjali, od_day, INTER_BRANCH)
	_regularisation(anjali, rg_day, BIOMETRIC)
	for day in days:
		if day not in (cl_day, coff_day, od_day, rg_day, missed_day):
			_attendance(anjali, day, "Absent" if day == absent_day else "Present")

	# the consultants work most days: Vishnu is off three of the days so far
	worked = [getdate(add_days(first, i)) for i in range((today - first).days)]
	for day in worked[:-3]:
		_attendance(vishnu, day)

	# punches today: relative to now, so they are all in the past
	now = datetime.now().replace(microsecond=0)
	midnight = now.replace(hour=0, minute=1, second=0)

	def at(minutes_ago):
		return str(max(now - timedelta(minutes=minutes_ago), midnight))

	_punch(anjali, at(95), "IN")
	_punch(deepak, at(150), "IN")
	_punch(deepak, at(40), "OUT")
	_punch(sanjay, at(85), None)  # a biometric punch without a type: the first of the day is IN
	_punch(vishnu, at(160), "IN")
	_punch(vishnu, at(70), "OUT")
	_punch(vishnu, at(25), "IN")  # back from a break
	_punch(nimmi, at(130), "IN")
	_punch(nimmi, at(55), "OUT")

	written = {}
	frappe.set_user(anjali_user)
	written["home.staff"] = home.bootstrap()
	# the same staff member with both dashboard flags off (comp-off leaves the balances too)
	frappe.db.set_single_value(CONNECT, {"show_regularisation_balance": 0, "show_comp_off_on_dashboard": 0})
	clear_settings_cache()
	written["home.staff.flags_off"] = home.bootstrap()
	frappe.db.set_single_value(CONNECT, {"show_regularisation_balance": 1, "show_comp_off_on_dashboard": 1})
	clear_settings_cache()
	# the endpoint the app calls (connect.leave.types), not api.v1's
	written["leave.types.staff"] = connect_leave.types()
	written["compoff.availed"] = compoff.availed()
	written["attendance.reasons"] = attendance.reasons()
	# a missed-punch request of Anjali's own, for the approver's detail below
	request = attendance.request_create(
		str(missed_day), str(missed_day), MISSED_PUNCH, "IN", "Forgot to punch in at the gate"
	)["name"]
	written["calendar.month"] = calendar.month(first.strftime("%Y-%m"))

	frappe.set_user(vishnu_user)
	written["home.consultant"] = home.bootstrap()
	written["leave.types.consultant"] = connect_leave.types()
	# MCO previews: two working days later this month (more than the 1 available), and next month
	later = _working_days(vishnu, add_days(today, 1), getdate(get_last_day(today)))
	assert len(later) >= 2, "too few working days left this month for the MCO preview"
	written["leave.preview.mco.this_month"] = leave.preview(mco, str(later[0]), str(later[1]))
	next_first = getdate(add_days(get_last_day(today), 1))
	off_day = next(
		d for d in _working_days(vishnu, add_days(today, 2), add_days(today, 20)) if d.weekday() not in (4, 5)
	)
	mco_request = leave.apply(mco, str(off_day), str(off_day), reason="Family function")["name"]
	written["leave.preview.mco.next_month"] = leave.preview(
		mco, str(next_first), str(add_days(next_first, 2))
	)

	frappe.set_user(manager_user)
	written["team.summary.team"] = team.summary("team")
	written["team.summary.consultants"] = team.summary("consultants")
	written["team.members.team"] = team.members(group="team")
	written["team.members.consultants"] = team.members(group="consultants")

	frappe.set_user(hr_user)
	written["approvals.get.attendance.reason"] = approvals.get("attendance", request)
	written["approvals.get.leave.mco"] = approvals.get("leave", mco_request)
	_check(written)
	return written


def _check(written: dict) -> None:
	"""The shapes the app's tests rely on: stop rather than write a fixture that does not show them."""
	staff, consultant = written["home.staff"], written["home.consultant"]
	assert "EL" in staff["balances"] and "COFF" in staff["balances"] and not staff["is_consultant"], staff
	assert consultant["is_consultant"] and consultant["balances"] == {} and consultant["mco"], consultant
	assert consultant["today_punch"]["status"] == "In" and staff["today_punch"]["status"] == "In"
	assert written["compoff.availed"]["rows"], "no approved comp-off"
	states = [m["punch"]["state"] for m in written["team.members.team"] + written["team.members.consultants"]]
	assert "in" in states and "out" in states, states
	assert written["team.members.consultants"] and written["team.summary.team"]["has_consultants"]
	assert written["team.summary.consultants"]["in_now"] >= 1 and written["team.summary.team"]["out_now"] >= 1
	detail = written["approvals.get.attendance.reason"]
	assert (detail["regularisation_reason"], detail["missed_punch"]) == (MISSED_PUNCH, "IN"), detail
	assert written["approvals.get.leave.mco"]["title"] == "Consultant Off", written["approvals.get.leave.mco"]
	assert {t["leave_type"] for t in written["leave.types.consultant"]} >= {mco_leave_type()}
	for t in written["leave.types.staff"] + written["leave.types.consultant"]:
		assert {"code", "label", "is_lwp"} <= set(t) and t["code"] and t["label"], t
	mco_row = next(t for t in written["leave.types.consultant"] if t["leave_type"] == mco_leave_type())
	assert (mco_row["code"], mco_row["label"], mco_row["is_lwp"]) == ("MCO", "Consultant Off", False), mco_row
	assert all(t["is_lwp"] for t in written["leave.types.consultant"] if t is not mco_row)
	flags_off = written["home.staff.flags_off"]
	assert "COFF" not in flags_off["balances"] and not flags_off["show_comp_off_on_dashboard"], flags_off
	this_month, next_month = written["leave.preview.mco.this_month"], written["leave.preview.mco.next_month"]
	assert this_month["balance"] == consultant["mco"]["available"], this_month
	assert this_month["mco_days"] == 2 and this_month["mco_pending"] == 0, this_month
	assert next_month["mco_days"] == 0, next_month
	mco_detail = written["approvals.get.leave.mco"]
	assert mco_detail["employee_balance"] == consultant["mco"]["available"], mco_detail
	assert [r["reason"] for r in written["attendance.reasons"]][0] == MISSED_PUNCH
	assert '"LV"' not in frappe.as_json(written)
