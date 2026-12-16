from datetime import date

import frappe
from frappe.tests import IntegrationTestCase

from future.hr.consultant.policy import consultant_group
from future.mobile.connect import codes, team
from future.mobile.connect.context import clear_settings_cache
from future.mobile.tests import seed

# a Select option no site Employee has; set with db.set_value, which skips the option check
GROUP = "Team Test Consultants"
GROUP_B = "Team Test Consultants B"
HR_MGR_USER = "team.hrmanager@future.test"
LEAVE_APPROVER_USER = "team.leaveappr@future.test"


def _emp(first, **fields):
	doc = frappe.get_doc(
		{
			"doctype": "Employee",
			"custom_payroll_group": "Staff",
			"first_name": first,
			"last_name": "Team",
			"gender": "Male",
			"date_of_birth": "1990-01-01",
			"date_of_joining": "2020-01-01",
			"company": seed.COMPANY,
			"designation": "Sales Executive",
			"status": "Active",
			**fields,
		}
	)
	doc.insert(ignore_permissions=True)
	return doc.name


def _dept(name, parent=None, hod=None):
	doc = frappe.get_doc(
		{
			"doctype": "Department",
			"department_name": name,
			"company": seed.COMPANY,
			"parent_department": parent or "All Departments",
			"custom_hod": hod,
			"is_group": 1,
		}
	)
	doc.insert(ignore_permissions=True)
	return doc.name


def _drop_team_departments():
	"""Delete the Team % departments, first putting any Employee in one back in the seed Operations
	department so later suites do not find a missing Department link."""
	names = frappe.get_all(
		"Department", {"department_name": ("like", "Team %")}, order_by="lft desc", pluck="name"
	)
	if not names:
		return
	operations = frappe.db.get_value("Department", {"department_name": "Operations", "company": seed.COMPANY})
	frappe.db.set_value(
		"Employee", {"department": ("in", names)}, "department", operations, update_modified=False
	)
	for name in names:
		frappe.delete_doc("Department", name, force=True, ignore_permissions=True)


