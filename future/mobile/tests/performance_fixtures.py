"""Real responses of the Performance, Goals and MRF endpoints and of Future ESS's own endpoints, as JSON
fixtures for the Future ESS app:

    bench --site futuretest.local execute future.mobile.tests.performance_fixtures.dump \\
        --kwargs "{'out_dir': '<repo>/ESSP_App/test/fixtures/performance', \\
                   'ess_dir': '<repo>/ESSP_App/test/fixtures/ess'}"

It makes its own throwaway users, employees, department, designations, scorecard template, appraisal
cycle, goals and requisitions, switches the three features on, calls the real endpoints as the staff
member, the HOD (who is also their reporting manager and the appraiser) and an HR Manager, then rolls the
whole transaction back (nothing in these flows commits) and checks that nothing it made is left and that
Future HR Settings (its stored values and MRF TAT Rule rows) is exactly as before. Test sites only.
Calls are made as Future ESS (header `X-Future-App: ess`), except approvals.tabs.connect.

Files: bootstrap.services, performance.mine.open, performance.mine.completed, performance.history,
performance.evaluations, performance.get.evaluate, goals.mine, goals.get.manual, goals.get.admissions,
goals.team, goals.dashboard, goals.scopes, mrf.options, mrf.jd, mrf.mine, mrf.get.clarification,
approvals.list.mrf, approvals.get.mrf.
ESS files (ess_dir): ess.home, salary.structure, salary.structure.hidden (the 403 body a refused
structure gets, frappe's v1 error shape for a non-system user: exc_type and _server_messages),
approvals.tabs.ess, approvals.tabs.connect (no mrf)."""

import json
import os
import random
from contextlib import ExitStack, contextmanager
from unittest import mock

import frappe
from frappe.utils import add_days, get_first_day, getdate, today
from werkzeug.datastructures import Headers

from future.hr.goals import sources
from future.hr.mrf import flow as mrf_flow
from future.hr.performance import flow as appraisal_flow
from future.hr.performance.tests.utils import (
	DEMO_QUALITATIVE,
	DEMO_QUANTITATIVE,
	TAT_COLUMNS,
	demo_rows,
	private_file,
)
from future.mobile.api.v1 import approvals
from future.mobile.connect import ess, goals, home, mrf, performance, salary
from future.mobile.connect.compoff import _leave_period
from future.mobile.tests import seed

SETTINGS = "Future HR Settings"
DOMAIN = "@perffixture.test"
LAST_NAME = "Perffixture"
COUNSELLOR = "Perffixture Academic Counsellor"
MANAGER = "Perffixture Admissions Manager"
JD = "<p>Leads the admissions team of the campus: targets, counsellor coaching and reporting.</p>"
DEPARTMENT = "Perffixture Admissions"
TEMPLATE = "Perffixture Counsellor Scorecard"
CYCLE = "Perffixture 2026 H2"
LOCATION = "Perffixture Kochi Campus"
REPORT = "/private/files/self-appraisal-report.pdf"
STRUCTURE = "Perffixture Monthly"
# the ESS design board's Salary Structure: (component, abbr, Earning/Deduction, amount). Special Allowance
# is the base less the other earnings (a formula on `base` only: a formula on a payment-days component
# is refused by HRMS when the row also depends on payment days).
SALARY_ROWS = (
	("Basic", "B", "Earning", 25000),
	("House Rent Allowance", "HRA", "Earning", 7500),
	("Conveyance Allowance", "PFXCA", "Earning", 1600),
	("Medical Allowance", "PFXMA", "Earning", 1000),
	("Special Allowance", "PFXSA", "Earning", None),
	("Provident Fund", "PF", "Deduction", 3000),
	("Professional Tax", "PT", "Deduction", 200),
)
SALARY_BASE = 39000
ANNOUNCEMENTS = (
	(
		"Annual Performance Review 2026 - Guidelines Released",
		"<p>Dear Team, please find the detailed guidelines for the Annual Performance Review.</p>",
	),
	("Self appraisal window opens", "<p>Submit your self appraisal in Future ESS before the 31st.</p>"),
	("Year-end holiday list", "<p>The holiday list for next year is now in the app.</p>"),
)
DEMO = {i: (s, a) for i, _w, s, a in (*DEMO_QUANTITATIVE, *DEMO_QUALITATIVE)}
SELF_COMMENTS = {
	"key_achievements": "Closed 40 admissions in the cycle; best conversion in the team.",
	"areas_for_improvement": "CRM updates on the same day.",
	"training_required": "Objection handling.",
}
APPRAISER_COMMENTS = {
	"key_achievements": "Strong conversions and student follow-up.",
	"areas_for_improvement": "Reporting discipline.",
	"training_required": "CRM refresher.",
}


