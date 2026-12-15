from datetime import date

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, today

from future.hr.resignation import policy
from future.mobile.tests import seed

SETTINGS = "Future HR Settings"
DESIGNATION = "Rsg Test Lecturer"
OTHER_DESIGNATION = "Rsg Test Counsellor"
DOMAIN = "@rsg.test"


class TestResignationPolicy(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		settings = frappe.get_single(SETTINGS)
		cls._singles_before = frappe.db.sql(
			"select field, value from tabSingles where doctype=%s and field like 'resignation%%'", SETTINGS
		)
		cls._rules_before = [
			{"designation": r.designation, "notice_days": r.notice_days}
			for r in settings.resignation_notice_rules
		]
		for name in (DESIGNATION, OTHER_DESIGNATION):
			if not frappe.db.exists("Designation", name):
				frappe.get_doc({"doctype": "Designation", "designation_name": name}).insert(
					ignore_permissions=True
				)

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		cls._restore_settings()
		for name in (DESIGNATION, OTHER_DESIGNATION):
			frappe.delete_doc("Designation", name, force=True, ignore_permissions=True)
		super().tearDownClass()

	@classmethod
	def _restore_settings(cls):
		settings = frappe.get_single(SETTINGS)
		settings.set("resignation_notice_rules", [])
		for row in cls._rules_before:
			settings.append("resignation_notice_rules", row)
		settings.save(ignore_permissions=True)
		# put the stored values back exactly: a field with no row before ends with no row
		frappe.db.delete("Singles", {"doctype": SETTINGS, "field": ("like", "resignation%")})
		for field, value in cls._singles_before:
			frappe.db.sql(
				"insert into `tabSingles` (doctype, field, value) values (%s, %s, %s)",
				(SETTINGS, field, value),
			)
		frappe.clear_document_cache(SETTINGS, SETTINGS)

	def setUp(self):
		frappe.set_user("Administrator")
		self.users = []
		self.employees = []
		self.departments = []
		self.resignations = []
		settings = frappe.get_single(SETTINGS)
		settings.resignation_notice_days_default = 30
		settings.resignation_notice_days_hod = 90
		settings.set("resignation_notice_rules", [])
		settings.save(ignore_permissions=True)

	def tearDown(self):
		frappe.set_user("Administrator")
		self._restore_settings()
		for name in frappe.get_all("Resignation", {"employee": ("in", self.employees)}, pluck="name"):
			frappe.delete_doc("Resignation", name, force=True, ignore_permissions=True)
		for dept in self.departments:
			frappe.db.set_value("Department", dept, "custom_hod", None, update_modified=False)
		for name in self.employees:
			frappe.delete_doc("Employee", name, force=True, ignore_permissions=True)
		for dept in reversed(self.departments):
			frappe.delete_doc("Department", dept, force=True, ignore_permissions=True)
		for user in self.users:
			frappe.delete_doc("User", user, force=True, ignore_permissions=True)

	# fixtures

	def _user(self, first, enabled=1):
		email = f"{first.lower()}{DOMAIN}"
		frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": first,
				"enabled": enabled,
				"send_welcome_email": 0,
				"roles": [{"role": "Employee"}],
			}
		).insert(ignore_permissions=True)
		self.users.append(email)
		return email

	def _emp(self, first, user=None, **fields):
		doc = frappe.get_doc(
			{
				"doctype": "Employee",
				"custom_payroll_group": "Staff",
				"first_name": first,
				"last_name": "Rsg",
				"gender": "Male",
				"date_of_birth": "1990-01-01",
				"date_of_joining": "2020-01-01",
				"company": seed.COMPANY,
				"designation": DESIGNATION,
				"status": "Active",
				"user_id": user,
				**fields,
			}
		)
		doc.insert(ignore_permissions=True)
		self.employees.append(doc.name)
		return doc.name

	def _dept(self, name, parent=None, hod=None):
		doc = frappe.get_doc(
			{
				"doctype": "Department",
				"department_name": f"Rsg {name}",
				"company": seed.COMPANY,
				"parent_department": parent or "All Departments",
				"custom_hod": hod,
				"is_group": 1,
			}
		)
		doc.insert(ignore_permissions=True)
		self.departments.append(doc.name)
		return doc.name

	def _resignation(self, employee, **fields):
		doc = frappe.get_doc(
			{
				"doctype": "Resignation",
				"employee": employee,
				"resignation_date": today(),
				"proposed_lwd": add_days(today(), 30),
				"reason": "Personal reasons",
				**fields,
			}
		)
		doc.insert(ignore_permissions=True)
		return doc

	# notice rules

	def test_default_notice_is_30(self):
		self.assertEqual(policy.notice_days_for(self._emp("Plain")), 30)

	def test_hod_notice_is_90(self):
		emp = self._emp("Head")
		self._dept("Hod Notice", hod=emp)
		self.assertTrue(policy.is_hod(emp))
		self.assertEqual(policy.notice_days_for(emp), 90)

	def test_designation_rule_overrides_default(self):
		settings = frappe.get_single(SETTINGS)
		settings.append("resignation_notice_rules", {"designation": OTHER_DESIGNATION, "notice_days": 45})
		settings.save(ignore_permissions=True)
		other = self._emp("Other", designation=OTHER_DESIGNATION)
		self.assertEqual(policy.notice_days_for(other), 45)
		self.assertEqual(policy.notice_days_for(self._emp("Plain")), 30)

	def test_settings_change_is_respected(self):
		settings = frappe.get_single(SETTINGS)
		settings.resignation_notice_days_default = 60
		settings.save(ignore_permissions=True)
		self.assertEqual(policy.notice_days_for(self._emp("Plain")), 60)

	def test_defaults_hold_before_settings_saved(self):
		fields = ("resignation_notice_days_default", "resignation_notice_days_hod")
		frappe.db.delete(
			"Singles",
			{"doctype": SETTINGS, "field": ("in", fields + ("resignation_clearance_days_before_lwd",))},
		)
		frappe.clear_document_cache(SETTINGS, SETTINGS)
		self.assertEqual(policy.notice_days_for(self._emp("Plain")), 30)
		head = self._emp("Head")
		self._dept("Hod Default", hod=head)
		self.assertEqual(policy.notice_days_for(head), 90)
		self.assertEqual(policy.settings().resignation_clearance_days_before_lwd, 7)

	def test_calc_lwd(self):
		self.assertEqual(policy.calc_lwd("2026-12-15", 30), date(2027, 1, 14))

	def test_notice_from_lwd_roundtrip(self):
		lwd = policy.calc_lwd("2026-12-15", 45)
		self.assertEqual(policy.notice_from_lwd("2026-12-15", lwd), 45)

	# recommenders

	def test_recommenders_rm_and_hod(self):
		rm_user, hod_user = self._user("Rm"), self._user("Hod")
		rm, hod = self._emp("Rm", rm_user), self._emp("Hod", hod_user)
		dept = self._dept("Rm Hod", hod=hod)
		emp = self._emp("Staff", reports_to=rm, department=dept)
		self.assertEqual(policy.recommenders(emp), (rm_user, hod_user, []))

	def test_hod_same_as_rm_skips_hod(self):
		rm_user = self._user("Both")
		rm = self._emp("Both", rm_user)
		dept = self._dept("Same", hod=rm)
		emp = self._emp("Staff", reports_to=rm, department=dept)
		got_rm, got_hod, reasons = policy.recommenders(emp)
		self.assertEqual((got_rm, got_hod), (rm_user, None))
		self.assertEqual(reasons, ["HOD is the same as the reporting manager"])

	def test_hod_from_parent_department(self):
		hod_user = self._user("Parent")
		hod = self._emp("Parent", hod_user)
		parent = self._dept("Parent", hod=hod)
		child = self._dept("Child", parent=parent)
		emp = self._emp("Staff", department=child)
		self.assertEqual(policy.recommenders(emp)[1], hod_user)

	def test_hod_resigning_skips_self(self):
		hod_user = self._user("Self")
		hod = self._emp("Self", hod_user)
		dept = self._dept("Self", hod=hod)
		frappe.db.set_value("Employee", hod, "department", dept)
		self.assertEqual(frappe.db.get_value("Department", dept, "custom_hod"), hod)
		_, got_hod, reasons = policy.recommenders(hod)
		self.assertIsNone(got_hod)
		self.assertIn("Employee is their own HOD", reasons)

	def test_rm_without_user_skipped(self):
		rm = self._emp("Nouser")
		emp = self._emp("Staff", reports_to=rm)
		got_rm, _, reasons = policy.recommenders(emp)
		self.assertIsNone(got_rm)
		self.assertIn("Reporting manager has no user account", reasons)

	def test_disabled_rm_user_skipped(self):
		rm_user = self._user("Disabledrm")
		rm = self._emp("Disabledrm", rm_user)
		# the Employee enables its user on insert, so disable it afterwards
		frappe.db.set_value("User", rm_user, "enabled", 0)
		emp = self._emp("Staff", reports_to=rm)
		got_rm, _, reasons = policy.recommenders(emp)
		self.assertIsNone(got_rm)
		self.assertIn("Reporting manager has no user account", reasons)

	def test_left_hod_skipped(self):
		hod_user = self._user("Lefthod")
		hod = self._emp("Lefthod", hod_user)
		dept = self._dept("Left Hod", hod=hod)
		frappe.db.set_value("Employee", hod, "status", "Left")
		emp = self._emp("Staff", department=dept)
		_, got_hod, reasons = policy.recommenders(emp)
		self.assertIsNone(got_hod)
		self.assertIn("HOD is not active", reasons)

	def test_left_rm_skipped(self):
		rm = self._emp("Leftrm", self._user("Leftrm"))
		frappe.db.set_value("Employee", rm, "status", "Left")
		emp = self._emp("Staff", reports_to=rm)
		got_rm, _, reasons = policy.recommenders(emp)
		self.assertIsNone(got_rm)
		self.assertIn("Reporting manager is not active", reasons)

	def test_no_hod_for_department_skipped(self):
		dept = self._dept("Nohod")
		emp = self._emp("Staff", department=dept)
		self.assertIn("No HOD set for the department", policy.recommenders(emp)[2])

	# open resignation and validation

	def test_duplicate_open_refused(self):
		emp = self._emp("Dup")
		first = self._resignation(emp)
		self.assertEqual(policy.open_resignation(emp), first.name)
		with self.assertRaises(frappe.ValidationError):
			self._resignation(emp)

	def test_rejected_or_relieved_not_open(self):
		emp = self._emp("Closed")
		doc = self._resignation(emp)
		for status in ("Rejected", "Relieved"):
			frappe.db.set_value("Resignation", doc.name, "status", status)
			self.assertIsNone(policy.open_resignation(emp))
		frappe.db.set_value("Resignation", doc.name, "status", "Notice Period")
		self.assertEqual(policy.open_resignation(emp), doc.name)

	def test_proposed_lwd_before_resignation_refused(self):
		emp = self._emp("Early")
		with self.assertRaises(frappe.ValidationError):
			self._resignation(emp, proposed_lwd=add_days(today(), -1))

	def test_future_resignation_date_refused(self):
		emp = self._emp("Future")
		with self.assertRaises(frappe.ValidationError):
			self._resignation(emp, resignation_date=add_days(today(), 1), proposed_lwd=add_days(today(), 40))

	def test_insert_sets_recommenders_and_skips(self):
		rm_user = self._user("Rmins")
		rm = self._emp("Rmins", rm_user)
		emp = self._emp("Staff", reports_to=rm)
		doc = self._resignation(emp)
		self.assertEqual(doc.rm_user, rm_user)
		self.assertEqual(doc.rm_recommendation, "Pending")
		self.assertIsNone(doc.hod_user)
		self.assertEqual(doc.hod_recommendation, "Skipped")

	def test_skip_reason_written_on_timeline(self):
		rm = self._emp("Nouser")
		emp = self._emp("Staff", reports_to=rm)
		doc = self._resignation(emp)
		self.assertTrue(
			frappe.db.exists(
				"Comment",
				{
					"reference_doctype": "Resignation",
					"reference_name": doc.name,
					"comment_type": "Info",
					"content": ("like", "%Reporting manager has no user account%"),
				},
			)
		)

	def test_employee_cannot_read_recommendation_fields(self):
		user = self._user("Plainview")
		emp = self._emp("Plainview", user)
		doc = self._resignation(emp, rm_remark="private", hod_remark="private")
		frappe.set_user(user)
		try:
			seen = frappe.get_doc("Resignation", doc.name)
			seen.apply_fieldlevel_read_permissions()
			data = seen.as_dict()
			self.assertIn("reason", data)
			for field in ("rm_remark", "hod_remark", "rm_recommendation", "hod_recommendation", "rm_user"):
				self.assertIsNone(data.get(field))
		finally:
			frappe.set_user("Administrator")
