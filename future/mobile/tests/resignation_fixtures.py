"""Real responses of the resignation endpoints, as JSON fixtures for the Flutter app:

    bench --site futuretest.local execute future.mobile.tests.resignation_fixtures.dump \\
        --kwargs "{'out_dir': '<dir>'}"

Writes resignation.policy.json, resignation.mine.json, approvals.list.resignation.json and
approvals.get.resignation.json, and resignation.statuses.json ({status: the resignation dict} for every
status). It makes its own throwaway users, employees and resignations (one in each status, one with
clarifications), calls the real endpoints as the employee, the reporting manager and the HOD, then
deletes everything it made and puts Future HR Settings back. Test sites only."""

import os
from contextlib import ExitStack
from unittest import mock

import frappe
from frappe.utils import add_days, today

from future.hr.resignation import exit as exit_flow
from future.hr.resignation import flow, notify
from future.mobile.api.v1 import approvals
from future.mobile.connect import resignation as api
from future.mobile.tests import seed

SETTINGS = "Future HR Settings"
DOMAIN = "@rsgfixture.test"
DESIGNATION = "Rsg Fixture Lecturer"
TEMPLATE = "Rsg Fixture Clearance"


class _World:
	"""What the dump makes, so that it can be taken away again."""

	def __init__(self):
		self.users, self.employees, self.departments, self.files, self.templates = [], [], [], [], []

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
				"department_name": "Rsgfixture Dept",
				"company": seed.COMPANY,
				"parent_department": "All Departments",
				"custom_hod": hod,
				"is_group": 1,
			}
		)
		doc.insert(ignore_permissions=True)
		self.departments.append(doc.name)
		return doc.name

	def letter(self, owner):
		doc = frappe.get_doc(
			{"doctype": "File", "file_name": "resignation-letter.txt", "content": b"I resign."}
		)
		doc.insert(ignore_permissions=True)
		frappe.db.set_value("File", doc.name, "owner", owner, update_modified=False)
		self.files.append(doc.name)
		return doc.file_url


