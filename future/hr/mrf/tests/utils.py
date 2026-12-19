"""Shared fixtures for the MRF tests: the performance fixtures (users, employees, departments, settings
restored after every test) plus designations with a JD, a work location and TAT rules."""

import frappe

from future.hr.mrf import flow
from future.hr.performance.tests.utils import SETTINGS, PerformanceTestCase

MANAGER = "Mrftest Manager"
EXECUTIVE = "Mrftest Executive"
JD = "<p>Leads the admissions team.</p>"
LOCATION = "Mrftest Campus"
REQUESTER_ROLE = "MRF Requester"


class MrfTestCase(PerformanceTestCase):
	def setUp(self):
		super().setUp()
		self._org()
		self.hr_manager = self._user("Hrmgr", ("HR Manager",))
		self.requester_user = self._user("Requester", ("Employee", REQUESTER_ROLE))
		self.requester_emp = self._emp("Requester", self.requester_user, department=self.other_dept)
		self.mgmt_emp = self._emp("Mgmt", self.mgmt_user, department=self.other_dept)
		for name, description in ((MANAGER, JD), (EXECUTIVE, "")):
			if not frappe.db.exists("Designation", name):
				frappe.get_doc(
					{"doctype": "Designation", "designation_name": name, "description": description}
				).insert(ignore_permissions=True)
		if not frappe.db.exists("Work Location", LOCATION):
			frappe.get_doc({"doctype": "Work Location", "location": LOCATION}).insert(ignore_permissions=True)
		self.set_tat([(MANAGER, "Managerial", 90), (None, "Executive", 30), (None, "Associate Manager", 30)])
		self.set_settings(mrf_enabled=1, mrf_requester_role=REQUESTER_ROLE)

	def tearDown(self):
		frappe.set_user("Administrator")
		names = frappe.get_all(
			"Job Requisition", {"requested_by": ("in", self.employees or [""])}, pluck="name"
		)
		if names:
			frappe.db.delete("PWA Notification", {"reference_document_name": ("in", names)})
			frappe.db.delete(
				"Comment", {"reference_doctype": "Job Requisition", "reference_name": ("in", names)}
			)
			frappe.db.delete("DocShare", {"share_doctype": "Job Requisition", "share_name": ("in", names)})
		for name in names:
			frappe.delete_doc("Job Requisition", name, force=True, ignore_permissions=True)
		super().tearDown()

	def set_tat(self, rows):
		"""Replace the TAT table (written directly, as the after_migrate seeding does)."""
		frappe.db.delete("MRF TAT Rule", {"parent": SETTINGS, "parenttype": SETTINGS})
		for idx, (designation, category, days) in enumerate(rows, 1):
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

	def values(self, **overrides):
		return {
			"department": self.child_dept,
			"designation": MANAGER,
			"custom_work_location": LOCATION,
			"custom_mrf_type": "New Position",
			"no_of_positions": 2,
			"reason_for_requesting": "Admissions season",
			"custom_expected_joining": "2027-02-01",
			"custom_remarks": "Kochi preferred",
			**overrides,
		}

	def raise_mrf(self, user=None, **overrides):
		"""An MRF raised through the flow by `user` (the HOD by default)."""
		frappe.set_user(user or self.hod_user)
		try:
			return flow.create(self.values(**overrides))
		finally:
			frappe.set_user("Administrator")

	def as_user(self, user, fn, *args):
		frappe.set_user(user)
		try:
			return fn(*args)
		finally:
			frappe.set_user("Administrator")

	def notified(self, user, subject, name):
		return frappe.db.count(
			"PWA Notification",
			{
				"to_user": user,
				"message": subject,
				"reference_document_type": "Job Requisition",
				"reference_document_name": name,
			},
		)