def dump(out_dir: str, ess_dir: str | None = None) -> list[str]:
	if not seed.seed_allowed():
		frappe.throw("The performance fixtures can only be made on a test site.", frappe.PermissionError)
	seed.run()
	frappe.db.commit()  # the seed is the site's own test data; everything after is rolled back
	before = _settings_snapshot()
	written, ess_written = {}, {}
	with ExitStack() as stack:
		stack.enter_context(mock.patch("future.mobile.push.sender._enqueue"))
		# the report paths are not real files: no File record (its error log would commit on its own)
		stack.enter_context(mock.patch("frappe.core.doctype.file.utils.attach_files_to_document"))
		try:
			frappe.set_user("Administrator")
			written, ess_written = _build()
		finally:
			frappe.set_user("Administrator")
			frappe.db.rollback()
			frappe.clear_document_cache(SETTINGS, SETTINGS)
			_check_nothing_left()
			if _settings_snapshot() != before:
				frappe.throw("The performance fixtures changed Future HR Settings or its MRF TAT rules.")
	paths = _write(out_dir, written)
	if ess_dir:
		paths += _write(ess_dir, ess_written)
	return paths


def _write(out_dir: str, written: dict) -> list[str]:
	os.makedirs(out_dir, exist_ok=True)
	paths = []
	for key, value in written.items():
		path = os.path.join(out_dir, f"{key}.json")
		with open(path, "w") as f:
			f.write(frappe.as_json(value, indent=2))
			f.write("\n")
		paths.append(path)
	return paths


def _settings_snapshot() -> tuple:
	"""Future HR Settings' stored values and its MRF TAT Rule rows, as the database has them."""
	singles = frappe.db.sql(
		"select field, value from tabSingles where doctype=%s order by field", SETTINGS, as_list=True
	)
	tat = frappe.db.sql(
		f"select {', '.join(TAT_COLUMNS)} from `tabMRF TAT Rule` where parent=%s and parenttype=%s "
		"order by idx, name",
		(SETTINGS, SETTINGS),
		as_list=True,
	)
	return [tuple(r) for r in singles], [tuple(r) for r in tat]


@contextmanager
def _app(name: str):
	"""A request carrying `X-Future-App: name`, as the app sends it."""
	request = frappe._dict(path="/api/method/x", headers=Headers({"X-Future-App": name}), method="GET")
	with mock.patch.object(frappe.local, "request", request, create=True):
		yield


def _as(user, fn, *args, **kwargs):
	frappe.set_user(user)
	try:
		with _app("ess"):
			return fn(*args, **kwargs)
	finally:
		frappe.set_user("Administrator")