def dump(out_dir: str) -> list[str]:
	if not seed.seed_allowed():
		frappe.throw("The resignation fixtures can only be made on a test site.", frappe.PermissionError)
	seed.run()
	os.makedirs(out_dir, exist_ok=True)
	world = _World()
	before = _settings_before()
	written = {}
	with ExitStack() as stack:
		# no real push, and no notification to the site's own HR users: HR means this dump's
		real = notify.hr_users
		stack.enter_context(mock.patch("future.mobile.push.sender._enqueue"))
		stack.enter_context(
			mock.patch.object(
				notify,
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
	hr_manager = world.user("Hrmanager", ("HR Manager",))
	hr_user = world.user("Hruser", ("HR User",))
	rm_user, hod_user = world.user("Manager"), world.user("Head")
	rm = world.employee("Manager", rm_user)
	hod = world.employee("Head", hod_user)
	dept = world.department(hod)
	staff = {}
	for key in ("hist", "submitted", "hodview", "pending", "approved", "notice", "clearance", "relieved"):
		user = world.user(key.capitalize())
		staff[key] = (user, world.employee(key.capitalize(), user, reports_to=rm, department=dept))

	_configure(world, hr_user)

	def submit(key, **kwargs):
		return _submit(staff[key][0], **kwargs)

	def hr(fn, *args, user=hr_user, **kwargs):
		frappe.set_user(user)
		return fn(*args, **kwargs)

	def recommended(name, remark="Happy to support."):
		hr(flow.start_review, name)
		hr(flow.send_for_recommendation, name)
		hr(approvals.act, "resignation", name, "approve", reason=remark, user=rm_user)
		hr(approvals.act, "resignation", name, "approve", reason="No objection.", user=hod_user)

	def approved(key):
		name = submit(key)["name"]
		recommended(name)
		hr(flow.approve, name, hr_remark="Accepted. Please complete your handover.", user=hr_manager)
		return name

	# the history employee: an earlier resignation that HR did not accept, then an open one with questions
	user, _emp = staff["hist"]
	first = _submit(user, reason="Family reasons", letter=world.letter(user))["name"]
	recommended(first)
	hr(flow.reject, first, "We would like you to stay. Please speak to your manager.", user=hr_manager)
	second = _submit(user, reason="Moving to another city", letter=world.letter(user))["name"]
	hr(flow.start_review, second)
	hr(flow.request_clarification, second, "Is there a counter offer you are considering?")
	frappe.set_user(user)
	asked = api.mine()[0]["clarifications"][0]["row"]
	api.answer_clarification(second, asked, "No, I am moving to be closer to family.")
	hr(flow.request_clarification, second, "Can you work until the end of next month?")
	hr(flow.send_for_recommendation, second)

	# one resignation in each status
	statuses = {"Submitted": submit("submitted")["name"]}
	hodview = submit("hodview")["name"]  # the HOD's turn, after the manager's recommendation
	hr(flow.start_review, hodview)
	hr(flow.send_for_recommendation, hodview)
	hr(
		approvals.act,
		"resignation",
		hodview,
		"approve",
		reason="A good colleague; I support this.",
		user=rm_user,
	)
	statuses["Under Review"] = second
	pending = submit("pending")["name"]
	recommended(pending)
	statuses["Pending Approval"] = pending
	statuses["Approved"] = approved("approved")
	notice = approved("notice")
	frappe.db.set_value("Resignation", notice, "status", "Notice Period")
	statuses["Notice Period"] = notice
	clearance = approved("clearance")
	hr(exit_flow.start_clearance, clearance)
	statuses["Exit Clearance"] = clearance
	# relieved through the real flow: the employee is Left after it, as in the app
	relieved = approved("relieved")
	hr(flow.update_lwd, relieved, lwd=today(), user=hr_manager)
	hr(exit_flow.start_clearance, relieved)
	for task in exit_flow.clearance_tasks(relieved):
		frappe.db.set_value("Task", task["task"], "status", "Completed")
	hr(exit_flow.mark_relieved, relieved, user=hr_manager)
	for kind in exit_flow.PRINT_FORMATS:
		hr(exit_flow.issue_document, relieved, kind, user=hr_manager)
	statuses["Relieved"] = relieved
	statuses["Rejected"] = first

	written = {}
	frappe.set_user(staff["hist"][0])
	written["resignation.policy"] = api.policy()
	written["resignation.mine"] = api.mine()
	written["resignation.statuses"] = {
		status: _as(staff, name, api.mine) for status, name in statuses.items()
	}
	frappe.set_user(rm_user)
	written["approvals.counts.resignation"] = approvals.counts()
	written["approvals.list.resignation"] = approvals.list("resignation")
	frappe.set_user(hod_user)
	written["approvals.get.resignation"] = approvals.get("resignation", hodview)
	return written


def _as(staff, name, endpoint) -> dict:
	"""The resignation `name` as its own employee's `mine` lists it."""
	employee = frappe.db.get_value("Resignation", name, "employee")
	user = next(u for u, e in staff.values() if e == employee)
	frappe.set_user(user)
	return next(r for r in endpoint() if r["name"] == name)


def _submit(user, reason="Personal reasons", letter=None) -> dict:
	frappe.set_user(user)
	return api.submit(today(), add_days(today(), 30), reason, letter)


# settings


def _settings_before() -> dict:
	settings = frappe.get_single(SETTINGS)
	return {
		"rows": frappe.db.sql(
			"select field, value from tabSingles where doctype=%s and field like 'resignation%%'", SETTINGS
		),
		"rules": [
			{"designation": r.designation, "notice_days": r.notice_days}
			for r in settings.resignation_notice_rules
		],
	}


def _configure(world: _World, hr_user: str) -> None:
	assignee = world.user("Assignee", ("HR User",))
	template = frappe.get_doc(
		{
			"doctype": "Employee Separation Template",
			"title": TEMPLATE,
			"company": seed.COMPANY,
			"activities": [
				{"activity_name": "Return laptop", "user": assignee, "begin_on": 0, "duration": 1},
				{"activity_name": "Clear accounts", "role": "HR Manager", "begin_on": 0, "duration": 1},
			],
		}
	).insert(ignore_permissions=True)
	world.templates.append(template.name)
	settings = frappe.get_single(SETTINGS)
	settings.resignation_enabled = 1
	settings.resignation_notice_days_default = 30
	settings.resignation_notice_days_hod = 90
	settings.set("resignation_notice_rules", [])
	settings.resignation_separation_template = template.name
	settings.save(ignore_permissions=True)


def _restore_settings(before: dict) -> None:
	# the throwaway template is gone: the settings must not link it when they are saved
	frappe.db.delete("Singles", {"doctype": SETTINGS, "field": "resignation_separation_template"})
	frappe.clear_document_cache(SETTINGS, SETTINGS)
	settings = frappe.get_single(SETTINGS)
	settings.set("resignation_notice_rules", [])
	for row in before["rules"]:
		settings.append("resignation_notice_rules", row)
	settings.save(ignore_permissions=True)
	# the stored values exactly as they were: a field with no row before ends with no row
	frappe.db.delete("Singles", {"doctype": SETTINGS, "field": ("like", "resignation%")})
	for field, value in before["rows"]:
		frappe.db.sql(
			"insert into `tabSingles` (doctype, field, value) values (%s, %s, %s)", (SETTINGS, field, value)
		)
	frappe.clear_document_cache(SETTINGS, SETTINGS)


# clean-up


def _remove(world: _World) -> None:
	names = frappe.get_all("Resignation", {"employee": ("in", world.employees)}, pluck="name")
	if names:
		frappe.db.set_value(
			"Resignation",
			{"name": ("in", names)},
			{"employee_separation": None, "exit_interview": None, "full_and_final_statement": None},
		)
		frappe.db.delete("PWA Notification", {"reference_document_name": ("in", names)})
		frappe.db.delete("Comment", {"reference_doctype": "Resignation", "reference_name": ("in", names)})
	for dt in ("Full and Final Statement", "Exit Interview", "Employee Separation"):
		for doc in frappe.get_all(dt, {"employee": ("in", world.employees)}, ["name", "docstatus"]):
			if doc.docstatus == 1:
				frappe.get_doc(dt, doc.name).cancel()
			if dt == "Employee Separation":
				project = frappe.db.get_value(dt, doc.name, "project")
				for task in frappe.get_all("Task", {"project": project}, pluck="name") if project else []:
					frappe.db.delete("ToDo", {"reference_type": "Task", "reference_name": task})
					frappe.delete_doc("Task", task, force=True, ignore_permissions=True)
			frappe.delete_doc(dt, doc.name, force=True, ignore_permissions=True)
	for name in names:
		frappe.delete_doc("Resignation", name, force=True, ignore_permissions=True)
	frappe.db.delete("ToDo", {"allocated_to": ("in", world.users)})
	for name in world.files:
		frappe.delete_doc("File", name, force=True, ignore_permissions=True)
	for dept in world.departments:
		frappe.db.set_value("Department", dept, "custom_hod", None, update_modified=False)
	for name in world.employees:
		frappe.delete_doc("Employee", name, force=True, ignore_permissions=True)
	for dept in reversed(world.departments):
		frappe.delete_doc("Department", dept, force=True, ignore_permissions=True)
	for tpl in world.templates:
		frappe.delete_doc("Employee Separation Template", tpl, force=True, ignore_permissions=True)
	for user in world.users:
		frappe.delete_doc("User", user, force=True, ignore_permissions=True)
	if frappe.db.exists("Designation", DESIGNATION):
		frappe.delete_doc("Designation", DESIGNATION, force=True, ignore_permissions=True)
