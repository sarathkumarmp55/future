"""Idempotent seed data for Al Noor Trading LLC (Oman).

Used by the test runner (`before_tests` hook) and for dev seeding:
    bench --site hr.local execute future.mobile.tests.seed.run

It creates users with a known password and writes site-wide settings (HR Settings, Payroll
Settings), so it only runs on a test site (`allow_tests`) or a site that opts in explicitly with
`bench --site <site> set-config hr_api_allow_seed 1`. developer_mode alone is not enough: it is
sometimes left on where the seed must never run.

Leave data covers this year and the next (Leave Periods, allocations), and the holiday list runs
from the start of last year to the end of next year, so tests can always find a free future week
in one allocation year, even in late December, and a past working day, even in early January.
"""

from datetime import date

import frappe
from frappe import _
from frappe.utils import (
	add_days,
	add_months,
	get_first_day,
	get_last_day,
	getdate,
	now_datetime,
	nowdate,
)

COMPANY = "Al Noor Trading LLC"
ABBR = "ANT"
PASSWORD = "Test@12345"
MANAGER_USER = "salim@alnoor.test"
EMPLOYEE_USER = "fatma@alnoor.test"
SHIFT_TYPE = "General"
SHIFT_LOCATION = "Head Office"
HR_USER = "huda@alnoor.test"
EVENING_SHIFT = "Evening"
SEED_ATTENDANCE_PATTERN = ("Present", "Present", "Absent", "Half Day", "Work From Home", "On Leave")
# Expense Claim Type -> ANT expense account (name without " - ANT"), PD18
EXPENSE_ACCOUNTS = {
	"Travel": "Travel Expenses",
	"Calls": "Telephone Expenses",
	"Food": "Entertainment Expenses",
	"Medical": "Miscellaneous Expenses",
	"Others": "Miscellaneous Expenses",
}
EXPENSE_PAYABLE_ACCOUNT = f"Creditors - {ABBR}"
ADVANCE_ACCOUNT = f"Employee Advances - {ABBR}"
SALARY_STRUCTURE = "ANT Monthly"
PAYSLIP_BASES = {EMPLOYEE_USER: 800, MANAGER_USER: 1600}
# Submitted full months seeded per user; the employee also gets a current-month draft
PAYSLIP_MONTHS = {EMPLOYEE_USER: 2, MANAGER_USER: 1}
DRAFT_PAYSLIP_USERS = (EMPLOYEE_USER,)
# (component, abbr, type, formula on the assignment's base)
SALARY_COMPONENTS = (
	("Basic", "B", "Earning", "base"),
	("Housing Allowance", "HA", "Earning", "base * .25"),
	("Social Security", "SS", "Deduction", "base * .07"),
)


def seeded_attendance_month(today: date) -> date:
	"""First day of the calendar month before [today]'s."""
	return get_first_day(add_months(today, -1))


def seeded_payslip_months(today: date, joining: date, count: int) -> list[date]:
	"""First days of the [count] latest full calendar months before [today]'s month that are on or
	after [joining]'s month, newest first."""
	first = get_first_day(joining)
	month = seeded_attendance_month(today)
	months = []
	while len(months) < count and month >= first:
		months.append(month)
		month = get_first_day(add_months(month, -1))
	return months


def seed_allowed() -> bool:
	"""A test site (allow_tests), or a site whose config sets hr_api_allow_seed."""
	return bool(frappe.conf.get("allow_tests") or frappe.conf.get("hr_api_allow_seed"))


def before_tests():
	frappe.clear_cache()
	run()
	frappe.db.commit()