def _build() -> dict:
	w = _World()
	written = {}

	# the org: the HOD heads the department and is the staff's reporting manager (so the appraiser)
	hr = w.user("Hrmanager", ("Employee", "HR Manager"))
	hr_emp = w.employee("Hrmanager", hr)
	hod_user = w.user("Anita", ("Employee",))
	hod = w.employee("Anita", hod_user, designation=MANAGER)
	dept = w.department(hod)
	frappe.db.set_value("Employee", hod, "department", dept)
	staff_user, second_user, third_user = w.user("Rahul"), w.user("Meera"), w.user("Arjun")
	staff = w.employee("Rahul", staff_user, reports_to=hod, department=dept)
	second = w.employee("Meera", second_user, reports_to=hod, department=dept)
	third = w.employee("Arjun", third_user, reports_to=hod, department=dept)

	for key, value in {
		"performance_enabled": 1,
		"goals_enabled": 1,
		"mrf_enabled": 1,
		"mrf_director_approval": 0,  # the HR Manager's approve gives an approved MRF, as before
		"appraisal_show_appraiser_before_completed": 0,
		"appraisal_quantitative_weight": 50,
	}.items():
		frappe.db.set_single_value(SETTINGS, key, value)
	frappe.db.delete("MRF TAT Rule", {"parent": SETTINGS, "parenttype": SETTINGS})
	for idx, (designation, category, days) in enumerate(
		((MANAGER, "Managerial", 90), (None, "Executive", 30), (None, "Associate Manager", 30)), 1
	):
		frappe.get_doc(
			{
				"doctype": "MRF TAT Rule",
				"parent": SETTINGS,
				"parenttype": SETTINGS,
				"parentfield": "mrf_tat_rules",
				"designation": designation,
				"category": category,
				"days": days,
				"idx": idx,
			}
		).db_insert()
	frappe.clear_document_cache(SETTINGS, SETTINGS)

	written["bootstrap.services"] = _as(hod_user, home.bootstrap)["services"]

	# performance: a cycle open around today with the client's counsellor scorecard
	frappe.get_doc(
		{
			"doctype": "Appraisal Scorecard Template",
			"template_name": TEMPLATE,
			"enabled": 1,
			"designations": [{"designation": COUNSELLOR}],
			"rows": demo_rows(rated=False),
		}
	).insert(ignore_permissions=True)
	cycle = frappe.get_doc(
		{
			"doctype": "Appraisal Cycle",
			"cycle_name": CYCLE,
			"company": seed.COMPANY,
			"start_date": add_days(today(), -20),
			"end_date": add_days(today(), 10),
			"kra_evaluation_method": "Manual Rating",
			"appraisees": [{"employee": e} for e in (staff, second, third)],
		}
	).insert(ignore_permissions=True)
	frappe.db.set_value("Appraisal Cycle", cycle.name, "status", "In Progress")
	appraisal_flow.create_scorecards(cycle.name)
	card = {
		e: frappe.db.get_value("Performance Appraisal", {"employee": e, "appraisal_cycle": cycle.name})
		for e in (staff, second, third)
	}

	def ratings(name, which, count=None):
		col = 0 if which == "self" else 1
		rows = frappe.get_doc("Performance Appraisal", name).rows[:count]
		return {row.name: DEMO[row.indicator][col] for row in rows}

	# Rahul: half way through his self-rating
	_as(
		staff_user,
		performance.save,
		card[staff],
		ratings(card[staff], "self", 6),
		{"key_achievements": SELF_COMMENTS["key_achievements"]},
		None,
	)
	written["performance.mine.open"] = _as(staff_user, performance.mine)
	# the self-appraisal report each uploads (the flow takes only the caller's own private file)
	for user in (third_user, second_user):
		private_file(user, REPORT)
	# Arjun: self-submitted, waiting for the HOD
	_as(third_user, performance.save, card[third], ratings(card[third], "self"), SELF_COMMENTS, REPORT)
	_as(third_user, performance.submit, card[third])
	written["performance.evaluations"] = _as(hod_user, performance.evaluations)
	written["performance.get.evaluate"] = _as(hod_user, performance.get, card[third])
	# Meera: completed by HR
	_as(second_user, performance.save, card[second], ratings(card[second], "self"), SELF_COMMENTS, REPORT)
	_as(second_user, performance.submit, card[second])
	_as(
		hod_user,
		performance.evaluate,
		card[second],
		ratings(card[second], "appraiser"),
		APPRAISER_COMMENTS,
		None,
	)
	_as(hod_user, performance.submit_evaluation, card[second])
	_as(hr, appraisal_flow.complete, card[second], "Consistent performer; recommended for the lead role.")
	written["performance.mine.completed"] = _as(second_user, performance.mine)
	written["performance.history"] = _as(second_user, performance.history)

	# goals: a department goal for everyone, an admissions goal for Rahul, a fee revenue goal for Meera,
	# an overdue one for Arjun; Rahul updates, the HOD closes Meera's
	def assign(**values):
		base = {
			"goal_name": "Confirmed admissions Q4",
			"scope": "Department",
			"department": dept,
			"target_value": 10,
			"unit": "Number",
			"measurement": "Admissions confirmed with the first fee paid",
			"source": "Manual",
			"start_date": add_days(today(), -30),
			"end_date": add_days(today(), 60),
		}
		return _as(hod_user, goals.assign, {**base, **values})

	department_goals = assign()["assignment"]
	goal_of = {
		e: frappe.db.get_value("Goal", {"custom_assignment": department_goals, "employee": e})
		for e in (staff, second, third)
	}
	_as(staff_user, goals.update, goal_of[staff], 3, "Three confirmed in week one.")
	_as(staff_user, goals.update, goal_of[staff], 4, "One more after the open day.")
	_as(hod_user, goals.close, goal_of[second], "Target met before the deadline.", 11)
	admissions = assign(
		goal_name="New admissions (CRM)",
		scope="Individual",
		employee=staff,
		department=None,
		target_value=5,
		source=sources.ADMISSIONS,
		measurement="Approved new admissions credited to me",
	)["goals"][0]
	_credit_admissions(staff_user, 2)
	sources.update_goal(frappe.get_doc("Goal", admissions))
	assign(
		goal_name="Fee revenue Q4",
		scope="Individual",
		employee=second,
		department=None,
		target_value=300000,
		unit="Amount (₹)",
		source=sources.FEE_REVENUE,
		measurement="Fee invoiced on my admissions, net of returns",
	)
	overdue = assign(
		goal_name="Follow up last season's enquiries",
		scope="Individual",
		employee=third,
		department=None,
		target_value=50,
		start_date=add_days(today(), -60),
		end_date=add_days(today(), -2),
	)["goals"][0]
	_as(third_user, goals.update, overdue, 20, "Twenty called back.")
	written["goals.mine"] = _as(staff_user, goals.mine)
	written["goals.get.manual"] = _as(staff_user, goals.get, goal_of[staff])
	written["goals.get.admissions"] = _as(staff_user, goals.get, admissions)
	written["goals.team"] = _as(hod_user, goals.team)
	written["goals.dashboard"] = _as(hod_user, goals.dashboard)
	written["goals.scopes"] = _as(hod_user, goals.scopes)

	# MRF: the HOD raises two; HR approves one and asks about the other, which the HOD answers
	if not frappe.db.exists("Work Location", LOCATION):
		frappe.get_doc({"doctype": "Work Location", "location": LOCATION, "enabled": 1}).insert(
			ignore_permissions=True
		)
	written["mrf.options"] = _as(hod_user, mrf.options)
	written["mrf.jd"] = _as(hod_user, mrf.jd, MANAGER)
	values = {
		"department": dept,
		"designation": COUNSELLOR,
		"custom_work_location": LOCATION,
		"custom_mrf_type": "New Position",
		"no_of_positions": 2,
		"reason_for_requesting": "Admissions season: the enquiry volume doubled.",
		"custom_expected_joining": add_days(today(), 45),
		"custom_remarks": "Malayalam and English speakers preferred.",
	}
	approved = _as(
		hod_user,
		mrf.create,
		{
			**values,
			"designation": MANAGER,
			"custom_mrf_type": "Replacement",
			"custom_replacement_for": third,
			"no_of_positions": 1,
		},
	)["name"]
	asked = _as(hod_user, mrf.create, values)["name"]
	_as(hr, mrf_flow.approve, approved)
	_as(hr, mrf_flow.ask_clarification, asked, "Can one of the two be an internal transfer?")
	written["mrf.mine"] = _as(hod_user, mrf.mine)
	written["mrf.get.clarification"] = _as(hod_user, mrf.get, asked)
	_as(hod_user, mrf.answer, asked, "No: both campuses need a new counsellor each.")
	written["approvals.list.mrf"] = _as(hr, approvals.list, "mrf")
	written["approvals.get.mrf"] = _as(hr, approvals.get, "mrf", asked)

	# Future ESS: the HR Manager's home, salary structure and Approvals tabs (asked is Pending again)
	ess_written = {}
	_salary(hr_emp)
	_home_records(hr_emp)
	ess_written["ess.home"] = _as(hr, ess.home)
	ess_written["salary.structure"] = _as(hr, salary.structure)
	ess_written["salary.structure.hidden"] = _refused(hr, salary.structure)
	ess_written["approvals.tabs.ess"] = _as(hr, approvals.counts)
	frappe.set_user(hr)
	try:
		with _app("connect"):
			ess_written["approvals.tabs.connect"] = approvals.counts()
	finally:
		frappe.set_user("Administrator")
	if "mrf" not in ess_written["approvals.tabs.ess"] or "mrf" in ess_written["approvals.tabs.connect"]:
		frappe.throw("The MRF tab must be in ESS's Approvals tabs only.")
	return written, ess_written


