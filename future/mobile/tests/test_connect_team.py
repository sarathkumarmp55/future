import frappe
from frappe.tests import IntegrationTestCase

from future.mobile.connect import team
from future.mobile.connect.context import clear_settings_cache
from future.mobile.tests import seed

HR_MGR_USER = "team.hrmanager@future.test"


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


class TestConnectTeam(seed.RestoreConnectSettings, IntegrationTestCase):
	DELETE_NEW_EMPLOYEES = True

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = seed.run()

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		for name in frappe.get_all(
			"Department", {"department_name": ("like", "Team %")}, order_by="lft desc", pluck="name"
		):
			frappe.delete_doc("Department", name, force=True, ignore_permissions=True)
		frappe.delete_doc("User", HR_MGR_USER, force=True, ignore_permissions=True)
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
		x = _emp("Appr", leave_approver=self.seed["hr_user"])
		self.assertIn(x, team.team_of(self.seed["hr_user"]))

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