def run() -> dict:
	if not seed_allowed():
		frappe.throw(
			_("The development seed can only run on a test site or a site with hr_api_allow_seed set."),
			frappe.PermissionError,
		)
	year = now_datetime().year
	_setup_company(year)
	_holiday_list(year)
	_master_data()
	_user(MANAGER_USER, "Salim", "Al-Harthy", ["Employee", "Leave Approver", "Expense Approver"])
	_user(EMPLOYEE_USER, "Fatma", "Al-Balushi", ["Employee"])
	_user(HR_USER, "Huda", "Al-Rawahi", ["Employee", "HR User"])
	_hr_settings()  # before the shift location so its geolocation gets computed
	manager = _employee("Salim", "Al-Harthy", "Male", MANAGER_USER, "Operations Manager", year)
	employee = _employee(
		"Fatma", "Al-Balushi", "Female", EMPLOYEE_USER, "Sales Executive", year, reports_to=manager
	)
	hr_employee = _employee("Huda", "Al-Rawahi", "Female", HR_USER, "HR Officer", year)
	_hr_user_unrestricted(hr_employee)
	_shift_type()
	_evening_shift()
	_shift_location()
	_shift_assignment(employee, year)
	_shift_routing(employee)
	_leave_setup(employee, year)
	month = seeded_attendance_month(getdate(nowdate()))
	for seeded in (manager, employee, hr_employee):
		_joined_by(seeded, month)
	_seed_attendance(employee, month)
	_expense_setup()
	_advance_account()
	_payroll_setup()
	payslips = {}
	for user, base in PAYSLIP_BASES.items():
		seeded = manager if user == MANAGER_USER else employee
		payslips[seeded] = _seed_payslips(seeded, base, PAYSLIP_MONTHS[user], user in DRAFT_PAYSLIP_USERS)
	return {
		"company": COMPANY,
		"employee": employee,
		"manager": manager,
		"employee_user": EMPLOYEE_USER,
		"manager_user": MANAGER_USER,
		"shift_type": SHIFT_TYPE,
		"shift_location": SHIFT_LOCATION,
		"hr_user": HR_USER,
		"hr_employee": hr_employee,
		"evening_shift": EVENING_SHIFT,
		"attendance_month": month.strftime("%Y-%m"),
		"salary_structure": SALARY_STRUCTURE,
		"payslips": payslips,
	}


def _setup_company(year):
	if frappe.db.exists("Company", COMPANY):
		return
	if frappe.db.a_row_exists("Company"):
		# The test runner executes ERPNext's before_tests first, which completes the
		# wizard with its own "Wind Power LLC"; add ours alongside it.
		frappe.get_doc(
			{
				"doctype": "Company",
				"company_name": COMPANY,
				"abbr": ABBR,
				"default_currency": "OMR",
				"country": "Oman",
				"create_chart_of_accounts_based_on": "Standard Template",
				"chart_of_accounts": "Standard",
			}
		).insert(ignore_permissions=True)
		return
	from frappe.desk.page.setup_wizard.setup_wizard import setup_complete

	setup_complete(
		{
			"currency": "OMR",
			"full_name": "Administrator",
			"company_name": COMPANY,
			"timezone": "Asia/Muscat",
			"company_abbr": ABBR,
			"industry": "Trading",
			"country": "Oman",
			"fy_start_date": f"{year}-01-01",
			"fy_end_date": f"{year}-12-31",
			"language": "english",
			"company_tagline": "Testing",
			"email": "admin@alnoor.test",
			"password": "admin",
			"chart_of_accounts": "Standard",
		}
	)
	if not frappe.db.exists("Company", COMPANY):
		frappe.throw(f"Setup wizard did not create Company {COMPANY}; is setup already marked complete?")


def holiday_list_name(year) -> str:
	return f"ANT {year - 1}-{year + 1}"


def _holiday_list(year):
	name = holiday_list_name(year)
	if not frappe.db.exists("Holiday List", name):
		doc = frappe.new_doc("Holiday List")
		doc.holiday_list_name = name
		doc.from_date = f"{year - 1}-01-01"
		doc.to_date = f"{year + 1}-12-31"
		for day in ("Friday", "Saturday"):
			doc.weekly_off = day
			doc.get_weekly_off_dates()
		doc.insert(ignore_permissions=True)
	frappe.db.set_value("Company", COMPANY, "default_holiday_list", name)
	_assign_holiday_list(name, f"{year - 1}-01-01")


def _assign_holiday_list(holiday_list, from_date):
	"""HRMS 16 resolves holidays (Salary Slip, attendance) from submitted Holiday List Assignments,
	not Company.default_holiday_list alone: assign the seed's list to the company from its start."""
	if not frappe.db.exists("DocType", "Holiday List Assignment"):
		return  # HRMS 15
	filters = {"applicable_for": "Company", "assigned_to": COMPANY, "from_date": from_date, "docstatus": 1}
	if frappe.db.exists("Holiday List Assignment", filters):
		return
	hla = frappe.new_doc("Holiday List Assignment")
	hla.update(
		{
			"applicable_for": "Company",
			"assigned_to": COMPANY,
			"employee_company": COMPANY,
			"holiday_list": holiday_list,
			"from_date": from_date,
		}
	)
	hla.insert(ignore_permissions=True)
	hla.submit()