def _refused(user, fn) -> dict:
	"""The JSON body frappe answers (v1, 403) when `fn` refuses `user` the salary (salary privacy's
	read check made to say no)."""
	frappe.local.message_log = []
	try:
		with mock.patch("future.mobile.connect.salary._readable", return_value=False):
			_as(user, fn)
	except frappe.PermissionError as e:
		return {
			"exc_type": type(e).__name__,
			"_server_messages": json.dumps(
				[json.dumps(m, separators=(",", ":")) for m in frappe.local.message_log],
				separators=(",", ":"),
			),
		}
	finally:
		frappe.local.message_log = []
	frappe.throw("The refused salary structure was not refused.")


def _salary(employee: str) -> None:
	"""The board's Salary Structure as a submitted structure, assigned to `employee` from this month."""
	for component, abbr, kind, _value in SALARY_ROWS:
		if not frappe.db.exists("Salary Component", component):
			frappe.get_doc(
				{
					"doctype": "Salary Component",
					"salary_component": component,
					"salary_component_abbr": abbr,
					"type": kind,
				}
			).insert(ignore_permissions=True)
	company_currency = frappe.db.get_value("Company", seed.COMPANY, "default_currency")
	doc = frappe.get_doc(
		{
			"doctype": "Salary Structure",
			"__newname": STRUCTURE,
			"company": seed.COMPANY,
			"currency": company_currency,
			"payroll_frequency": "Monthly",
			"is_active": "Yes",
		}
	)
	fixed = sum(v for _c, _a, kind, v in SALARY_ROWS if kind == "Earning" and v is not None)
	for component, _abbr, kind, value in SALARY_ROWS:
		row = (
			{"amount_based_on_formula": 1, "formula": f"base - {fixed}"}
			if value is None
			else {"amount": value}
		)
		doc.append("earnings" if kind == "Earning" else "deductions", {"salary_component": component, **row})
	doc.insert(ignore_permissions=True)
	doc.submit()
	ssa = frappe.get_doc(
		{
			"doctype": "Salary Structure Assignment",
			"employee": employee,
			"salary_structure": STRUCTURE,
			"company": seed.COMPANY,
			"currency": company_currency,
			"from_date": get_first_day(today()),
			"base": SALARY_BASE,
		}
	)
	ssa.insert(ignore_permissions=True)
	ssa.submit()


