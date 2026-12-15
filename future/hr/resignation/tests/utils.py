"""Shared fixtures for the resignation flow tests: own users, employees, departments, resignations."""

from unittest import mock

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, today

from future.mobile.tests import seed

SETTINGS = "Future HR Settings"
DESIGNATION = "Rsg Flow Lecturer"
DOMAIN = "@rsgflow.test"


class ResignationTestCase(IntegrationTestCase):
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
		if not frappe.db.exists("Designation", DESIGNATION):
			frappe.get_doc({"doctype": "Designation", "designation_name": DESIGNATION}).insert(
				ignore_permissions=True
			)

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		cls._restore_settings()
		frappe.delete_doc("Designation", DESIGNATION, force=True, ignore_permissions=True)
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
		self._patch_outside_world()
		self.users = []
		self.employees = []
		self.departments = []
		settings = frappe.get_single(SETTINGS)
		settings.resignation_notice_days_default = 30
		settings.resignation_notice_days_hod = 90
		settings.set("resignation_notice_rules", [])
		settings.save(ignore_permissions=True)

	def _patch_outside_world(self):
		"""No real push, and no notification to the site's own HR users: HR means the test's."""
		from future.hr.resignation import notify

		real = notify.hr_users
		patches = [
			mock.patch("future.mobile.push.sender._enqueue"),
			mock.patch.object(
				notify,
				"hr_users",
				lambda managers_only=False: [u for u in real(managers_only) if u.endswith(DOMAIN)],
			),
		]
		for p in patches:
			p.start()
			self.addCleanup(p.stop)

	def tearDown(self):
		frappe.set_user("Administrator")
		self._restore_settings()
		names = frappe.get_all("Resignation", {"employee": ("in", self.employees)}, pluck="name")
		self._remove_exit_records(names)
		if names:
			frappe.db.delete("PWA Notification", {"reference_document_name": ("in", names)})
			frappe.db.delete("Comment", {"reference_doctype": "Resignation", "reference_name": ("in", names)})
			frappe.db.delete("Version", {"ref_doctype": "Resignation", "docname": ("in", names)})
		for name in names:
			frappe.delete_doc("Resignation", name, force=True, ignore_permissions=True)
		for dept in self.departments:
			frappe.db.set_value("Department", dept, "custom_hod", None, update_modified=False)
		for name in self.employees:
			frappe.delete_doc("Employee", name, force=True, ignore_permissions=True)
		for dept in reversed(self.departments):
			frappe.delete_doc("Department", dept, force=True, ignore_permissions=True)
		for user in self.users:
			frappe.delete_doc("User", user, force=True, ignore_permissions=True)

	def _remove_exit_records(self, names):
		"""The separations (with their tasks), exit interviews and statements the flow made."""
		for name in names:
			frappe.db.set_value(
				"Resignation",
				name,
				{"employee_separation": None, "exit_interview": None, "full_and_final_statement": None},
			)
		for dt in ("Full and Final Statement", "Exit Interview", "Employee Separation"):
			for doc in frappe.get_all(dt, {"employee": ("in", self.employees)}, ["name", "docstatus"]):
				if doc.docstatus == 1:
					frappe.get_doc(dt, doc.name).cancel()
				if dt == "Employee Separation":
					project = frappe.db.get_value(dt, doc.name, "project")
					for task in frappe.get_all("Task", {"project": project}, pluck="name") if project else []:
						frappe.db.delete("ToDo", {"reference_type": "Task", "reference_name": task})
						frappe.delete_doc("Task", task, force=True, ignore_permissions=True)
				frappe.delete_doc(dt, doc.name, force=True, ignore_permissions=True)

	# fixtures

	def _user(self, first, roles=("Employee",)):
		email = f"{first.lower()}{DOMAIN}"
		frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": first,
				"enabled": 1,
				"send_welcome_email": 0,
				"roles": [{"role": r} for r in roles],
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
				"last_name": "Flow",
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

	def _dept(self, name, hod=None):
		doc = frappe.get_doc(
			{
				"doctype": "Department",
				"department_name": f"Rsgflow {name}",
				"company": seed.COMPANY,
				"parent_department": "All Departments",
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

	def _org(self):
		"""An employee with an RM and an HOD, each with a user, plus an HR manager and an HR user; no resignation."""
		self.hr_manager = self._user("Hrmgr", ("HR Manager",))
		self.hr_user = self._user("Hruser", ("HR User",))
		self.rm_user = self._user("Rm")
		self.hod_user = self._user("Hod")
		self.emp_user = self._user("Staff")
		self.rm_emp = self._emp("Rm", self.rm_user)
		self.hod_emp = self._emp("Hod", self.hod_user)
		dept = self._dept("Chain", hod=self.hod_emp)
		self.emp = self._emp("Staff", self.emp_user, reports_to=self.rm_emp, department=dept)

	def _chain(self):
		"""_org plus the employee's resignation."""
		self._org()
		return self._resignation(self.emp)

	def _notes(self, user, name):
		return frappe.get_all(
			"PWA Notification",
			{"to_user": user, "reference_document_name": name},
			pluck="message",
		)