def _master_data():
	if not frappe.db.exists("Department", {"department_name": "Operations", "company": COMPANY}):
		frappe.get_doc({"doctype": "Department", "department_name": "Operations", "company": COMPANY}).insert(
			ignore_permissions=True
		)
	for d in ("Operations Manager", "Sales Executive", "HR Officer"):
		if not frappe.db.exists("Designation", d):
			frappe.get_doc({"doctype": "Designation", "designation_name": d}).insert(ignore_permissions=True)


def _user(email, first, last, roles):
	if frappe.db.exists("User", email):
		return
	user = frappe.get_doc(
		{
			"doctype": "User",
			"email": email,
			"first_name": first,
			"last_name": last,
			"user_type": "System User",
			"send_welcome_email": 0,
			"new_password": PASSWORD,
		}
	)
	for role in roles:
		user.append("roles", {"role": role})
	user.insert(ignore_permissions=True)


def _employee(first, last, gender, user, designation, year, reports_to=None):
	existing = frappe.db.get_value("Employee", {"user_id": user, "company": COMPANY})
	if existing:
		return existing
	doc = frappe.get_doc(
		{
			"doctype": "Employee",
			"custom_payroll_group": "Staff",
			"first_name": first,
			"last_name": last,
			"gender": gender,
			"date_of_birth": "1990-01-01",
			"date_of_joining": f"{year - 1}-01-01",  # covers the past days the tests may use
			"company": COMPANY,
			"department": frappe.db.get_value(
				"Department", {"department_name": "Operations", "company": COMPANY}
			),
			"designation": designation,
			"status": "Active",
			"user_id": user,
			"reports_to": reports_to,
			"leave_approver": MANAGER_USER if reports_to else None,
			"expense_approver": MANAGER_USER if reports_to else None,
		}
	)
	doc.insert(ignore_permissions=True)
	return doc.name


def _hr_user_unrestricted(hr_employee):
	"""HR works on every employee's records, so the HR user's own Employee must not restrict them
	to it: ERPNext gives an Employee's user an Employee User Permission applied to all doctypes
	(create_user_permission, on by default), under which HR would see and submit only their own
	requests. A site configures its HR staff the same way (HR app D13: HR's own permissions
	apply)."""
	frappe.db.set_value("Employee", hr_employee, "create_user_permission", 0)
	frappe.db.delete("User Permission", {"user": HR_USER, "allow": "Employee"})
	frappe.clear_cache(user=HR_USER)


def _shift_type():
	if frappe.db.exists("Shift Type", SHIFT_TYPE):
		return
	frappe.get_doc(
		{"doctype": "Shift Type", "name": SHIFT_TYPE, "start_time": "08:00:00", "end_time": "17:00:00"}
	).insert(ignore_permissions=True)


def _evening_shift():
	if frappe.db.exists("Shift Type", EVENING_SHIFT):
		return
	frappe.get_doc(
		{"doctype": "Shift Type", "name": EVENING_SHIFT, "start_time": "17:00:00", "end_time": "23:00:00"}
	).insert(ignore_permissions=True)


def _shift_routing(employee):
	"""Fatma's shift requests go to the manager. Saved as Administrator, which the routing guard exempts."""
	if frappe.db.get_value("Employee", employee, "shift_request_approver"):
		return
	doc = frappe.get_doc("Employee", employee)
	doc.shift_request_approver = MANAGER_USER
	doc.save(ignore_permissions=True)


def _joined_by(employee, month):
	"""Seed-owned employees must have joined by the first day of [month], so a database seeded
	earlier (joining dates set then) still covers it. Only ever moves the date earlier."""
	joining = getdate(frappe.db.get_value("Employee", employee, "date_of_joining"))
	if joining > month:
		frappe.db.set_value("Employee", employee, "date_of_joining", month)


