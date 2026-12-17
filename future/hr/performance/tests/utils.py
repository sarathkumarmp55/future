"""Shared fixtures for the performance tests: own users, employees, departments, cycle, templates."""

from unittest import mock

import frappe
from frappe.tests import IntegrationTestCase

from future.mobile.tests import seed

SETTINGS = "Future HR Settings"
DESIGNATION = "Perftest Counsellor"
CYCLE = "Perftest Cycle"
DOMAIN = "@perftest.test"
# the Future HR Settings values this feature owns (restored after every test)
FIELDS = (
	"performance_enabled",
	"goals_enabled",
	"mrf_enabled",
	"performance_management_role",
	"mrf_requester_role",
	"appraisal_quantitative_weight",
	"appraisal_reminder_days",
	"appraisal_show_appraiser_before_completed",
)
TAT_COLUMNS = ("name", "parentfield", "idx", "designation", "category", "days")

# the client's Academic Counsellor demo: (indicator, weight, self rating, appraiser rating)
DEMO_QUANTITATIVE = (
	("Lead Management & Calling", 15, 4, 3),
	("Student Counselling & Course Guidance", 15, 5, 4),
	("Lead Conversion & Enrolment", 25, 4, 3),
	("Monthly / Quarterly Target Achievement", 20, 4, 4),
	("Follow-up & Pipeline Management", 10, 5, 4),
	("Admission, Fee Collection & Documentation", 10, 4, 4),
	("CRM Updates & Performance Reporting", 5, 3, 4),
)
DEMO_QUALITATIVE = (
	("Communication & Presentation Skills", 20, 5, 4),
	("Active Listening & Understanding Student Needs", 15, 4, 4),
	("Convincing, Negotiation & Objection Handling", 15, 4, 3),
	("Customer-Centric Approach", 15, 5, 4),
	("Relationship Management", 10, 4, 4),
	("Time Management & Professional Discipline", 10, 4, 3),
	("Problem-Solving & Decision-Making", 10, 4, 4),
	("Team Collaboration & Coordination", 5, 5, 4),
)


def demo_rows(rated: bool = True) -> list[dict]:
	rows = []
	for section, table in (("Quantitative", DEMO_QUANTITATIVE), ("Qualitative", DEMO_QUALITATIVE)):
		for indicator, weight, self_rating, appraiser_rating in table:
			row = {"section": section, "indicator": indicator, "weight": weight}
			if rated:
				row.update(self_rating=self_rating, appraiser_rating=appraiser_rating)
			rows.append(row)
	return rows


def private_file(user: str, file_url: str, attached_to: tuple[str, str] | None = None) -> str:
	"""A private File row owned by the user at file_url (no content on disk: the flow checks the row)."""
	doc = frappe.get_doc(
		{
			"doctype": "File",
			"file_name": file_url.rsplit("/", 1)[-1],
			"file_url": file_url,
			"is_private": 1,
			"attached_to_doctype": attached_to and attached_to[0],
			"attached_to_name": attached_to and attached_to[1],
		}
	)
	doc.set_new_name()
	doc.db_insert()
	frappe.db.set_value("File", doc.name, "owner", user, update_modified=False)  # db_insert sets the session user
	return doc.name


