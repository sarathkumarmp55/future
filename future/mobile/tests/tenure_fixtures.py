"""Real responses of the approvals endpoints for tenure reviews, as JSON fixtures for the Flutter app:

    bench --site futuretest.local execute future.mobile.tests.tenure_fixtures.dump \\
        --kwargs "{'out_dir': '<dir>'}"

Writes approvals.list.tenure.json (the reporting manager's queue), approvals.get.tenure.probation.json (the
reporting manager's view of a probation review), approvals.get.tenure.contract.hod.json (the HOD's view of a
contract review, with the reporting manager's recommendation) and approvals.counts.tenure.json. It makes its
own throwaway users, employees and reviews, calls the real endpoints as the reporting manager and the HOD,
then deletes everything it made and puts Future HR Settings back. Test sites only."""

import os
from contextlib import ExitStack
from unittest import mock

import frappe
from frappe.utils import add_days, add_months, today

from future.hr.resignation import notify as resignation_notify
from future.hr.tenure import daily
from future.mobile.api.v1 import approvals
from future.mobile.tests import seed

SETTINGS = "Future HR Settings"
DOMAIN = "@tnrfixture.test"
DESIGNATION = "Tnr Fixture Lecturer"
EMPLOYMENT_TYPES = ("Employee", "Contract", "Trainee")