def _seed_attendance(employee, month):
	"""Submitted Attendance for every working day (not Fri/Sat, not a holiday) of [month]: the first
	six follow SEED_ATTENDANCE_PATTERN, the rest are Present. Dates that already have a submitted
	Attendance are skipped, so reruns add nothing; other months are never touched."""
	joining = getdate(frappe.db.get_value("Employee", employee, "date_of_joining"))
	if month < get_first_day(joining):
		return
	holiday_list = frappe.db.get_value("Company", COMPANY, "default_holiday_list")
	holidays = {
		getdate(d)
		for d in frappe.get_all(
			"Holiday", filters={"parent": holiday_list}, pluck="holiday_date", ignore_permissions=True
		)
	}
	day, last, index = month, getdate(get_last_day(month)), 0
	while day <= last:
		if day.weekday() not in (4, 5) and day not in holidays and day >= joining:
			status = SEED_ATTENDANCE_PATTERN[index] if index < len(SEED_ATTENDANCE_PATTERN) else "Present"
			index += 1
			if not frappe.db.exists(
				"Attendance", {"employee": employee, "attendance_date": day, "docstatus": 1}
			):
				doc = {
					"doctype": "Attendance",
					"employee": employee,
					"company": COMPANY,
					"attendance_date": day,
					"status": status,
				}
				if status == "Half Day":
					doc["half_day_status"] = "Absent"
				if status == "On Leave":
					doc["leave_type"] = "Annual Leave"
				att = frappe.get_doc(doc)
				att.insert(ignore_permissions=True)
				att.submit()
		day = getdate(add_days(day, 1))


def _shift_location():
	if frappe.db.exists("Shift Location", SHIFT_LOCATION):
		return
	frappe.get_doc(
		{
			"doctype": "Shift Location",
			"location_name": SHIFT_LOCATION,
			"latitude": 23.5880,
			"longitude": 58.3829,
			"checkin_radius": 100,
		}
	).insert(ignore_permissions=True)


def _shift_assignment(employee, year):
	if frappe.db.exists(
		"Shift Assignment", {"employee": employee, "shift_location": SHIFT_LOCATION, "docstatus": 1}
	):
		return
	doc = frappe.get_doc(
		{
			"doctype": "Shift Assignment",
			"employee": employee,
			"company": COMPANY,
			"shift_type": SHIFT_TYPE,
			"shift_location": SHIFT_LOCATION,
			"start_date": f"{year}-01-01",
			"status": "Active",
		}
	)
	doc.insert(ignore_permissions=True)
	doc.submit()


def _hr_settings():
	frappe.db.set_single_value(
		"HR Settings",
		{
			"allow_geolocation_tracking": 1,
			"allow_employee_checkin_from_mobile_app": 1,
			"allow_multiple_shift_assignments": 1,
		},
	)


LEAVE_TYPES = {"Annual Leave": 30, "Sick Leave": 10}
SEED_HOLIDAYS = ((20, "National Day"), (40, "Company Day"))


def _leave_setup(employee, year):
	for name, maximum in LEAVE_TYPES.items():
		if not frappe.db.exists("Leave Type", name):
			frappe.get_doc(
				{
					"doctype": "Leave Type",
					"leave_type_name": name,
					"max_leaves_allowed": maximum,
					"is_carry_forward": 0,
				}
			).insert(ignore_permissions=True)
	for period in (year, year + 1):
		_leave_period_and_allocations(employee, period)
	_seed_holidays(year)


def _leave_period_and_allocations(employee, year):
	if not frappe.db.exists("Leave Period", {"company": COMPANY, "from_date": f"{year}-01-01"}):
		frappe.get_doc(
			{
				"doctype": "Leave Period",
				"from_date": f"{year}-01-01",
				"to_date": f"{year}-12-31",
				"is_active": 1,
				"company": COMPANY,
			}
		).insert(ignore_permissions=True)
	for name, days in LEAVE_TYPES.items():
		if frappe.db.exists(
			"Leave Allocation",
			{"employee": employee, "leave_type": name, "docstatus": 1, "from_date": f"{year}-01-01"},
		):
			continue
		doc = frappe.get_doc(
			{
				"doctype": "Leave Allocation",
				"employee": employee,
				"leave_type": name,
				"from_date": f"{year}-01-01",
				"to_date": f"{year}-12-31",
				"new_leaves_allocated": days,
			}
		)
		doc.insert(ignore_permissions=True)
		doc.submit()