class PerformanceTestCase(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		cls._made_designation = not frappe.db.exists("Designation", DESIGNATION)
		if cls._made_designation:
			frappe.get_doc({"doctype": "Designation", "designation_name": DESIGNATION}).insert(
				ignore_permissions=True
			)
		frappe.db.commit()  # so that a rollback inside a test cannot take the fixtures away
		cls.addClassCleanup(cls._final_cleanup)

	@classmethod
	def _final_cleanup(cls):
		frappe.set_user("Administrator")
		frappe.db.rollback()
		if getattr(cls, "_made_designation", False):
			frappe.delete_doc("Designation", DESIGNATION, force=True, ignore_permissions=True)
		frappe.db.commit()

	def setUp(self):
		frappe.set_user("Administrator")
		# every stored value: a settings save (test_management_role_from_settings) rewrites them all
		self._singles_before = frappe.db.sql("select field, value from tabSingles where doctype=%s", SETTINGS)
		self._tat_before = frappe.db.sql(
			f"select {', '.join(TAT_COLUMNS)} from `tabMRF TAT Rule` where parent=%s and parenttype=%s",
			(SETTINGS, SETTINGS),
			as_dict=True,
		)
		# first, so that it runs (and commits) even when setUp or tearDown raises
		self.addCleanup(self._restore_and_commit)
		patcher = mock.patch("future.mobile.push.sender._enqueue")
		patcher.start()
		self.addCleanup(patcher.stop)
		self.users = []
		self.employees = []
		self.departments = []
		self.templates = []
		self.roles = []
		self.work_locations = []
		self.cycle = self._cycle()

	def _restore_and_commit(self):
		"""Put the stored values and the TAT rows back exactly: a field with no row before ends with none."""
		frappe.set_user("Administrator")
		frappe.db.rollback()
		frappe.db.sql("delete from tabSingles where doctype=%s", SETTINGS)
		for field, value in self._singles_before:
			frappe.db.sql(
				"insert into `tabSingles` (doctype, field, value) values (%s, %s, %s)",
				(SETTINGS, field, value),
			)
		frappe.db.delete("MRF TAT Rule", {"parent": SETTINGS, "parenttype": SETTINGS})
		for row in self._tat_before:
			frappe.db.sql(
				f"insert into `tabMRF TAT Rule` ({', '.join(TAT_COLUMNS)}, parent, parenttype) "
				"values (%s, %s, %s, %s, %s, %s, %s, %s)",
				(*[row[c] for c in TAT_COLUMNS], SETTINGS, SETTINGS),
			)
		frappe.clear_document_cache(SETTINGS, SETTINGS)
		frappe.db.commit()

	def tearDown(self):
		frappe.set_user("Administrator")
		names = frappe.get_all(
			"Performance Appraisal", {"employee": ("in", self.employees or [""])}, pluck="name"
		)
		if names:
			frappe.db.delete("Version", {"ref_doctype": "Performance Appraisal", "docname": ("in", names)})
		for name in names:
			frappe.delete_doc("Performance Appraisal", name, force=True, ignore_permissions=True)
		for name in self.templates:
			frappe.delete_doc("Appraisal Scorecard Template", name, force=True, ignore_permissions=True)
		frappe.delete_doc("Appraisal Cycle", self.cycle, force=True, ignore_permissions=True)
		for dept in self.departments:
			frappe.db.set_value("Department", dept, "custom_hod", None, update_modified=False)
		for name in self.employees:
			frappe.delete_doc("Employee", name, force=True, ignore_permissions=True)
		for dept in reversed(self.departments):
			frappe.delete_doc("Department", dept, force=True, ignore_permissions=True)
		if self.users:
			frappe.db.delete("File", {"owner": ("in", self.users)})
		for user in self.users:
			frappe.delete_doc("User", user, force=True, ignore_permissions=True)
		for role in self.roles:
			for name in frappe.get_all("Custom DocPerm", {"role": role}, pluck="name"):
				frappe.delete_doc("Custom DocPerm", name, force=True, ignore_permissions=True)
			frappe.delete_doc("Role", role, force=True, ignore_permissions=True)
		frappe.clear_cache(doctype="Performance Appraisal")
		for name in self.work_locations:
			frappe.delete_doc("Work Location", name, force=True, ignore_permissions=True)

	# fixtures

	def set_settings(self, **values):
		for key, value in values.items():
			frappe.db.set_single_value(SETTINGS, key, value)
		frappe.clear_document_cache(SETTINGS, SETTINGS)

	def _cycle(self):
		if frappe.db.exists("Appraisal Cycle", CYCLE):
			frappe.delete_doc("Appraisal Cycle", CYCLE, force=True, ignore_permissions=True)
		return (
			frappe.get_doc(
				{
					"doctype": "Appraisal Cycle",
					"cycle_name": CYCLE,
					"company": seed.COMPANY,
					"start_date": "2026-01-01",
					"end_date": "2026-12-31",
					"kra_evaluation_method": "Manual Rating",
				}
			)
			.insert(ignore_permissions=True)
			.name
		)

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
				"last_name": "Perftest",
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

	def _dept(self, name, hod=None, parent="All Departments"):
		doc = frappe.get_doc(
			{
				"doctype": "Department",
				"department_name": f"Perftest {name}",
				"company": seed.COMPANY,
				"parent_department": parent,
				"custom_hod": hod,
				"is_group": 1,
			}
		)
		doc.insert(ignore_permissions=True)
		self.departments.append(doc.name)
		return doc.name

	def _template(self, name, rows=None, designations=(DESIGNATION,), enabled=1):
		doc = frappe.get_doc(
			{
				"doctype": "Appraisal Scorecard Template",
				"template_name": f"Perftest {name}",
				"enabled": enabled,
				"designations": [{"designation": d} for d in designations],
				"rows": rows if rows is not None else demo_rows(rated=False),
			}
		)
		self.templates.append(doc.template_name)
		doc.insert(ignore_permissions=True)
		return doc

	def _appraisal(self, employee, rows=None, **fields):
		doc = frappe.get_doc(
			{
				"doctype": "Performance Appraisal",
				"employee": employee,
				"appraisal_cycle": self.cycle,
				"rows": rows if rows is not None else demo_rows(rated=False),
				**fields,
			}
		)
		doc.flags.from_flow = True
		doc.insert(ignore_permissions=True)
		return doc

	def _org(self):
		"""Staff reporting to an RM, in a sub-department of an HOD's department; HR and management users."""
		self.hr_user = self._user("Hruser", ("HR User",))
		self.mgmt_user = self._user("Mgmt", ("Management",))
		self.rm_user = self._user("Rm")
		self.hod_user = self._user("Hod")
		self.emp_user = self._user("Staff")
		self.other_user = self._user("Other")
		self.rm_emp = self._emp("Rm", self.rm_user)
		self.hod_emp = self._emp("Hod", self.hod_user)
		self.parent_dept = self._dept("Parent", hod=self.hod_emp)
		self.child_dept = self._dept("Child", parent=self.parent_dept)
		self.other_dept = self._dept("Elsewhere")
		frappe.db.set_value("Employee", self.hod_emp, "department", self.parent_dept)
		self.emp = self._emp("Staff", self.emp_user, reports_to=self.rm_emp, department=self.child_dept)
		self.other_emp = self._emp("Other", self.other_user, department=self.other_dept)