def _home_records(employee: str) -> None:
	"""This month's attendance (working days before today: Present, one Half Day, two Work From Home),
	an 18-day Annual Leave allocation for the leave year, one approved 2-day leave and the board's
	announcements."""
	start, end = _leave_period(seed.COMPANY)
	allocation = frappe.get_doc(
		{
			"doctype": "Leave Allocation",
			"employee": employee,
			"leave_type": "Annual Leave",
			"from_date": start,
			"to_date": end,
			"new_leaves_allocated": 18,
		}
	)
	allocation.insert(ignore_permissions=True)
	allocation.submit()
	first, now = getdate(get_first_day(today())), getdate(today())
	days = [getdate(add_days(first, i)) for i in range((now - first).days)]
	working = [d for d in days if d.weekday() not in (4, 5)]  # the seed company's week off: Fri, Sat
	leave_days, worked = working[:2], working[2:]
	if len(leave_days) == 2:
		leave = frappe.get_doc(
			{
				"doctype": "Leave Application",
				"employee": employee,
				"leave_type": "Annual Leave",
				"from_date": leave_days[0],
				"to_date": leave_days[1],
				"status": "Approved",
				"company": seed.COMPANY,
			}
		)
		leave.insert(ignore_permissions=True)
		leave.submit()
	statuses = {0: "Half Day", 1: "Work From Home", 2: "Work From Home"}
	for i, day in enumerate(worked):
		frappe.get_doc(
			{
				"doctype": "Attendance",
				"employee": employee,
				"attendance_date": day,
				"status": statuses.get(i, "Present"),
				"docstatus": 1,
				"company": seed.COMPANY,
			}
		).db_insert()
	for i, (title, body) in enumerate(ANNOUNCEMENTS):
		frappe.get_doc(
			{
				"doctype": "Institution Update",
				"title": title,
				"update_type": "Announcement",
				"body": body,
				"published": 1,
				"published_on": add_days(today(), -i),
			}
		).insert(ignore_permissions=True)