def _seed_holidays(year):
	"""The seed owns its two holidays: every run replaces them with the next working days on or after
	today+20 and today+40, so they stay upcoming. Fri/Sat (weekly offs) and dates already in the list
	are skipped. The list runs to the end of next year, so they always fit; the fallback (the latest
	free working days in the list) only guards against a list cut short."""
	hl = frappe.get_doc("Holiday List", holiday_list_name(year))
	descriptions = [d for _offset, d in SEED_HOLIDAYS]
	hl.holidays = [h for h in hl.holidays if h.description not in descriptions]
	taken = {getdate(h.holiday_date) for h in hl.holidays}
	end = getdate(hl.to_date)
	today = getdate(nowdate())

	def free(date):
		return date.weekday() not in (4, 5) and date not in taken

	chosen = []
	for offset, description in SEED_HOLIDAYS:
		date = getdate(add_days(today, offset))
		while date <= end and not free(date):
			date = getdate(add_days(date, 1))
		if date > end:
			# No room after the target: fall back to the latest free working day in the list
			date = end
			while not free(date):
				date = getdate(add_days(date, -1))
		taken.add(date)
		chosen.append((date, description))
	for date, description in chosen:
		hl.append("holidays", {"holiday_date": date, "description": description})
	hl.holidays.sort(key=lambda h: getdate(h.holiday_date))
	for i, h in enumerate(hl.holidays, 1):
		h.idx = i
	hl.save(ignore_permissions=True)


def _expense_setup():
	"""Every Expense Claim Type has exactly one ANT account (PD18), and claims are payable to
	Creditors. Without an account row HRMS rejects every claim on save."""
	for expense_type, account in EXPENSE_ACCOUNTS.items():
		account = f"{account} - {ABBR}"
		if not frappe.db.exists("Expense Claim Type", expense_type):
			frappe.get_doc({"doctype": "Expense Claim Type", "expense_type": expense_type}).insert(
				ignore_permissions=True
			)
		doc = frappe.get_doc("Expense Claim Type", expense_type)
		ours = [row for row in doc.accounts if row.company == COMPANY]
		if [row.default_account for row in ours] == [account]:
			continue
		doc.accounts = [row for row in doc.accounts if row.company != COMPANY]
		doc.append("accounts", {"company": COMPANY, "default_account": account})
		doc.save(ignore_permissions=True)
	if frappe.db.get_value("Company", COMPANY, "default_expense_claim_payable_account") != (
		EXPENSE_PAYABLE_ACCOUNT
	):
		frappe.db.set_value(
			"Company", COMPANY, "default_expense_claim_payable_account", EXPENSE_PAYABLE_ACCOUNT
		)


def _advance_account():
	"""HRMS requires a Receivable advance account, but ERPNext's standard chart creates "Employee
	Advances" as Payable. Fixed only while no GL Entry references the account: an account with
	ledger history is never altered."""
	if frappe.db.get_value("Company", COMPANY, "default_employee_advance_account") != ADVANCE_ACCOUNT:
		frappe.db.set_value("Company", COMPANY, "default_employee_advance_account", ADVANCE_ACCOUNT)
	if frappe.db.get_value("Account", ADVANCE_ACCOUNT, "account_type") == "Receivable":
		return
	if frappe.db.exists("GL Entry", {"account": ADVANCE_ACCOUNT}):
		return
	doc = frappe.get_doc("Account", ADVANCE_ACCOUNT)
	doc.account_type = "Receivable"
	doc.save(ignore_permissions=True)


def _payroll_setup():
	"""Salary Structure "ANT Monthly" (PD18): B = base, HA = base x .25, SS = base x .07, submitted.
	Slips are never emailed, and payment days follow leave (not the seeded attendance, whose
	absences would otherwise prorate the seeded slips)."""
	frappe.db.set_single_value(
		"Payroll Settings", {"email_salary_slip_to_employee": 0, "payroll_based_on": "Leave"}
	)
	for component, abbr, component_type, _formula in SALARY_COMPONENTS:
		if not frappe.db.exists("Salary Component", component):
			frappe.get_doc(
				{
					"doctype": "Salary Component",
					"salary_component": component,
					"salary_component_abbr": abbr,
					"type": component_type,
				}
			).insert(ignore_permissions=True)
	if frappe.db.exists("Salary Structure", SALARY_STRUCTURE):
		doc = frappe.get_doc("Salary Structure", SALARY_STRUCTURE)
		if doc.docstatus == 0:
			doc.submit()
		return
	doc = frappe.get_doc(
		{
			"doctype": "Salary Structure",
			"__newname": SALARY_STRUCTURE,
			"company": COMPANY,
			"currency": frappe.db.get_value("Company", COMPANY, "default_currency"),
			"payroll_frequency": "Monthly",
			"is_active": "Yes",
		}
	)
	for component, _abbr, component_type, formula in SALARY_COMPONENTS:
		doc.append(
			"earnings" if component_type == "Earning" else "deductions",
			{"salary_component": component, "amount_based_on_formula": 1, "formula": formula},
		)
	doc.insert(ignore_permissions=True)
	doc.submit()