class TestConnectTeam(seed.RestoreConnectSettings, IntegrationTestCase):
	DELETE_NEW_EMPLOYEES = True

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = seed.run()

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		_drop_team_departments()
		frappe.delete_doc("User", HR_MGR_USER, force=True, ignore_permissions=True)
		frappe.delete_doc("User", LEAVE_APPROVER_USER, force=True, ignore_permissions=True)
		super().tearDownClass()

	def setUp(self):
		frappe.set_user("Administrator")
		self.emp = self.seed["employee"]
		self.mgr = self.seed["manager"]
		self.mgr_user = self.seed["manager_user"]
		frappe.db.set_single_value("Future Connect Settings", "team_hr_sees_all", 1)
		clear_settings_cache()

	def tearDown(self):
		frappe.set_user("Administrator")
		clear_settings_cache()

	def test_reporting_manager_sees_direct_reportees(self):
		sub = _emp("Sub", reports_to=self.emp)
		members = team.team_of(self.mgr_user)
		self.assertIn(self.emp, members)
		self.assertNotIn(sub, members)

	def test_leave_approver_sees_assigned(self):
		# a throwaway user: HRMS grants (and never removes) the Leave Approver role of whoever is named
		if not frappe.db.exists("User", LEAVE_APPROVER_USER):
			frappe.get_doc(
				{
					"doctype": "User",
					"email": LEAVE_APPROVER_USER,
					"first_name": "Appr",
					"send_welcome_email": 0,
					"roles": [{"role": "Employee"}],
				}
			).insert(ignore_permissions=True)
		x = _emp("Appr", leave_approver=LEAVE_APPROVER_USER)
		self.assertIn(x, team.team_of(LEAVE_APPROVER_USER))

	def test_hod_includes_child_department(self):
		p = _dept("Team P", hod=self.mgr)
		c = _dept("Team C", parent=p)
		s = _dept("Team S")
		in_p = _emp("InP", department=p)
		in_c = _emp("InC", department=c)
		in_s = _emp("InS", department=s)
		members = team.team_of(self.mgr_user)
		self.assertIn(in_p, members)
		self.assertIn(in_c, members)
		self.assertNotIn(in_s, members)

	def test_member_counted_once(self):
		p = _dept("Team Once", hod=self.mgr)
		x = _emp("Once", reports_to=self.mgr, department=p)
		self.assertEqual(team.team_of(self.mgr_user).count(x), 1)
		self.assertEqual(team.team_size(self.mgr_user), len(team.team_of(self.mgr_user)))

	def _hr_manager(self):
		if not frappe.db.exists("User", HR_MGR_USER):
			frappe.get_doc(
				{
					"doctype": "User",
					"email": HR_MGR_USER,
					"first_name": "Hrm",
					"send_welcome_email": 0,
					"roles": [{"role": "HR Manager"}],
				}
			).insert(ignore_permissions=True)
		return HR_MGR_USER

	def test_hr_manager_sees_all_when_setting_on(self):
		user = self._hr_manager()
		members = team.team_of(user)
		active = frappe.get_all("Employee", {"status": "Active"}, pluck="name")
		self.assertCountEqual(members, active)

	def test_hr_manager_sees_all_when_setting_off(self):
		user = self._hr_manager()
		frappe.db.set_single_value("Future Connect Settings", "team_hr_sees_all", 0)
		clear_settings_cache()
		self.assertEqual(team.team_of(user), [])
		self.assertEqual(team.team_size(user), 0)

	def test_left_employees_excluded(self):
		x = _emp("Gone", reports_to=self.mgr)
		self.assertIn(x, team.team_of(self.mgr_user))
		frappe.db.set_value("Employee", x, {"status": "Left", "relieving_date": "2024-01-01"})
		self.assertNotIn(x, team.team_of(self.mgr_user))

	def test_self_excluded(self):
		p = _dept("Team Self", hod=self.mgr)
		frappe.db.set_value("Employee", self.mgr, "department", p)
		self.assertNotIn(self.mgr, team.team_of(self.mgr_user))

	def test_require_member_403(self):
		frappe.set_user(self.seed["employee_user"])
		with self.assertRaises(frappe.PermissionError):
			team.require_member(self.mgr)

	def test_in_team(self):
		self.assertTrue(team.in_team(self.mgr_user, self.emp))
		self.assertFalse(team.in_team(self.mgr_user, self.mgr))

	def test_fields_and_settings_exist(self):
		self.assertTrue(frappe.get_meta("Department").has_field("custom_hod"))
		settings = frappe.get_single("Future Connect Settings")
		self.assertEqual(settings.team_hr_sees_all, 1)
		self.assertEqual(settings.notify_applicant_on_next_level, 1)
		self.assertEqual(settings.team_leave_lookahead_days, 7)


def _holiday_list(name, day, weekly_off=0):
	"""A one-day Holiday List, assigned to the employee by _on_list (HRMS 16 resolves from assignments)."""
	if not frappe.db.exists("Holiday List", name):
		frappe.get_doc(
			{
				"doctype": "Holiday List",
				"holiday_list_name": name,
				"from_date": day,
				"to_date": day,
				"holidays": [{"holiday_date": day, "description": "Test", "weekly_off": weekly_off}],
			}
		).insert(ignore_permissions=True)
	return name


def _on_list(employee, holiday_list, day):
	hla = frappe.new_doc("Holiday List Assignment")
	hla.update(
		{
			"applicable_for": "Employee",
			"assigned_to": employee,
			"employee_company": seed.COMPANY,
			"holiday_list": holiday_list,
			"from_date": day,
		}
	)
	hla.insert(ignore_permissions=True)
	hla.submit()
	return employee