def _credit_admissions(user: str, count: int) -> None:
	"""`count` approved new-admission Payment Approval Logs on leads owned by the user."""
	for i in range(count):
		lead = frappe.get_doc(
			{
				"doctype": "Lead",
				"first_name": f"{LAST_NAME} Student {i + 1}",
				"mobile_no": "9" + str(random.randint(10**8, 10**9 - 1)),
				"lead_owner": user,
			}
		).insert(ignore_permissions=True)
		log = frappe.get_doc(
			{
				"doctype": "Payment Approval Log",
				"lead_reference": lead.name,
				"payment_status": "Approved",
				"date": today(),
				"student_name": f"{LAST_NAME} Student {i + 1}",
			}
		)
		log.insert(ignore_permissions=True)
		log.submit()


class _World:
	"""Makers for the dump's own records (all rolled back)."""

	def user(self, first, roles=("Employee",)):
		email = f"{first.lower()}{DOMAIN}"
		frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": first,
				"last_name": LAST_NAME,
				"enabled": 1,
				"send_welcome_email": 0,
				"roles": [{"role": r} for r in roles],
			}
		).insert(ignore_permissions=True)
		return email

	def employee(self, first, user=None, **fields):
		for name, description in ((COUNSELLOR, None), (MANAGER, JD)):
			if not frappe.db.exists("Designation", name):
				frappe.get_doc(
					{"doctype": "Designation", "designation_name": name, "description": description}
				).insert(ignore_permissions=True)
		doc = frappe.get_doc(
			{
				"doctype": "Employee",
				"custom_payroll_group": "Staff",
				"first_name": first,
				"last_name": LAST_NAME,
				"gender": "Female",
				"date_of_birth": "1990-01-01",
				"date_of_joining": "2022-06-01",
				"company": seed.COMPANY,
				"designation": COUNSELLOR,
				"status": "Active",
				"user_id": user,
				**fields,
			}
		)
		doc.insert(ignore_permissions=True)
		return doc.name

	def department(self, hod):
		return (
			frappe.get_doc(
				{
					"doctype": "Department",
					"department_name": DEPARTMENT,
					"company": seed.COMPANY,
					"parent_department": "All Departments",
					"custom_hod": hod,
					"is_group": 1,
				}
			)
			.insert(ignore_permissions=True)
			.name
		)


def _check_nothing_left() -> None:
	"""The rollback took everything: fail loudly otherwise."""
	left = {
		"User": frappe.db.count("User", {"name": ("like", f"%{DOMAIN}")}),
		"Employee": frappe.db.count("Employee", {"last_name": LAST_NAME}),
		"Designation": frappe.db.count("Designation", {"name": ("in", (COUNSELLOR, MANAGER))}),
		"Department": frappe.db.count("Department", {"department_name": DEPARTMENT}),
		"Appraisal Cycle": frappe.db.count("Appraisal Cycle", {"cycle_name": CYCLE}),
		"Appraisal Scorecard Template": frappe.db.count("Appraisal Scorecard Template", {"name": TEMPLATE}),
		"Work Location": frappe.db.count("Work Location", {"name": LOCATION}),
		"Lead": frappe.db.count("Lead", {"first_name": ("like", f"{LAST_NAME}%")}),
		"Job Requisition": frappe.db.count("Job Requisition", {"designation": ("in", (COUNSELLOR, MANAGER))}),
		"Salary Structure": frappe.db.count("Salary Structure", {"name": STRUCTURE}),
		"Institution Update": frappe.db.count(
			"Institution Update", {"title": ("in", [t for t, _b in ANNOUNCEMENTS])}
		),
	}
	left = {k: v for k, v in left.items() if v}
	if left:
		frappe.throw(f"The performance fixtures left records behind: {left}")