class _World:
	"""What the dump makes, so that it can be taken away again."""

	def __init__(self):
		self.users, self.employees, self.departments, self.types = [], [], [], []

	def user(self, first, roles=("Employee",)):
		email = f"{first.lower()}{DOMAIN}"
		frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": first,
				"last_name": "Fixture",
				"enabled": 1,
				"send_welcome_email": 0,
				"roles": [{"role": r} for r in roles],
			}
		).insert(ignore_permissions=True)
		self.users.append(email)
		return email

	def employee(self, first, user=None, **fields):
		doc = frappe.get_doc(
			{
				"doctype": "Employee",
				"custom_payroll_group": "Staff",
				"first_name": first,
				"last_name": "Fixture",
				"gender": "Female",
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

	def department(self, hod):
		doc = frappe.get_doc(
			{
				"doctype": "Department",
				"department_name": "Tnrfixture Dept",
				"company": seed.COMPANY,
				"parent_department": "All Departments",
				"custom_hod": hod,
				"is_group": 1,
			}
		)
		doc.insert(ignore_permissions=True)
		self.departments.append(doc.name)
		return doc.name


def dump(out_dir: str) -> list[str]:
	if not seed.seed_allowed():
		frappe.throw("The tenure fixtures can only be made on a test site.", frappe.PermissionError)
	seed.run()
	os.makedirs(out_dir, exist_ok=True)
	world = _World()
	before = _settings_before()
	written = {}
	with ExitStack() as stack:
		# no real push, and no notification to the site's own HR users: HR means this dump's
		real = resignation_notify.hr_users
		stack.enter_context(mock.patch("future.mobile.push.sender._enqueue"))
		stack.enter_context(
			mock.patch.object(
				resignation_notify,
				"hr_users",
				lambda managers_only=False: [u for u in real(managers_only) if u.endswith(DOMAIN)],
			)
		)
		try:
			frappe.set_user("Administrator")
			written = _build(world)
		finally:
			frappe.set_user("Administrator")
			try:
				_remove(world)
			finally:
				_restore_settings(before)
				frappe.db.commit()
	paths = []
	for key, value in written.items():
		path = os.path.join(out_dir, f"{key}.json")
		with open(path, "w") as f:
			f.write(frappe.as_json(value, indent=2))
			f.write("\n")
		paths.append(path)
	return paths


def _build(world: _World) -> dict:
	if not frappe.db.exists("Designation", DESIGNATION):
		frappe.get_doc({"doctype": "Designation", "designation_name": DESIGNATION}).insert(
			ignore_permissions=True
		)
	for name in EMPLOYMENT_TYPES:
		if not frappe.db.exists("Employment Type", name):
			frappe.get_doc({"doctype": "Employment Type", "employee_type_name": name}).insert(
				ignore_permissions=True
			)
			world.types.append(name)
	world.user("Hrmanager", ("HR Manager",))
	rm_user, hod_user = world.user("Manager"), world.user("Head")
	rm = world.employee("Manager", rm_user)
	hod = world.employee("Head", hod_user)
	dept = world.department(hod)
	frappe.db.set_single_value(SETTINGS, "tenure_enabled", 1)
	frappe.clear_document_cache(SETTINGS, SETTINGS)

	def staff(first, joined, **fields):
		user = world.user(first)
		return world.employee(first, user, reports_to=rm, department=dept, date_of_joining=joined, **fields)

	# a probation review due in five days, a trainee review due in ten, a contract review due in twenty
	probation = staff("Probation", add_days(add_months(today(), -6), 5))
	trainee = staff("Trainee", add_days(add_months(today(), -6), 10), employment_type="Trainee")
	contract = staff("Contract", "2025-02-01", employment_type="Contract")
	reviews = {
		"probation": daily.create_review(probation, "Probation", add_days(today(), 5)),
		"trainee": daily.create_review(trainee, "Trainee", add_days(today(), 10)),
		"contract": daily.create_review(contract, "Contract", add_days(today(), 20)),
	}

	written = {}
	frappe.set_user(rm_user)
	written["approvals.counts.tenure"] = approvals.counts()
	written["approvals.list.tenure"] = approvals.list("tenure")
	written["approvals.get.tenure.probation"] = approvals.get("tenure", reviews["probation"])
	# the reporting manager's answer on the contract review, then the HOD's turn
	approvals.act(
		"tenure", reviews["contract"], "reject", reason="The project funding ends with the contract."
	)
	frappe.set_user(hod_user)
	written["approvals.get.tenure.contract.hod"] = approvals.get("tenure", reviews["contract"])
	return written


# settings


def _settings_before() -> list:
	return frappe.db.sql(
		"select field, value from tabSingles where doctype=%s and field like 'tenure%%'", SETTINGS
	)


def _restore_settings(before: list) -> None:
	"""The stored values exactly as they were: a field with no row before ends with no row."""
	frappe.db.delete("Singles", {"doctype": SETTINGS, "field": ("like", "tenure%")})
	for field, value in before:
		frappe.db.sql(
			"insert into `tabSingles` (doctype, field, value) values (%s, %s, %s)", (SETTINGS, field, value)
		)
	frappe.clear_document_cache(SETTINGS, SETTINGS)


# clean-up


def _remove(world: _World) -> None:
	names = frappe.get_all("Tenure Review", {"employee": ("in", world.employees)}, pluck="name")
	if names:
		frappe.db.delete("PWA Notification", {"reference_document_name": ("in", names)})
		frappe.db.delete("Comment", {"reference_doctype": "Tenure Review", "reference_name": ("in", names)})
		frappe.db.delete("Version", {"ref_doctype": "Tenure Review", "docname": ("in", names)})
	for name in names:
		frappe.delete_doc("Tenure Review", name, force=True, ignore_permissions=True)
	frappe.db.delete("PWA Notification", {"to_user": ("in", world.users)})
	frappe.db.delete("ToDo", {"allocated_to": ("in", world.users)})
	frappe.db.set_value("Employee", {"name": ("in", world.employees)}, "reports_to", None)
	for dept in world.departments:
		frappe.db.set_value("Department", dept, "custom_hod", None, update_modified=False)
	for name in world.employees:
		frappe.delete_doc("Employee", name, force=True, ignore_permissions=True)
	for dept in reversed(world.departments):
		frappe.delete_doc("Department", dept, force=True, ignore_permissions=True)
	for user in world.users:
		frappe.delete_doc("User", user, force=True, ignore_permissions=True)
	for name in world.types:
		frappe.delete_doc("Employment Type", name, force=True, ignore_permissions=True)
	if frappe.db.exists("Designation", DESIGNATION):
		frappe.delete_doc("Designation", DESIGNATION, force=True, ignore_permissions=True)