def _submitted(doc):
	"""Insert without validation and mark submitted, so a test needs no leave balance or shift."""
	doc.flags.ignore_validate = True
	doc.flags.ignore_mandatory = True
	doc.insert(ignore_permissions=True)
	frappe.db.set_value(doc.doctype, doc.name, "docstatus", 1)
	return doc.name


def _leave(employee, day, half_day=0):
	return _submitted(
		frappe.get_doc(
			{
				"doctype": "Leave Application",
				"employee": employee,
				"leave_type": "Casual Leave",
				"from_date": day,
				"to_date": day,
				"half_day": half_day,
				"half_day_date": day if half_day else None,
				"status": "Approved",
				"company": seed.COMPANY,
			}
		)
	)


def _checkin(employee, day):
	doc = frappe.get_doc(
		{"doctype": "Employee Checkin", "employee": employee, "time": f"{day} 09:00:00", "log_type": "IN"}
	)
	doc.flags.ignore_validate = True
	doc.insert(ignore_permissions=True)


def _absent(employee, day):
	_submitted(
		frappe.get_doc(
			{
				"doctype": "Attendance",
				"employee": employee,
				"attendance_date": day,
				"status": "Absent",
				"company": seed.COMPANY,
			}
		)
	)


class TestConnectTeamToday(seed.RestoreConnectSettings, IntegrationTestCase):
	DELETE_NEW_EMPLOYEES = True

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = seed.run()

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		_drop_team_departments()
		for name in frappe.get_all(
			"Holiday List Assignment", {"holiday_list": ("like", "Team HL%")}, pluck="name"
		):
			frappe.db.set_value("Holiday List Assignment", name, "docstatus", 2)
			frappe.delete_doc("Holiday List Assignment", name, force=True, ignore_permissions=True)
		for name in frappe.get_all("Holiday List", {"name": ("like", "Team HL%")}, pluck="name"):
			frappe.delete_doc("Holiday List", name, force=True, ignore_permissions=True)
		super().tearDownClass()

	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.set_single_value("Future Connect Settings", "team_hr_sees_all", 1)
		clear_settings_cache()
		self.mgr = self.seed["manager"]
		self.mgr_user = self.seed["manager_user"]
		self.day = date(2031, 3, 5)

	def tearDown(self):
		frappe.set_user("Administrator")
		clear_settings_cache()

	def _team_emp(self, first, **fields):
		return _emp(first, reports_to=self.mgr, **fields)

	def _statuses(self):
		cases = {}
		cases["on_leave"] = self._team_emp("OnLeave")
		_on_list(cases["on_leave"], _holiday_list("Team HL A", self.day), self.day)
		_leave(cases["on_leave"], self.day)
		cases["holiday"] = self._team_emp("Hol")
		_on_list(cases["holiday"], _holiday_list("Team HL B", self.day), self.day)
		_checkin(cases["holiday"], self.day)
		cases["week_off"] = self._team_emp("Wk")
		_on_list(cases["week_off"], _holiday_list("Team HL C", self.day, 1), self.day)
		cases["present"] = self._team_emp("Pres")
		_checkin(cases["present"], self.day)
		cases["absent"] = self._team_emp("Abs")
		_absent(cases["absent"], self.day)
		cases["not_punched"] = self._team_emp("Nope")
		cases["half_day_leave"] = self._team_emp("Half")
		_leave(cases["half_day_leave"], self.day, half_day=1)
		return cases

	def test_status_order(self):
		cases = self._statuses()
		result = team.today_status(list(cases.values()), self.day)
		for status, employee in cases.items():
			self.assertEqual(result[employee], status, status)

	def test_summary_counts(self):
		cases = self._statuses()
		with self.patch_today():
			frappe.set_user(self.mgr_user)
			out = team.summary()
		# the summary counts the team group only: consultants of the site are left out
		everyone = team.team_of(self.mgr_user)
		consultants = frappe.get_all(
			"Employee",
			{"name": ("in", everyone), "custom_payroll_group": consultant_group()},
			pluck="name",
		)
		members = [name for name in everyone if name not in consultants]
		self.assertEqual(out["total"], len(members))
		# earlier tests leave their employees in the team (rolled back per class), so compare with
		# the per-employee statuses, which test_status_order pins down
		statuses = team.today_status(members, self.day)
		for status, employee in cases.items():
			self.assertEqual(statuses[employee], status)
		count = list(statuses.values()).count
		today = out["today"]
		self.assertEqual(sum(today.values()), len(members))
		self.assertEqual(today["on_leave"], count("on_leave") + count("half_day_leave"))
		self.assertEqual(today["off"], count("holiday") + count("week_off"))
		self.assertEqual(today["present"], count("present"))
		self.assertEqual(today["absent"], count("absent"))
		self.assertEqual(today["not_punched"], count("not_punched"))
		self.assertGreaterEqual(today["on_leave"], 2)
		self.assertGreaterEqual(today["off"], 2)
		counts = [d["count"] for d in out["by_department"]]
		self.assertEqual(counts, sorted(counts, reverse=True))
		self.assertEqual(sum(counts), len(members))

	def patch_today(self):
		from unittest.mock import patch

		return patch("future.mobile.connect.team._today", return_value=self.day)

	def test_members_search_and_filter(self):
		d1 = _dept("Team Srch One")
		d2 = _dept("Team Srch Two")
		a = self._team_emp("Zebulon", department=d1)
		b = self._team_emp("Zebrina", department=d2)
		frappe.set_user(self.mgr_user)
		by_name = team.members(search="Zebul")
		self.assertEqual([m["employee"] for m in by_name], [a])
		self.assertEqual(by_name[0]["code"], a)
		self.assertEqual([m["employee"] for m in team.members(search=b)], [b])
		self.assertEqual(sorted(m["employee"] for m in team.members(search="Zeb", department=d2)), [b])
		everyone = team.members(page_length=100)
		self.assertGreaterEqual(len(everyone), 2)
		page = team.members(start=1, page_length=1)
		self.assertEqual([m["employee"] for m in page], [everyone[1]["employee"]])
		for key in ("employee", "name", "code", "designation", "department", "image_url", "today_status"):
			self.assertIn(key, everyone[0])

	def _consultants(self, group=GROUP):
		saved = frappe.db.sql(
			"select value from tabSingles where doctype='Future HR Settings' and field='consultant_payroll_group'"
		)
		frappe.db.set_single_value("Future HR Settings", "consultant_payroll_group", group)
		before = set(frappe.get_all("Employee", pluck="name"))

		def restore():
			# the restore commits: first delete this test's own employees (and their check-ins), so the
			# commit never makes them permanent on the test site
			frappe.set_user("Administrator")
			seed.delete_employees_except(before)
			frappe.db.set_single_value(
				"Future HR Settings", "consultant_payroll_group", saved[0][0] if saved else None
			)
			frappe.db.commit()

		self.addCleanup(restore)

	def test_members_search_designation(self):
		if not frappe.db.exists("Designation", "Team Zookeeper"):
			frappe.get_doc({"doctype": "Designation", "designation_name": "Team Zookeeper"}).insert()
		a = self._team_emp("Desig", designation="Team Zookeeper")
		self._team_emp("Other")
		frappe.set_user(self.mgr_user)
		self.assertEqual([m["employee"] for m in team.members(search="Zookeeper")], [a])

	def test_members_groups_split_consultants(self):
		self._consultants()
		staff = self._team_emp("Staffer")
		nogroup = self._team_emp("Ungrouped")
		frappe.db.set_value("Employee", nogroup, "custom_payroll_group", None)
		consultant = self._team_emp("Consul")
		frappe.db.set_value("Employee", consultant, "custom_payroll_group", GROUP)
		_checkin(consultant, date.today())
		frappe.set_user(self.mgr_user)
		listed = [m["employee"] for m in team.members(page_length=100)]
		self.assertIn(staff, listed)
		self.assertIn(nogroup, listed)
		self.assertNotIn(consultant, listed)
		consultants = team.members(group="consultants", page_length=100)
		self.assertEqual([m["employee"] for m in consultants], [consultant])
		self.assertEqual(consultants[0]["punch"]["state"], "in")
		self.assertTrue(consultants[0]["punch"]["time"])
		self.assertEqual(
			[m["punch"] for m in team.members(search="Staffer")], [{"state": None, "time": None}]
		)
		self.assertEqual(team.members(group="consultants", search="Staffer"), [])

	def test_summary_counts_group_only_and_has_consultants(self):
		self._consultants(GROUP_B)
		self._team_emp("Plain")
		frappe.set_user(self.mgr_user)
		before = team.summary()
		self.assertIs(before["has_consultants"], False)
		frappe.set_user("Administrator")
		consultant = self._team_emp("Consul2")
		frappe.db.set_value("Employee", consultant, "custom_payroll_group", GROUP_B)
		_checkin(consultant, date.today())
		frappe.set_user(self.mgr_user)
		both = team.summary()
		self.assertIs(both["has_consultants"], True)
		self.assertEqual(both["total"], before["total"])
		only = team.summary(group="consultants")
		self.assertEqual(only["total"], 1)
		self.assertEqual((only["in_now"], only["out_now"]), (1, 0))
		self.assertEqual(sum(only["today"].values()), 1)
		self.assertEqual((both["in_now"], both["out_now"]), (before["in_now"], before["out_now"]))

	def test_blank_consultant_group_means_no_consultants(self):
		from unittest.mock import patch

		self._team_emp("Anyone")
		frappe.set_user(self.mgr_user)
		with patch("future.mobile.connect.team.consultant_group", return_value=""):
			self.assertEqual(team.members(group="consultants", page_length=100), [])
			self.assertEqual(team.summary(group="consultants")["total"], 0)
			self.assertTrue(team.members(page_length=100))
			self.assertEqual(team.summary()["total"], len(team.team_of(self.mgr_user)))
			self.assertIs(team.summary()["has_consultants"], False)

	def test_members_page_is_capped(self):
		for i in range(105):
			self._team_emp(f"Cap{i}")
		frappe.set_user(self.mgr_user)
		self.assertEqual(len(team.members(page_length=1000)), 100)
		self.assertEqual(len(team.members(page_length=0)), 1)
		self.assertEqual(team.members(start=-5, page_length=3), team.members(start=0, page_length=3))

	def test_members_outsider_gets_only_own_team(self):
		x = self._team_emp("Insider")
		frappe.set_user(self.seed["employee_user"])
		listed = [m["employee"] for m in team.members(page_length=100)]
		self.assertNotIn(x, listed)
		self.assertEqual(listed, team.team_of(self.seed["employee_user"]))

	def test_summary_query_bound(self):
		for i in range(40):
			_emp(f"Bulk{i}", reports_to=self.mgr)
		frappe.set_user(self.mgr_user)
		team.summary()  # warm the doctype meta and settings caches: count the steady state
		with self.assertQueryCount(25):
			out = team.summary()
		self.assertGreaterEqual(out["total"], 40)