def _fiscal_year(day):
	"""Slips need a Fiscal Year for their start date (HRMS's year-to-date totals). When none covers
	[day], creates one for [day]'s calendar year, cut short (is_short_year) where existing Fiscal
	Years already cover part of it, so it never overlaps them. Named after the year or, when a Fiscal
	Year of that name already exists with other dates (say "2026" running April to March), after
	the year plus a suffix: "2026 (ANT)", "2026 (ANT 2)", ..."""
	if frappe.db.exists("Fiscal Year", {"year_start_date": ["<=", day], "year_end_date": [">=", day]}):
		return
	start, end = date(day.year, 1, 1), date(day.year, 12, 31)
	before = frappe.get_all(
		"Fiscal Year", filters={"year_end_date": ["between", [start, day]]}, pluck="year_end_date"
	)
	after = frappe.get_all(
		"Fiscal Year", filters={"year_start_date": ["between", [day, end]]}, pluck="year_start_date"
	)
	if before:
		start = getdate(add_days(max(before), 1))
	if after:
		end = getdate(add_days(min(after), -1))
	name, n = str(day.year), 1
	while frappe.db.exists("Fiscal Year", name):
		name = f"{day.year} ({ABBR}{'' if n == 1 else f' {n}'})"
		n += 1
	frappe.get_doc(
		{
			"doctype": "Fiscal Year",
			"year": name,
			"year_start_date": start,
			"year_end_date": end,
			"is_short_year": int((start, end) != (date(day.year, 1, 1), date(day.year, 12, 31))),
		}
	).insert(ignore_permissions=True)


def _salary_assignment(employee, base, from_date):
	"""A submitted ANT Monthly assignment applicable on [from_date], created only when none is."""
	if frappe.db.exists(
		"Salary Structure Assignment",
		{
			"employee": employee,
			"salary_structure": SALARY_STRUCTURE,
			"from_date": ["<=", from_date],
			"docstatus": 1,
		},
	):
		return
	doc = frappe.get_doc(
		{
			"doctype": "Salary Structure Assignment",
			"employee": employee,
			"salary_structure": SALARY_STRUCTURE,
			"company": COMPANY,
			"currency": frappe.db.get_value("Company", COMPANY, "default_currency"),
			"from_date": from_date,
			"base": base,
		}
	)
	doc.insert(ignore_permissions=True)
	doc.submit()


def _seed_payslips(employee, base, count, draft):
	"""Submitted slips for the [count] latest full months (seeded_payslip_months; the employee's
	joining date is moved back to cover them) and, when [draft], a draft for the current month.
	A month that already has a non-cancelled slip gets no new one; a draft left in a month that is
	now full (a past run's current-month draft) is submitted. Returns the slip names, newest first."""
	today = getdate(nowdate())
	current = get_first_day(today)
	earliest = get_first_day(add_months(today, -count))
	_joined_by(employee, earliest)
	joining = getdate(frappe.db.get_value("Employee", employee, "date_of_joining"))
	months = seeded_payslip_months(today, joining, count)
	if draft:
		months.insert(0, current)
	if not months:
		return []
	_salary_assignment(employee, base, max(months[-1], joining))
	names = []
	for month in reversed(months):  # oldest first, so slip numbers follow the months
		_fiscal_year(month)
		name = frappe.db.get_value(
			"Salary Slip", {"employee": employee, "start_date": month, "docstatus": ["!=", 2]}
		)
		if name:
			doc = frappe.get_doc("Salary Slip", name)
		else:
			end = getdate(get_last_day(month))
			doc = frappe.get_doc(
				{
					"doctype": "Salary Slip",
					"employee": employee,
					"company": COMPANY,
					"payroll_frequency": "Monthly",
					"start_date": month,
					"end_date": end,
					"posting_date": today if month == current else end,
				}
			)
			doc.insert(ignore_permissions=True)
		if month != current and doc.docstatus == 0:
			doc.submit()
		names.insert(0, doc.name)
	return names


