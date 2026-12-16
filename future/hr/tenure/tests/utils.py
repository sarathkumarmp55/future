"""Shared fixtures for the tenure review tests: own users, employees, departments, reviews."""

from unittest import mock

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import today

from future.mobile.tests import seed

SETTINGS = "Future HR Settings"
DESIGNATION = "Tenure Test Lecturer"
DOMAIN = "@tenuretest.test"
TYPES = ("Employee", "Faculty", "Trainee", "Director")
TABLES = ("probation_employment_types", "trainee_employment_types")
FIELDS = ("probation_months", "trainee_default_months", "tenure_")
# the two values a leaking run leaves behind
LEAKABLE = ("tenure_enabled", "tenure_start_from")


class TenureTestCase(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		# registered first among ours so it runs before IntegrationTestCase's rollback cleanup, and
		# commits: the daily job commits mid-test, so a plain rollback cannot undo what a class leaves
		cls.addClassCleanup(cls._final_cleanup)
		cls._singles_before = frappe.db.sql(
			"select field, value from tabSingles where doctype=%s and (field like 'tenure%%' or field in "
			"('probation_months','trainee_default_months','contract_review_lead_days'))",
			SETTINGS,
		)
		cls._rows_before = frappe.db.sql(
			"select name, parentfield, idx, employment_type from `tabTenure Employment Type` "
			"where parent=%s and parenttype=%s",
			(SETTINGS, SETTINGS),
			as_dict=True,
		)
		# a clean start: a value leaked by an earlier broken run is not a "before" worth restoring
		cls._singles_before = [r for r in cls._singles_before if r[0] not in LEAKABLE]
		frappe.db.sql("delete from tabSingles where doctype=%s and field in %s", (SETTINGS, LEAKABLE))
		frappe.db.commit()
		frappe.clear_document_cache(SETTINGS, SETTINGS)
		cls._made_types = []
		for name in TYPES:
			if not frappe.db.exists("Employment Type", name):
				frappe.get_doc({"doctype": "Employment Type", "employee_type_name": name}).insert(
					ignore_permissions=True
				)
				cls._made_types.append(name)
		cls._made_designation = not frappe.db.exists("Designation", DESIGNATION)
		if cls._made_designation:
			frappe.get_doc({"doctype": "Designation", "designation_name": DESIGNATION}).insert(
				ignore_permissions=True
			)
		frappe.db.commit()  # so that a rollback inside a test cannot take the fixtures away

	@classmethod
	def _final_cleanup(cls):
		"""Class cleanup (runs even when setUpClass or tearDownClass raised) and commits."""
		frappe.set_user("Administrator")
		frappe.db.rollback()
		cls._restore_settings()
		if getattr(cls, "_made_designation", False):
			frappe.delete_doc("Designation", DESIGNATION, force=True, ignore_permissions=True)
		for name in getattr(cls, "_made_types", []):
			frappe.delete_doc("Employment Type", name, force=True, ignore_permissions=True)
		frappe.db.commit()

	@classmethod
	def _restore_settings(cls):
		"""Put the stored values and the type rows back exactly: a field with no row before ends with none."""
		frappe.db.sql(
			"delete from tabSingles where doctype=%s and (field like 'tenure%%' or field in "
			"('probation_months','trainee_default_months','contract_review_lead_days'))",
			SETTINGS,
		)
		for field, value in cls._singles_before:
			frappe.db.sql(
				"insert into `tabSingles` (doctype, field, value) values (%s, %s, %s)",
				(SETTINGS, field, value),
			)
		frappe.db.delete("Tenure Employment Type", {"parent": SETTINGS, "parenttype": SETTINGS})
		for row in cls._rows_before:
			frappe.db.sql(
				"insert into `tabTenure Employment Type` (name, parent, parenttype, parentfield, idx, "
				"employment_type) values (%s, %s, %s, %s, %s, %s)",
				(row.name, SETTINGS, SETTINGS, row.parentfield, row.idx, row.employment_type),
			)
		frappe.clear_document_cache(SETTINGS, SETTINGS)

	def setUp(self):
		frappe.set_user("Administrator")
		# first, so that it runs (and commits) even when setUp or tearDown raises
		self.addCleanup(self._restore_and_commit)
		self._patch_outside_world()
		self.users = []
		self.employees = []
		self.departments = []
		self.set_types(["Employee", "Faculty"], ["Trainee"], probation_months=6, trainee_default_months="6")

	def set_types(self, probation, trainee, **values):
		settings = frappe.get_single(SETTINGS)
		settings.set("probation_employment_types", [{"employment_type": t} for t in probation])
		settings.set("trainee_employment_types", [{"employment_type": t} for t in trainee])
		for key, value in values.items():
			settings.set(key, value)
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

	def _restore_and_commit(self):
		frappe.set_user("Administrator")
		self._restore_settings()
		frappe.db.commit()

	def tearDown(self):
		frappe.set_user("Administrator")
		names = frappe.get_all("Tenure Review", {"employee": ("in", self.employees)}, pluck="name")
		if names:
			frappe.db.delete("PWA Notification", {"reference_document_name": ("in", names)})
			frappe.db.delete(
				"Comment", {"reference_doctype": "Tenure Review", "reference_name": ("in", names)}
			)
			frappe.db.delete("Version", {"ref_doctype": "Tenure Review", "docname": ("in", names)})
		for name in names:
			frappe.delete_doc("Tenure Review", name, force=True, ignore_permissions=True)
		for dept in self.departments:
			frappe.db.set_value("Department", dept, "custom_hod", None, update_modified=False)
		for name in self.employees:
			frappe.delete_doc("Employee", name, force=True, ignore_permissions=True)
		for dept in reversed(self.departments):
			frappe.delete_doc("Department", dept, force=True, ignore_permissions=True)
		for user in self.users:
			frappe.delete_doc("User", user, force=True, ignore_permissions=True)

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
				"last_name": "Tenure",
				"gender": "Male",
				"date_of_birth": "1990-01-01",
				"date_of_joining": "2020-01-01",
				"company": seed.COMPANY,
				"designation": DESIGNATION,
				"status": "Active",
				"employment_type": "Employee",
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
				"department_name": f"Tenuretest {name}",
				"company": seed.COMPANY,
				"parent_department": "All Departments",
				"custom_hod": hod,
				"is_group": 1,
			}
		)
		doc.insert(ignore_permissions=True)
		self.departments.append(doc.name)
		return doc.name

	def _review(self, employee, review_type="Probation", **fields):
		doc = frappe.get_doc(
			{
				"doctype": "Tenure Review",
				"employee": employee,
				"review_type": review_type,
				"milestone_date": today(),
				**fields,
			}
		)
		doc.flags.from_flow = True
		doc.insert(ignore_permissions=True)
		return doc

	def _org(self):
		"""An employee with an RM and an HOD (each with a user), plus an HR manager and an HR user."""
		self.hr_manager = self._user("Hrmgr", ("HR Manager",))
		self.hr_user = self._user("Hruser", ("HR User",))
		self.rm_user = self._user("Rm")
		self.hod_user = self._user("Hod")
		self.emp_user = self._user("Staff")
		self.rm_emp = self._emp("Rm", self.rm_user)
		self.hod_emp = self._emp("Hod", self.hod_user)
		dept = self._dept("Chain", hod=self.hod_emp)
		self.emp = self._emp("Staff", self.emp_user, reports_to=self.rm_emp, department=dept)