class TestConnectTeamMember(seed.RestoreConnectSettings, IntegrationTestCase):
	DELETE_NEW_EMPLOYEES = True

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = seed.run()

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		for name in frappe.get_all("Leave Application", {"description": "Team test"}, pluck="name"):
			frappe.db.set_value("Leave Application", name, "docstatus", 2)
			frappe.delete_doc("Leave Application", name, force=True, ignore_permissions=True)
		super().tearDownClass()

	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.set_single_value("Future Connect Settings", "team_hr_sees_all", 1)
		frappe.db.set_single_value("Future Connect Settings", "team_leave_lookahead_days", 7)
		clear_settings_cache()
		self.mgr = self.seed["manager"]
		self.mgr_user = self.seed["manager_user"]
		self.today = team._today()

	def tearDown(self):
		frappe.set_user("Administrator")
		clear_settings_cache()

	def _member(self, first, **fields):
		return _emp(first, reports_to=self.mgr, **fields)

	def _leave_in(self, employee, offset, nights=0):
		from frappe.utils import add_days

		doc = frappe.get_doc(
			{
				"doctype": "Leave Application",
				"employee": employee,
				"leave_type": "Casual Leave",
				"from_date": add_days(self.today, offset),
				"to_date": add_days(self.today, offset + nights),
				"status": "Approved",
				"description": "Team test",
				"company": seed.COMPANY,
			}
		)
		return _submitted(doc)

	def test_member_detail_for_team_member(self):
		member = self._member("Detail", cell_number="9876500000")
		frappe.set_user(self.mgr_user)
		out = team.member(member)
		for key in (
			"employee",
			"name",
			"code",
			"designation",
			"department",
			"image_url",
			"date_of_joining",
			"cell_number",
		):
			self.assertIn(key, out["profile"])
		self.assertEqual(out["profile"]["employee"], member)
		self.assertEqual(out["profile"]["cell_number"], "9876500000")
		self.assertEqual(out["profile"]["date_of_joining"], "2020-01-01")
		self.assertEqual(out["calendar"]["month"], self.today.strftime("%Y-%m"))
		self.assertEqual(team.member(member, month=self.today.strftime("%Y-%m"))["calendar"], out["calendar"])
		self.assertEqual(out["balances"], {})  # no allocation, no balance cards (never CL/SL zeros)

	def test_member_detail_balances_from_settings(self):
		member = self._member("Bal")
		seed._leave_period_and_allocations(member, self.today.year)
		frappe.db.set_single_value("Future Connect Settings", "cl_leave_type", "Annual Leave")
		frappe.db.set_single_value("Future Connect Settings", "sl_leave_type", "")
		clear_settings_cache()
		frappe.set_user(self.mgr_user)
		balances = team.member(member)["balances"]
		self.assertEqual(balances[codes.code_for("Annual Leave", set())], 30.0)
		# every allocated type under its code (codes table), never LV, never an unallocated EL/COFF
		self.assertEqual(balances[codes.code_for("Sick Leave", set())], 10.0)
		self.assertEqual(len(balances), 2)
		self.assertNotIn("LV", balances)

	def test_member_detail_outsider_403(self):
		frappe.set_user(self.seed["employee_user"])
		with self.assertRaises(frappe.PermissionError):
			team.member(self.mgr)

	def test_member_detail_has_no_salary_or_documents(self):
		member = self._member("Lean")
		frappe.set_user(self.mgr_user)
		self.assertEqual(sorted(team.member(member)), ["balances", "calendar", "profile"])

	def test_team_leave_lookahead(self):
		member = self._member("Ahead")
		self._leave_in(member, 3)
		self._leave_in(member, 10)
		frappe.set_user(self.mgr_user)
		rows = team.leave(days=7)["on_leave"]
		self.assertEqual([r["employee"] for r in rows if r["employee"] == member], [member])
		one = next(r for r in rows if r["employee"] == member)
		self.assertEqual(one["leave_type"], "Casual Leave")
		self.assertEqual(one["from_date"], str(frappe.utils.add_days(self.today, 3)))
		self.assertFalse(one["half_day"])
		self.assertEqual([r["from_date"] for r in rows if r["employee"] == member], [one["from_date"]])
		frappe.set_user("Administrator")
		frappe.db.set_single_value("Future Connect Settings", "team_leave_lookahead_days", 14)
		clear_settings_cache()
		frappe.set_user(self.mgr_user)
		self.assertEqual(len([r for r in team.leave()["on_leave"] if r["employee"] == member]), 2)

	def test_team_leave_balances_rows_for_every_member(self):
		a = self._member("RowA")
		b = self._member("RowB")
		frappe.set_user(self.mgr_user)
		rows = team.leave(page_length=100)["balances"]
		self.assertEqual({r["employee"] for r in rows}, set(team.team_of(self.mgr_user)))
		row = next(r for r in rows if r["employee"] == a)
		self.assertEqual(sorted(row), ["employee", "name"])  # nothing allocated
		self.assertEqual(sorted(next(r for r in rows if r["employee"] == b)), ["employee", "name"])

	def test_consultant_balances_are_mco_only(self):
		from unittest.mock import patch

		from future.hr.consultant import policy

		group = frappe.db.get_single_value("Future HR Settings", "consultant_payroll_group")
		self.addCleanup(frappe.db.set_single_value, "Future HR Settings", "consultant_payroll_group", group)
		frappe.db.set_single_value("Future HR Settings", "consultant_payroll_group", "Consultant")
		frappe.db.set_single_value("Future Connect Settings", "mco_leave_type", "Monthly Consultant Off")
		clear_settings_cache()
		member = self._member("Cons", custom_payroll_group="Consultant")
		seed._leave_period_and_allocations(member, self.today.year)
		fake = {"available": 2.5, "carry_in": 0, "per_month": 4, "off_days": 1.5}
		frappe.set_user(self.mgr_user)
		with patch.object(policy, "mco_balance", lambda employee, day=None: fake):
			self.assertEqual(team.member(member)["balances"], {"MCO": 2.5})
			row = next(r for r in team.leave(page_length=100)["balances"] if r["employee"] == member)
		self.assertEqual({k: v for k, v in row.items() if k not in ("employee", "name")}, {"MCO": 2.5})

	def test_on_leave_code_from_codes_table(self):
		member = self._member("Coded")
		self._leave_in(member, 1)
		frappe.set_user(self.mgr_user)
		one = next(r for r in team.leave(days=7)["on_leave"] if r["employee"] == member)
		self.assertEqual(one["code"], codes.code_for("Casual Leave", set()))
		self.assertTrue(one["code"])
		self.assertNotEqual(one["code"], "LV")

	def test_team_leave_days_capped_at_90(self):
		member = self._member("Far")
		self._leave_in(member, 89)
		self._leave_in(member, 120)
		frappe.set_user(self.mgr_user)
		rows = [r for r in team.leave(days=100000)["on_leave"] if r["employee"] == member]
		self.assertEqual([r["from_date"] for r in rows], [str(frappe.utils.add_days(self.today, 89))])

	def test_hod_without_employee_read_gets_balances(self):
		user = "team.hod@future.test"
		if not frappe.db.exists("User", user):
			frappe.get_doc(
				{
					"doctype": "User",
					"email": user,
					"first_name": "Hodonly",
					"send_welcome_email": 0,
					"roles": [{"role": "Employee"}],
				}
			).insert(ignore_permissions=True)
		hod = _emp("Hodder", user_id=user)
		dept = _dept("Team Hodperm", hod=hod)
		member = _emp("Hodmember", department=dept)
		seed._leave_period_and_allocations(member, self.today.year)
		frappe.db.set_single_value("Future Connect Settings", "cl_leave_type", "Annual Leave")
		clear_settings_cache()
		frappe.set_user(user)
		self.assertFalse(frappe.has_permission("Employee", "read", member))
		annual = codes.code_for("Annual Leave", set())
		self.assertEqual(team.member(member)["balances"][annual], 30.0)
		row = next(r for r in team.leave(page_length=100)["balances"] if r["employee"] == member)
		self.assertEqual(row[annual], 30.0)
		frappe.set_user("Administrator")
		frappe.delete_doc("User", user, force=True, ignore_permissions=True)