SETTINGS_DOCTYPE = "Future Connect Settings"


def settings_defaults() -> dict:
	"""The DocType's declared defaults for Future Connect Settings (field -> default)."""
	meta = frappe.get_meta(SETTINGS_DOCTYPE)
	return {f.fieldname: f.default for f in meta.fields if f.default is not None and f.fieldtype != "Section Break"}


def reset_settings_to_defaults():
	"""Put Future Connect Settings back on the DocType defaults (used to repair a polluted site)."""
	from future.mobile.connect.context import clear_settings_cache

	frappe.db.set_single_value(SETTINGS_DOCTYPE, settings_defaults())
	frappe.db.commit()
	clear_settings_cache()


class RestoreConnectSettings:
	"""Mixin for test cases: restores Future Connect Settings to what they were before the class ran."""

	# set on a class whose tests create Employees: the ones it adds are deleted again afterwards
	DELETE_NEW_EMPLOYEES = False

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls._employees_before = set(frappe.get_all("Employee", pluck="name"))
		cls._settings_before = {
			k: v
			for k, v in frappe.db.get_singles_dict(SETTINGS_DOCTYPE).items()
			if k not in ("modified", "modified_by", "creation", "owner")
		}

	@classmethod
	def tearDownClass(cls):
		from future.mobile.connect.context import clear_settings_cache

		frappe.set_user("Administrator")
		before = getattr(cls, "_settings_before", None)
		if before:
			frappe.db.set_single_value(SETTINGS_DOCTYPE, before)
			frappe.db.commit()
		clear_settings_cache()
		if cls.DELETE_NEW_EMPLOYEES:
			delete_employees_except(cls._employees_before)
		super().tearDownClass()


EMPLOYEE_DOCTYPES = (
	"Attendance",
	"Attendance Request",
	"Compensatory Leave Request",
	"Employee Checkin",
	"Leave Application",
	"Leave Allocation",
	"Leave Ledger Entry",
	"Shift Request",
	"Shift Assignment",
	"Expense Claim",
	"Employee Advance",
	"Salary Slip",
)


def delete_employees_except(keep: set):
	"""Delete the Employees not in `keep` with the leave documents that point at them (test clean-up)."""
	seeded = set(frappe.get_all("Employee", {"user_id": ("in", (EMPLOYEE_USER, MANAGER_USER, HR_USER))}, pluck="name"))
	extra = [e for e in frappe.get_all("Employee", pluck="name") if e not in keep and e not in seeded]
	for name in extra:
		# Frappe reverts the naming series when the last employee goes, so a later employee can get
		# this ID again: nothing of the old one may stay behind
		for dt in EMPLOYEE_DOCTYPES:
			frappe.db.delete(dt, {"employee": name})
		frappe.delete_doc("Employee", name, force=True, ignore_permissions=True)
	frappe.db.commit()



def level_employee(user: str | None) -> str | None:
	"""The Employee of `user` (any company), created when missing: approval levels 1-4 name an Employee,
	whose login decides (connect.chain). Created without the Employee User Permission, so the user still
	sees the requests they approve."""
	if not user:
		return None
	existing = frappe.db.get_value("Employee", {"user_id": user})
	if existing:
		return existing
	doc = frappe.get_doc(
		{
			"doctype": "Employee",
			"custom_payroll_group": "Staff",
			"first_name": user.split("@")[0].replace(".", " ").title(),
			"gender": "Female",
			"date_of_birth": "1990-01-01",
			"date_of_joining": "2020-01-01",
			"company": COMPANY,
			"status": "Active",
			"user_id": user,
			"create_user_permission": 0,
		}
	)
	doc.insert(ignore_permissions=True)
	frappe.db.delete("User Permission", {"user": user, "allow": "Employee"})
	return doc.name


def drop_level_employees(users) -> None:
	"""Delete the Employees level_employee made for these users (and any field still naming them)."""
	names = frappe.get_all("Employee", filters={"user_id": ("in", list(users))}, pluck="name")
	if not names:
		return
	for field in (*(f"custom_approval_level_{n}" for n in range(1, 5)), "custom_hod", "reports_to"):
		frappe.db.set_value("Employee", {field: ("in", names)}, field, None, update_modified=False)
	for name in names:
		frappe.delete_doc("Employee", name, force=1, ignore_permissions=True)
