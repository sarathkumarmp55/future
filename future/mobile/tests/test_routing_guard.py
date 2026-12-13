"""The Employee master guard (approver routing fields) and the leave-routing audit."""

import json
from contextlib import contextmanager
from unittest.mock import patch

import frappe
import frappe.client
import frappe.handler
from frappe.api import v1 as rest
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, nowdate
from hrms.hr.doctype.leave_application.leave_application import LeaveApplication

from future.mobile.api.v1 import approvals, leave, requests
from future.mobile.tests.seed import run
from future.mobile.tests.test_approvals import _ensure_user
from future.mobile.tests.test_leave import _free_week
from future.mobile.utils import approvers

EMPLOYEE_USER = "fatma@alnoor.test"
MANAGER_USER = "salim@alnoor.test"
OTHER_APPROVER = "khalid.approver@alnoor.test"
HR_MANAGER = "mariam.hrm@alnoor.test"
COLLEAGUE = "pal.colleague@alnoor.test"
ESS_ROLE = "Employee Self Service"
GUARDED = (
	"leave_approver",
	"expense_approver",
	"shift_request_approver",
	"department",
	"reports_to",
	"user_id",
)
MESSAGE = "Only HR can change approvers, department or reporting line."


class TestEmployeeRoutingGuard(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = run()
		cls.monday = _free_week(cls.seed)
		_ensure_user(OTHER_APPROVER, "Khalid", ["Employee", "Leave Approver"])
		_ensure_user(HR_MANAGER, "Mariam", ["Employee", "HR Manager"])
		_ensure_user(COLLEAGUE, "Pal", ["Employee"])
		cls.employee_fields = ["cell_number", *GUARDED]
		cls.original = frappe.db.get_value(
			"Employee", cls.seed["employee"], cls.employee_fields, as_dict=True
		)

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		for user in (OTHER_APPROVER, HR_MANAGER, COLLEAGUE):
			frappe.delete_doc("User", user, force=1, ignore_permissions=True)
		super().tearDownClass()

	def setUp(self):
		frappe.set_user("Administrator")
		frappe.get_doc("User", EMPLOYEE_USER).add_roles(ESS_ROLE)
		frappe.clear_cache(user=EMPLOYEE_USER)
		self._clean()

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.local.lang = "en"
		frappe.get_doc("User", EMPLOYEE_USER).remove_roles(ESS_ROLE, "Leave Approver")
		frappe.clear_cache(user=EMPLOYEE_USER)
		frappe.db.set_value("Employee", self.seed["employee"], dict(self.original))
		self._clean()

	def _clean(self):
		for name in frappe.get_all("Leave Application", {"employee": self.seed["employee"]}, pluck="name"):
			for doctype, field in (
				("Comment", "reference_name"),
				("Version", "docname"),
				("Leave Ledger Entry", "transaction_name"),
				("PWA Notification", "reference_document_name"),
				("DocShare", "share_name"),
			):
				frappe.db.delete(doctype, {field: name})
			frappe.db.delete("Leave Application", name)

	def _edit_own_employee(self, **values):
		frappe.set_user(EMPLOYEE_USER)
		doc = frappe.get_doc("Employee", self.seed["employee"])
		doc.update(values)
		doc.save()

	def _other_department(self):
		current = frappe.db.get_value("Employee", self.seed["employee"], "department")
		return frappe.db.get_value(
			"Department", {"company": self.seed["company"], "is_group": 0, "name": ("!=", current)}
		)

	def _changes(self):
		return {
			"leave_approver": EMPLOYEE_USER,
			"expense_approver": EMPLOYEE_USER,
			"shift_request_approver": EMPLOYEE_USER,
			"department": self._other_department(),
			"reports_to": None if self.original.reports_to else self.seed["manager"],
			"user_id": COLLEAGUE,
		}

	def test_self_service_cannot_change_routing_fields(self):
		for field, value in self._changes().items():
			with self.subTest(field=field):
				with self.assertRaises(frappe.ValidationError) as ctx:
					self._edit_own_employee(**{field: value})
				self.assertIn(MESSAGE, str(ctx.exception))
				frappe.set_user("Administrator")
				self.assertEqual(
					frappe.db.get_value("Employee", self.seed["employee"], field), self.original[field]
				)
		self.assertNotIn("Leave Approver", frappe.get_roles(EMPLOYEE_USER))
		self.assertNotIn("Expense Approver", frappe.get_roles(EMPLOYEE_USER))

	def test_message_in_arabic(self):
		frappe.local.lang = "ar"
		with self.assertRaises(frappe.ValidationError) as ctx:
			self._edit_own_employee(leave_approver=EMPLOYEE_USER)
		self.assertIn("يمكن للموارد البشرية فقط تغيير المعتمدين أو القسم أو جهة الإبلاغ.", str(ctx.exception))

	def test_empty_string_equals_empty_value(self):
		"""REST clients may send "" for an empty field; that is not a change."""
		# The seed routes shift requests, so clear that field to have one empty guarded field
		frappe.db.set_value("Employee", self.seed["employee"], "shift_request_approver", None)
		self.original["shift_request_approver"] = None
		empty = [f for f in GUARDED if not self.original[f]]
		self.assertTrue(empty)
		self._edit_own_employee(cell_number="+968 9000 0001", **{f: "" for f in empty})
		frappe.set_user("Administrator")
		self.assertEqual(
			frappe.db.get_value("Employee", self.seed["employee"], "cell_number"), "+968 9000 0001"
		)

	def test_self_service_can_still_edit_other_fields(self):
		self._edit_own_employee(cell_number="+968 9123 4567")
		frappe.set_user("Administrator")
		self.assertEqual(
			frappe.db.get_value("Employee", self.seed["employee"], "cell_number"), "+968 9123 4567"
		)

	def test_hr_manager_can_change_routing(self):
		frappe.set_user(HR_MANAGER)
		doc = frappe.get_doc("Employee", self.seed["employee"])
		doc.leave_approver = OTHER_APPROVER
		doc.department = self._other_department()
		doc.save()
		frappe.set_user("Administrator")
		row = frappe.db.get_value(
			"Employee", self.seed["employee"], ["leave_approver", "department"], as_dict=True
		)
		self.assertEqual(row.leave_approver, OTHER_APPROVER)
		self.assertEqual(row.department, self._other_department() and row.department)

	def test_new_employee_with_routing_rejected_outside_hr(self):
		frappe.set_user(EMPLOYEE_USER)
		new = frappe.get_doc({"doctype": "Employee", "first_name": "X", "leave_approver": EMPLOYEE_USER})
		with self.assertRaises(frappe.ValidationError):
			approvers.validate_employee_routing(new)
		blank = frappe.get_doc({"doctype": "Employee", "first_name": "X"})
		for field in GUARDED:  # new docs may pick up user-permission defaults (e.g. reports_to)
			blank.set(field, None)
		approvers.validate_employee_routing(blank)

	def test_system_contexts_exempt(self):
		frappe.set_user(EMPLOYEE_USER)
		new = frappe.get_doc({"doctype": "Employee", "first_name": "X", "leave_approver": EMPLOYEE_USER})
		for flag in ("in_install", "in_migrate", "in_patch"):
			with self.subTest(flag=flag):
				frappe.flags[flag] = True
				try:
					approvers.validate_employee_routing(new)
				finally:
					frappe.flags[flag] = False

	def test_import_is_not_exempt(self):
		"""Data Import runs as a real session user: the role check decides, not the in_import flag."""
		previous = frappe.flags.in_import
		frappe.flags.in_import = True
		try:
			with self.assertRaises(frappe.ValidationError) as ctx:
				self._edit_own_employee(leave_approver=EMPLOYEE_USER)
			self.assertIn(MESSAGE, str(ctx.exception))
			frappe.set_user("Administrator")
			self.assertEqual(
				frappe.db.get_value("Employee", self.seed["employee"], "leave_approver"),
				self.original.leave_approver,
			)
			frappe.set_user(HR_MANAGER)
			doc = frappe.get_doc("Employee", self.seed["employee"])
			doc.leave_approver = OTHER_APPROVER
			doc.save()
		finally:
			frappe.flags.in_import = previous
		frappe.set_user("Administrator")
		self.assertEqual(
			frappe.db.get_value("Employee", self.seed["employee"], "leave_approver"), OTHER_APPROVER
		)

	def test_forged_approval_chain_blocked_at_step_one(self):
		"""poc3: self-service sets own leave_approver to self → gains Leave Approver → reroutes → approves."""
		frappe.set_user(EMPLOYEE_USER)
		name = leave.apply("Annual Leave", str(self.monday), str(add_days(self.monday, 1)))["name"]
		with self.assertRaises(frappe.ValidationError):
			self._edit_own_employee(leave_approver=EMPLOYEE_USER)
		frappe.clear_cache(user=EMPLOYEE_USER)
		self.assertNotIn("Leave Approver", frappe.get_roles(EMPLOYEE_USER))
		frappe.set_user(EMPLOYEE_USER)
		doc = frappe.get_doc("Leave Application", name)
		doc.leave_approver = EMPLOYEE_USER
		with self.assertRaises(frappe.ValidationError):
			doc.save()
		with self.assertRaises(frappe.PermissionError):
			approvals.act("leave", name, "approve")
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("Leave Application", name, "status"), "Open")
		self.assertFalse(frappe.db.exists("Leave Ledger Entry", {"transaction_name": name}))


ACADEMICS_USER = "aisha.academics@alnoor.test"
DEPT_MESSAGE = "Only HR can change department approvers or structure."
APPROVER_TABLES = ("leave_approvers", "expense_approvers", "shift_request_approver")


class TestDepartmentRoutingGuard(IntegrationTestCase):
	"""ERPNext gives the non-HR "Academics User" role write on Department; its approver tables and
	place in the tree decide who may approve an employee's leave."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = run()
		cls.monday = _free_week(cls.seed)
		_ensure_user(ACADEMICS_USER, "Aisha", ["Employee", "Academics User"])
		_ensure_user(OTHER_APPROVER, "Khalid", ["Employee", "Leave Approver"])
		_ensure_user(HR_MANAGER, "Mariam", ["Employee", "HR Manager"])
		cls.root = frappe.db.get_value("Department", {"parent_department": ("in", ["", None])}, "name")

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		for user in (ACADEMICS_USER, OTHER_APPROVER, HR_MANAGER):
			frappe.delete_doc("User", user, force=1, ignore_permissions=True)
		super().tearDownClass()

	def setUp(self):
		frappe.set_user("Administrator")
		self._drop_departments()
		self.dept = self._department("HR API Guard Dept")
		self.other = self._department("HR API Guard Other")
		self.employee_department = frappe.db.get_value("Employee", self.seed["employee"], "department")
		frappe.db.delete("Department Approver", {"approver": ("in", [OTHER_APPROVER, ACADEMICS_USER])})

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.local.lang = "en"
		frappe.get_doc("User", EMPLOYEE_USER).remove_roles("Academics User", ESS_ROLE)
		frappe.clear_cache(user=EMPLOYEE_USER)
		frappe.db.delete("Department Approver", {"approver": ("in", [OTHER_APPROVER, ACADEMICS_USER])})
		frappe.db.set_value("Employee", self.seed["employee"], "department", self.employee_department)
		TestEmployeeRoutingGuard._clean(self)
		self._drop_departments()

	def _drop_departments(self):
		for name in frappe.get_all(
			"Department", {"department_name": ("like", "HR API Guard%")}, pluck="name"
		):
			frappe.db.delete("Department Approver", {"parent": name})
			frappe.db.delete("Department", name)

	def _department(self, label):
		return (
			frappe.get_doc(
				{"doctype": "Department", "department_name": label, "company": self.seed["company"]}
			)
			.insert(ignore_permissions=True)
			.name
		)

	def _approvers(self, name, table):
		return frappe.get_all(
			"Department Approver", {"parent": name, "parentfield": table}, pluck="approver", order_by="idx"
		)

	def _edit(self, user, name, change):
		frappe.set_user(user)
		doc = frappe.get_doc("Department", name)
		change(doc)
		doc.save()

	def test_non_hr_cannot_add_approvers(self):
		for table in APPROVER_TABLES:
			with self.subTest(table=table):
				with self.assertRaises(frappe.ValidationError) as ctx:
					self._edit(
						ACADEMICS_USER, self.dept, lambda d: d.append(table, {"approver": OTHER_APPROVER})
					)
				self.assertIn(DEPT_MESSAGE, str(ctx.exception))
				frappe.set_user("Administrator")
				self.assertEqual(self._approvers(self.dept, table), [])

	def test_non_hr_cannot_remove_approvers(self):
		frappe.set_user(HR_MANAGER)
		self._edit(HR_MANAGER, self.dept, lambda d: d.append("leave_approvers", {"approver": OTHER_APPROVER}))
		with self.assertRaises(frappe.ValidationError):
			self._edit(ACADEMICS_USER, self.dept, lambda d: d.set("leave_approvers", []))
		frappe.set_user("Administrator")
		self.assertEqual(self._approvers(self.dept, "leave_approvers"), [OTHER_APPROVER])

	def test_non_hr_cannot_move_or_disable(self):
		for field, value in (("parent_department", self.other), ("disabled", 1)):
			with self.subTest(field=field):
				with self.assertRaises(frappe.ValidationError) as ctx:
					self._edit(ACADEMICS_USER, self.dept, lambda d: d.set(field, value))
				self.assertIn(DEPT_MESSAGE, str(ctx.exception))
				frappe.set_user("Administrator")
				row = frappe.db.get_value(
					"Department", self.dept, ["parent_department", "disabled"], as_dict=True
				)
				self.assertEqual((row.parent_department, row.disabled), (self.root, 0))

	def test_message_in_arabic(self):
		frappe.local.lang = "ar"
		with self.assertRaises(frappe.ValidationError) as ctx:
			self._edit(ACADEMICS_USER, self.dept, lambda d: d.set("disabled", 1))
		self.assertIn("يمكن للموارد البشرية فقط تغيير معتمدي القسم أو هيكله.", str(ctx.exception))

	def test_non_hr_can_edit_other_fields(self):
		"""department_name is a label only: the document name is fixed at insert."""
		self._edit(ACADEMICS_USER, self.dept, lambda d: d.set("department_name", "HR API Guard Dept Renamed"))
		frappe.set_user("Administrator")
		self.assertEqual(
			frappe.db.get_value("Department", self.dept, "department_name"), "HR API Guard Dept Renamed"
		)

	def test_non_hr_new_department(self):
		frappe.set_user(ACADEMICS_USER)
		plain = frappe.get_doc(
			{"doctype": "Department", "department_name": "HR API Guard New", "company": self.seed["company"]}
		).insert()
		self.assertEqual(frappe.db.get_value("Department", plain.name, "parent_department"), self.root)
		for extra in (
			{"leave_approvers": [{"approver": OTHER_APPROVER}]},
			{"parent_department": self.dept},
		):
			with self.subTest(extra=list(extra)):
				with self.assertRaises(frappe.ValidationError):
					frappe.get_doc(
						{
							"doctype": "Department",
							"department_name": "HR API Guard New 2",
							"company": self.seed["company"],
							**extra,
						}
					).insert()

	def test_hr_manager_can_change_approvers_and_structure(self):
		self._edit(HR_MANAGER, self.dept, lambda d: d.append("leave_approvers", {"approver": OTHER_APPROVER}))
		self._edit(HR_MANAGER, self.dept, lambda d: d.set("parent_department", self.other))
		frappe.set_user("Administrator")
		self.assertEqual(self._approvers(self.dept, "leave_approvers"), [OTHER_APPROVER])
		self.assertEqual(frappe.db.get_value("Department", self.dept, "parent_department"), self.other)

	def test_forged_department_approver_chain_blocked_at_step_one(self):
		"""Academics User + self-service: add a colluding Leave Approver to her own department's
		approvers → reroute her leave to them → they approve."""
		frappe.get_doc("User", EMPLOYEE_USER).add_roles("Academics User", ESS_ROLE)
		frappe.clear_cache(user=EMPLOYEE_USER)
		frappe.set_user(EMPLOYEE_USER)
		name = leave.apply("Annual Leave", str(self.monday), str(add_days(self.monday, 1)))["name"]
		with self.assertRaises(frappe.ValidationError):
			self._edit(
				EMPLOYEE_USER,
				self.employee_department,
				lambda d: d.append("leave_approvers", {"approver": OTHER_APPROVER}),
			)
		frappe.set_user("Administrator")
		self.assertNotIn(OTHER_APPROVER, approvers.legitimate_leave_approvers(self.seed["employee"]))
		frappe.set_user(EMPLOYEE_USER)
		doc = frappe.get_doc("Leave Application", name)
		doc.leave_approver = OTHER_APPROVER
		with self.assertRaises(frappe.ValidationError):
			doc.save()
		frappe.set_user(OTHER_APPROVER)
		with self.assertRaises(frappe.PermissionError):
			approvals.act("leave", name, "approve")
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("Leave Application", name, "status"), "Open")

	# Paths that skip the Department validate hook, or slip past it: a forged place in the tree
	# (lft/rgt), approver rows saved on their own, and rename-with-merge.

	@contextmanager
	def _rolled_back(self):
		"""Undo the attempt (and its setup) whether or not the guard stops it, so a failing
		attempt cannot leave a corrupted tree behind for the next one."""
		frappe.db.savepoint("hr_api_guard")
		try:
			yield
		finally:
			frappe.set_user("Administrator")
			frappe.db.rollback(save_point="hr_api_guard")
			frappe.clear_document_cache("Department")

	def _tree(self, name):
		return tuple(frappe.db.get_value("Department", name, ["lft", "rgt", "old_parent"]))

	def _add_row(self, name, approver, table="leave_approvers"):
		"""As Administrator, through a parent save; returns the row name."""
		frappe.set_user("Administrator")
		doc = frappe.get_doc("Department", name)
		row = doc.append(table, {"approver": approver})
		doc.save()
		return row.name

	def _rename(self, user, old, new, merge=False):
		frappe.set_user(user)
		return frappe.rename_doc("Department", old, new, merge=merge, rebuild_search=False, show_alert=False)

	def _abbr(self):
		return frappe.get_cached_value("Company", self.seed["company"], "abbr")

	def test_non_hr_cannot_forge_tree_position(self):
		other = frappe.db.get_value("Department", self.other, ["lft", "rgt"])
		for label, change in (
			("ancestor of every department", {"lft": 0, "rgt": 100000}),
			("copy another department's place", {"lft": other[0], "rgt": other[1]}),
			("as REST strings", {"lft": "0", "rgt": "100000"}),
			("old_parent", {"old_parent": self.other}),
		):
			with self.subTest(label), self._rolled_back():
				before = self._tree(self.dept)
				with self.assertRaises(frappe.ValidationError) as ctx:
					self._edit(ACADEMICS_USER, self.dept, lambda d: d.update(change))
				self.assertIn(DEPT_MESSAGE, str(ctx.exception))
				frappe.set_user("Administrator")
				self.assertEqual(self._tree(self.dept), before)

	def test_non_hr_insert_with_tree_position_rejected(self):
		for i, extra in enumerate(({"lft": 900001, "rgt": 900002}, {"old_parent": self.dept})):
			with self.subTest(extra=list(extra)), self._rolled_back():
				label = f"HR API Guard Forged {i}"
				frappe.set_user(ACADEMICS_USER)
				with self.assertRaises(frappe.ValidationError) as ctx:
					frappe.get_doc(
						{
							"doctype": "Department",
							"department_name": label,
							"company": self.seed["company"],
							**extra,
						}
					).insert()
				self.assertIn(DEPT_MESSAGE, str(ctx.exception))
				frappe.set_user("Administrator")
				self.assertFalse(frappe.db.exists("Department", {"department_name": label}))

	def _rest(self, handler, *args, data=None):
		"""A /api/resource handler (frappe.api.v1), fed the way a REST request feeds it."""
		saved = frappe.local.form_dict
		frappe.local.form_dict = frappe._dict(data=json.dumps(data or {}))
		try:
			return handler(*args)
		finally:
			frappe.local.form_dict = saved

	def test_non_hr_cannot_write_approver_rows_directly(self):
		"""A Department Approver row saved on its own never runs the Department validate hook."""
		new_row = {
			"parent": self.dept,
			"parenttype": "Department",
			"parentfield": "leave_approvers",
			"approver": OTHER_APPROVER,
		}

		def existing_row():
			name = self._add_row(self.dept, ACADEMICS_USER)
			return name, {**frappe.db.get_value("Department Approver", name, "*", as_dict=True)}

		def rest_insert(_):
			self._rest(rest.create_doc, "Department Approver", data=new_row)

		def client_insert(_):
			frappe.client.insert({"doctype": "Department Approver", **new_row})

		def rest_update(row):
			self._rest(rest.update_doc, "Department Approver", row[0], data={"approver": OTHER_APPROVER})

		def client_save(row):
			frappe.client.save({**row[1], "doctype": "Department Approver", "approver": OTHER_APPROVER})

		def rest_delete(row):
			rest.delete_doc("Department Approver", row[0])

		def client_delete(row):
			frappe.client.delete("Department Approver", row[0])

		for attempt, needs_row in (
			(rest_insert, False),
			(client_insert, False),
			(rest_update, True),
			(client_save, True),
			(rest_delete, True),
			(client_delete, True),
		):
			with self.subTest(attempt.__name__), self._rolled_back():
				row = existing_row() if needs_row else None
				expected = [ACADEMICS_USER] if needs_row else []
				frappe.set_user(ACADEMICS_USER)
				with self.assertRaises(frappe.ValidationError) as ctx:
					attempt(row)
				self.assertIn(DEPT_MESSAGE, str(ctx.exception))
				frappe.set_user("Administrator")
				self.assertEqual(self._approvers(self.dept, "leave_approvers"), expected)

	def test_non_hr_cannot_merge_departments(self):
		with self._rolled_back():
			with self.assertRaises(frappe.ValidationError) as ctx:
				self._rename(ACADEMICS_USER, self.dept, self.other, merge=True)
			self.assertIn(DEPT_MESSAGE, str(ctx.exception))
			frappe.set_user("Administrator")
			self.assertTrue(frappe.db.exists("Department", self.dept))

	def test_non_hr_can_rename_department(self):
		with self._rolled_back():
			new = self._rename(ACADEMICS_USER, self.dept, f"HR API Guard Renamed - {self._abbr()}")
			frappe.set_user("Administrator")
			self.assertEqual(new, f"HR API Guard Renamed - {self._abbr()}")
			self.assertTrue(frappe.db.exists("Department", new))
			self.assertFalse(frappe.db.exists("Department", self.dept))

	def test_hr_manager_can_move_department_in_tree(self):
		with self._rolled_back():
			frappe.set_user(HR_MANAGER)
			group = (
				frappe.get_doc(
					{
						"doctype": "Department",
						"department_name": "HR API Guard Group",
						"company": self.seed["company"],
						"is_group": 1,
					}
				)
				.insert()
				.name
			)
			self._edit(HR_MANAGER, self.dept, lambda d: d.set("parent_department", group))
			frappe.set_user("Administrator")
			g = frappe.db.get_value("Department", group, ["lft", "rgt"], as_dict=True)
			d = frappe.db.get_value("Department", self.dept, ["lft", "rgt", "old_parent"], as_dict=True)
			self.assertTrue(g.lft < d.lft < d.rgt < g.rgt)
			self.assertEqual(d.old_parent, group)
			self._edit(HR_MANAGER, self.dept, lambda d: d.set("parent_department", self.root))
			frappe.set_user("Administrator")
			g = frappe.db.get_value("Department", group, ["lft", "rgt"], as_dict=True)
			d = frappe.db.get_value("Department", self.dept, ["lft", "rgt", "old_parent"], as_dict=True)
			self.assertFalse(g.lft < d.lft < g.rgt)
			self.assertEqual(d.old_parent, self.root)

	def test_hr_manager_parent_save_adds_and_removes_rows(self):
		self._edit(
			HR_MANAGER,
			self.dept,
			lambda d: d.extend(
				"leave_approvers", [{"approver": OTHER_APPROVER}, {"approver": ACADEMICS_USER}]
			),
		)
		frappe.set_user("Administrator")
		self.assertEqual(self._approvers(self.dept, "leave_approvers"), [OTHER_APPROVER, ACADEMICS_USER])
		self._edit(
			HR_MANAGER,
			self.dept,
			lambda d: d.set(
				"leave_approvers", [r for r in d.leave_approvers if r.approver != ACADEMICS_USER]
			),
		)
		frappe.set_user("Administrator")
		self.assertEqual(self._approvers(self.dept, "leave_approvers"), [OTHER_APPROVER])

	def test_hr_manager_can_merge_departments(self):
		with self._rolled_back():
			self._add_row(self.dept, OTHER_APPROVER)
			self._rename(HR_MANAGER, self.dept, self.other, merge=True)
			frappe.set_user("Administrator")
			self.assertFalse(frappe.db.exists("Department", self.dept))
			self.assertTrue(frappe.db.exists("Department", self.other))

	def _merge_setup(self):
		"""fatma in self.dept, and a child department under it: what a merge would move."""
		frappe.set_user("Administrator")
		frappe.db.set_value("Employee", self.seed["employee"], "department", self.dept)
		frappe.set_user(HR_MANAGER)
		child = frappe.get_doc(
			{
				"doctype": "Department",
				"department_name": "HR API Guard Child",
				"company": self.seed["company"],
				"parent_department": self.dept,
			}
		).insert()
		frappe.db.set_value("Department", self.dept, "is_group", 1)
		frappe.set_user("Administrator")
		return child.name

	def _assert_not_merged(self, child):
		frappe.set_user("Administrator")
		self.assertTrue(frappe.db.exists("Department", self.dept))
		self.assertEqual(frappe.db.get_value("Employee", self.seed["employee"], "department"), self.dept)
		self.assertEqual(frappe.db.get_value("Department", child, "parent_department"), self.dept)

	def test_non_hr_cannot_merge_with_validate_rename_false(self):
		"""Document.rename(validate_rename=False) skips before_rename and frappe's rename checks; the
		after_rename guard throws before the source is deleted, so the request rolls back."""
		child = self._merge_setup()

		def direct():
			frappe.get_doc("Department", self.dept).rename(self.other, merge=True, validate_rename=False)

		def run_doc_method():  # POST /api/method/run_doc_method (frappe checks read only)
			frappe.local.request = frappe._dict(method="POST")
			try:
				frappe.handler.run_doc_method(
					"rename",
					dt="Department",
					dn=self.dept,
					args=json.dumps({"name": self.other, "merge": 1, "validate_rename": 0}),
				)
			finally:
				del frappe.local.request

		for attempt in (direct, run_doc_method):
			with self.subTest(attempt.__name__):
				with self._rolled_back():
					frappe.set_user(ACADEMICS_USER)
					with self.assertRaises(frappe.ValidationError) as ctx:
						attempt()
					self.assertIn(DEPT_MESSAGE, str(ctx.exception))
					frappe.set_user("Administrator")
					self.assertTrue(frappe.db.exists("Department", self.dept))  # never deleted
				self._assert_not_merged(child)

	def test_non_hr_can_still_rename_with_validate_rename_false(self):
		with self._rolled_back():
			frappe.set_user(ACADEMICS_USER)
			new = f"HR API Guard Renamed - {self._abbr()}"
			frappe.get_doc("Department", self.dept).rename(new, validate_rename=False)
			frappe.set_user("Administrator")
			self.assertTrue(frappe.db.exists("Department", new))

	def test_hr_manager_can_merge_with_validate_rename_false(self):
		child = self._merge_setup()
		with self._rolled_back():
			frappe.set_user(HR_MANAGER)
			frappe.get_doc("Department", self.dept).rename(self.other, merge=True, validate_rename=False)
			frappe.set_user("Administrator")
			self.assertFalse(frappe.db.exists("Department", self.dept))
			self.assertEqual(frappe.db.get_value("Employee", self.seed["employee"], "department"), self.other)
			self.assertEqual(frappe.db.get_value("Department", child, "parent_department"), self.other)

	def test_forged_chain_through_tree_rows_and_merge_blocked(self):
		"""fatma (Academics User + self-service) tries to make khalid, a Leave Approver HR assigned
		to another department, one of her own approvers through each path above."""
		employee = self.seed["employee"]
		frappe.get_doc("User", EMPLOYEE_USER).add_roles("Academics User", ESS_ROLE)
		frappe.clear_cache(user=EMPLOYEE_USER)

		def forge_tree():
			self._edit(EMPLOYEE_USER, self.other, lambda d: d.update({"lft": 0, "rgt": 100000}))

		def insert_row():
			self._rest(
				rest.create_doc,
				"Department Approver",
				data={
					"parent": self.dept,
					"parenttype": "Department",
					"parentfield": "leave_approvers",
					"approver": OTHER_APPROVER,
				},
			)

		def update_row():
			row = self._add_row(self.dept, ACADEMICS_USER)
			frappe.set_user(EMPLOYEE_USER)
			self._rest(rest.update_doc, "Department Approver", row, data={"approver": OTHER_APPROVER})

		def merge():
			self._rename(EMPLOYEE_USER, self.dept, self.other, merge=True)

		for attempt in (forge_tree, insert_row, update_row, merge):
			with self.subTest(attempt.__name__), self._rolled_back():
				# HR set-up: fatma sits in her own department; khalid approves the other one only.
				frappe.db.set_value("Employee", employee, "department", self.dept)
				self._add_row(self.other, OTHER_APPROVER)
				self.assertNotIn(OTHER_APPROVER, approvers.legitimate_leave_approvers(employee))
				frappe.set_user(EMPLOYEE_USER)
				with self.assertRaises(frappe.ValidationError) as ctx:
					attempt()
				self.assertIn(DEPT_MESSAGE, str(ctx.exception))
				frappe.set_user("Administrator")
				self.assertNotIn(OTHER_APPROVER, approvers.legitimate_leave_approvers(employee))
				self.assertFalse(
					approvers.can_decide_leave(
						OTHER_APPROVER, frappe._dict(employee=employee, leave_approver=OTHER_APPROVER)
					)
				)


class TestLeaveRoutingAudit(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = run()
		cls.monday = _free_week(cls.seed)
		_ensure_user(OTHER_APPROVER, "Khalid", ["Employee", "Leave Approver"])
		_ensure_user(HR_MANAGER, "Mariam", ["Employee", "HR Manager"])

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		for user in (OTHER_APPROVER, HR_MANAGER):
			frappe.delete_doc("User", user, force=1, ignore_permissions=True)
		super().tearDownClass()

	def setUp(self):
		frappe.set_user("Administrator")
		TestEmployeeRoutingGuard._clean(self)

	def tearDown(self):
		frappe.set_user("Administrator")
		TestEmployeeRoutingGuard._clean(self)

	def _apply(self, offset):
		frappe.set_user(EMPLOYEE_USER)
		day = str(add_days(self.monday, offset))
		name = leave.apply("Annual Leave", day, day)["name"]
		frappe.set_user("Administrator")
		return name

	def test_audit_lists_misrouted_and_foreign_shares(self):
		good = self._apply(0)
		misrouted = self._apply(1)
		shared = self._apply(2)
		frappe.db.set_value("Leave Application", misrouted, "leave_approver", OTHER_APPROVER)
		frappe.share.add_docshare(
			"Leave Application", shared, OTHER_APPROVER, submit=1, flags={"ignore_share_permission": True}
		)
		frappe.set_user(HR_MANAGER)
		rows = {r["name"]: r for r in approvers.audit_leave_routing()}
		self.assertNotIn(good, rows)
		self.assertEqual(set(rows), {misrouted, shared})
		self.assertEqual(
			set(rows[misrouted]),
			{
				"name",
				"employee",
				"employee_name",
				"leave_approver",
				"legitimate_approvers",
				"misrouted",
				"self_routed",
				"foreign_shares",
			},
		)
		self.assertIs(rows[misrouted]["misrouted"], True)
		self.assertEqual(rows[misrouted]["leave_approver"], OTHER_APPROVER)
		self.assertEqual(rows[misrouted]["legitimate_approvers"], [MANAGER_USER])
		self.assertIs(rows[shared]["misrouted"], False)
		self.assertEqual(rows[shared]["foreign_shares"], [OTHER_APPROVER])

	def test_audit_ignores_closed_applications(self):
		name = self._apply(0)
		frappe.db.set_value(
			"Leave Application", name, {"leave_approver": OTHER_APPROVER, "status": "Cancelled"}
		)
		self.assertEqual(approvers.audit_leave_routing(), [])

	def test_audit_is_for_hr_and_system_managers_only(self):
		self.assertIn(approvers.audit_leave_routing, frappe.whitelisted)
		for user in (EMPLOYEE_USER, OTHER_APPROVER):
			frappe.set_user(user)
			with self.assertRaises(frappe.PermissionError):
				approvers.audit_leave_routing()
		frappe.set_user(HR_MANAGER)
		self.assertEqual(approvers.audit_leave_routing(), [])


REROUTED = "Re-routed to the employee's current leave approver"


class TestLeaveRerouting(IntegrationTestCase):
	"""When HR changes who approves an employee, open drafts follow: they move to the employee's
	current default approver instead of dropping out of every queue."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = run()
		cls.monday = _free_week(cls.seed)
		_ensure_user(OTHER_APPROVER, "Khalid", ["Employee", "Leave Approver"])
		_ensure_user(HR_MANAGER, "Mariam", ["Employee", "HR Manager"])
		cls.original = frappe.db.get_value(
			"Employee", cls.seed["employee"], ["leave_approver", "department"], as_dict=True
		)

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		for user in (OTHER_APPROVER, HR_MANAGER):
			frappe.delete_doc("User", user, force=1, ignore_permissions=True)
		super().tearDownClass()

	def setUp(self):
		frappe.set_user("Administrator")
		TestEmployeeRoutingGuard._clean(self)
		self._drop_departments()

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.local.lang = "en"
		TestEmployeeRoutingGuard._clean(self)
		frappe.db.set_value("Employee", self.seed["employee"], dict(self.original))
		self._drop_departments()

	def _drop_departments(self):
		for name in frappe.get_all(
			"Department", {"department_name": ("like", "HR API Route%")}, pluck="name"
		):
			frappe.db.delete("Department Approver", {"parent": name})
			frappe.db.delete("Department", name)

	def _department(self, label, approvers=(), parent=None):
		frappe.set_user("Administrator")
		doc = frappe.get_doc(
			{
				"doctype": "Department",
				"department_name": label,
				"company": self.seed["company"],
				"is_group": 1,
				"leave_approvers": [{"approver": a} for a in approvers],
				**({"parent_department": parent} if parent else {}),
			}
		).insert(ignore_permissions=True)
		return doc.name

	def _apply(self, offset=0):
		frappe.set_user(EMPLOYEE_USER)
		day = str(add_days(self.monday, offset))
		return leave.apply("Annual Leave", day, day)["name"]

	def _approver(self, name):
		return frappe.db.get_value("Leave Application", name, "leave_approver")

	def _as_hr(self, doctype, name, change):
		frappe.set_user(HR_MANAGER)
		doc = frappe.get_doc(doctype, name)
		change(doc)
		doc.save()
		frappe.set_user("Administrator")

	def _rerouted_comments(self, name):
		return frappe.get_all(
			"Comment",
			{"reference_doctype": "Leave Application", "reference_name": name, "content": REROUTED},
			pluck="comment_email",
		)

	def test_reroute_notifies_the_new_approver(self):
		"""As HRMS tells the approver of a new application (PWANotificationsMixin.notify_approver,
		after_insert only). HRMS's own on_update email to the approver (send_leave_notification) is a
		separate channel and is still sent once; the PWA notice is not doubled."""
		name = self._apply(0)
		setting = frappe.db.get_single_value("HR Settings", "send_leave_notification")
		frappe.db.set_single_value("HR Settings", "send_leave_notification", 1)
		try:
			with patch.object(LeaveApplication, "notify_leave_approver") as email:
				self._as_hr(
					"Employee", self.seed["employee"], lambda d: d.set("leave_approver", OTHER_APPROVER)
				)
		finally:
			frappe.db.set_single_value("HR Settings", "send_leave_notification", setting)
		email.assert_called_once()
		rows = frappe.get_all(
			"PWA Notification",
			{"reference_document_name": name, "to_user": OTHER_APPROVER},
			["from_user", "message"],
		)
		self.assertEqual(
			[(r.from_user, r.message) for r in rows],
			[
				(
					EMPLOYEE_USER,
					"<strong>Fatma Al-Balushi</strong> raised a new <strong>Leave Application</strong> "
					f"for approval: {name}",
				)
			],
		)

	def test_employee_approver_change_moves_open_draft(self):
		name = self._apply(0)
		withdrawn = self._apply(1)
		leave.withdraw(withdrawn)
		self._as_hr("Employee", self.seed["employee"], lambda d: d.set("leave_approver", OTHER_APPROVER))

		self.assertEqual(self._approver(name), OTHER_APPROVER)
		self.assertEqual(self._approver(withdrawn), MANAGER_USER)  # closed drafts stay as they were
		self.assertEqual(self._rerouted_comments(name), [HR_MANAGER])
		self.assertEqual(self._rerouted_comments(withdrawn), [])
		shared = frappe.get_all(
			"DocShare", {"share_doctype": "Leave Application", "share_name": name}, pluck="user"
		)
		self.assertNotIn(MANAGER_USER, shared)  # HRMS unshares it from the old approver
		self.assertTrue(frappe.has_permission("Leave Application", "submit", doc=name, user=OTHER_APPROVER))

		frappe.set_user(OTHER_APPROVER)
		self.assertEqual([r["name"] for r in approvals.list()], [name])
		self.assertEqual(approvals.count(), 1)
		self.assertEqual(approvals.get("leave", name)["actions"], ["approve", "reject"])

		frappe.set_user(MANAGER_USER)
		self.assertEqual(approvals.list(), [])
		for call in (lambda: approvals.get("leave", name), lambda: requests.get("leave", name)):
			with self.assertRaises(frappe.PermissionError):
				call()

		frappe.set_user(EMPLOYEE_USER)
		detail = requests.get("leave", name)
		self.assertEqual(detail["approver"]["user"], OTHER_APPROVER)
		self.assertIn(REROUTED, [t["action"] for t in detail["timeline"]])
		frappe.local.lang = "ar"
		actions = [t["action"] for t in requests.get("leave", name)["timeline"]]
		self.assertIn("أُعيد توجيه الطلب إلى معتمد الإجازات الحالي للموظف", actions)
		frappe.local.lang = "en"

		frappe.set_user(OTHER_APPROVER)
		self.assertEqual(approvals.act("leave", name, "approve")["status"], "Approved")

	def test_department_approver_change_moves_open_draft(self):
		dept = self._department("HR API Route Dept", [MANAGER_USER])
		frappe.db.set_value("Employee", self.seed["employee"], {"department": dept, "leave_approver": None})
		name = self._apply()
		self.assertEqual(self._approver(name), MANAGER_USER)  # HRMS: the department's first approver
		self._as_hr("Department", dept, lambda d: d.set("leave_approvers", [{"approver": OTHER_APPROVER}]))
		self.assertEqual(self._approver(name), OTHER_APPROVER)
		frappe.set_user(OTHER_APPROVER)
		self.assertEqual([r["name"] for r in approvals.list()], [name])

	def test_department_move_routes_to_nearest_parent_approver(self):
		"""The draft was routed to an approver inherited from the old parent; after the move the
		new parent's approver is the only legitimate one (HRMS's own pick, the department's first
		approver, is empty here)."""
		old_parent = self._department("HR API Route Old Parent", [MANAGER_USER])
		new_parent = self._department("HR API Route New Parent", [OTHER_APPROVER])
		dept = self._department("HR API Route Child", parent=old_parent)
		frappe.db.set_value("Employee", self.seed["employee"], {"department": dept, "leave_approver": None})
		frappe.set_user("Administrator")  # HRMS proposes nobody here, so leave.apply would refuse
		day = str(self.monday)
		name = (
			frappe.get_doc(
				{
					"doctype": "Leave Application",
					"employee": self.seed["employee"],
					"leave_type": "Annual Leave",
					"from_date": day,
					"to_date": day,
					"company": self.seed["company"],
					"posting_date": nowdate(),
					"leave_approver": MANAGER_USER,  # legitimate through the old parent
				}
			)
			.insert(ignore_permissions=True)
			.name
		)
		self._as_hr("Department", dept, lambda d: d.set("parent_department", new_parent))
		self.assertEqual(self._approver(name), OTHER_APPROVER)

	def test_department_approver_row_deleted_on_its_own(self):
		dept = self._department("HR API Route Dept", [MANAGER_USER, OTHER_APPROVER])
		frappe.db.set_value("Employee", self.seed["employee"], {"department": dept, "leave_approver": None})
		name = self._apply()
		self.assertEqual(self._approver(name), MANAGER_USER)
		row = frappe.db.get_value("Department Approver", {"parent": dept, "approver": MANAGER_USER})
		frappe.set_user(HR_MANAGER)
		frappe.client.delete("Department Approver", row)
		frappe.set_user("Administrator")
		self.assertEqual(self._approver(name), OTHER_APPROVER)

	def test_merge_moves_drafts_of_moved_employees(self):
		dept = self._department("HR API Route Dept", [MANAGER_USER])
		target = self._department("HR API Route Target", [OTHER_APPROVER])
		frappe.db.set_value("Employee", self.seed["employee"], {"department": dept, "leave_approver": None})
		name = self._apply()
		self.assertEqual(self._approver(name), MANAGER_USER)
		frappe.set_user(HR_MANAGER)
		frappe.rename_doc("Department", dept, target, merge=True, rebuild_search=False, show_alert=False)
		frappe.set_user("Administrator")
		self.assertEqual(self._approver(name), OTHER_APPROVER)

	def test_no_legitimate_approver_left_keeps_the_draft(self):
		name = self._apply()
		self._as_hr("Employee", self.seed["employee"], lambda d: d.set("leave_approver", None))
		self.assertEqual(self._approver(name), MANAGER_USER)
		self.assertEqual(self._rerouted_comments(name), [])

	def test_unrelated_employee_edit_moves_nothing(self):
		name = self._apply()
		frappe.db.set_value("Leave Application", name, "leave_approver", OTHER_APPROVER)  # misrouted
		self._as_hr("Employee", self.seed["employee"], lambda d: d.set("cell_number", "+968 9000 0002"))
		self.assertEqual(self._approver(name), OTHER_APPROVER)

	def test_rerouting_needs_a_privileged_context(self):
		name = self._apply()
		frappe.db.set_value("Leave Application", name, "leave_approver", OTHER_APPROVER)  # misrouted
		for user in (EMPLOYEE_USER, MANAGER_USER):
			frappe.set_user(user)
			self.assertEqual(
				approvers.reroute_open_leave([self.seed["employee"]]), {"moved": [], "failed": []}
			)
		frappe.set_user(HR_MANAGER)
		self.assertEqual(
			approvers.reroute_open_leave([self.seed["employee"]]), {"moved": [name], "failed": []}
		)
		self.assertEqual(self._approver(name), MANAGER_USER)

	def test_rerouting_skips_the_leave_validations(self):
		"""HR's Employee save must not fail over an old draft that HRMS would no longer accept."""
		name = self._apply()
		frappe.set_user("Administrator")
		frappe.db.set_value("Leave Application", name, {"from_date": "2000-01-03", "to_date": "2000-01-03"})
		self._as_hr("Employee", self.seed["employee"], lambda d: d.set("leave_approver", OTHER_APPROVER))
		self.assertEqual(self._approver(name), OTHER_APPROVER)

	def test_patch_moves_existing_orphans_once(self):
		from future.patches.mobile import reroute_orphaned_leave_applications as patch

		name = self._apply()
		frappe.db.set_value("Leave Application", name, "leave_approver", OTHER_APPROVER)  # orphaned
		frappe.set_user(EMPLOYEE_USER)  # in_patch is the privileged context, whoever runs it
		frappe.flags.in_patch = True
		try:
			patch.execute()
			self.assertEqual(self._approver(name), MANAGER_USER)
			patch.execute()  # idempotent
		finally:
			frappe.flags.in_patch = False
		frappe.set_user("Administrator")
		self.assertEqual(self._approver(name), MANAGER_USER)
		self.assertEqual(len(self._rerouted_comments(name)), 1)

	def _break(self, name):
		"""A draft whose save now fails frappe's link check (old data a migration left behind)."""
		frappe.db.set_value("Leave Application", name, "leave_type", "HR API Missing Leave Type")

	def _error_logged(self, name):
		return frappe.db.exists(
			"Error Log", {"reference_doctype": "Leave Application", "reference_name": name}
		)

	def test_one_draft_that_cannot_be_saved_does_not_fail_hrs_save(self):
		good = self._apply(0)
		bad = self._apply(1)
		frappe.set_user("Administrator")
		self._break(bad)
		frappe.clear_messages()
		self._as_hr("Employee", self.seed["employee"], lambda d: d.set("leave_approver", OTHER_APPROVER))
		self.assertEqual(
			frappe.db.get_value("Employee", self.seed["employee"], "leave_approver"), OTHER_APPROVER
		)
		self.assertEqual(self._approver(good), OTHER_APPROVER)
		self.assertEqual(self._approver(bad), MANAGER_USER)  # rolled back to its savepoint
		self.assertEqual(self._rerouted_comments(bad), [])
		self.assertTrue(self._error_logged(bad))
		messages = [json.loads(m) if isinstance(m, str) else m for m in frappe.local.message_log]
		# HR's save succeeded: the orange note names the draft; the draft's own (red) save error
		# is gone. (HRMS's note about its notification template, from the good draft, may stay.)
		notes = [m for m in messages if m.get("title") == "Some leave requests were not re-routed"]
		self.assertEqual(len(notes), 1, messages)
		self.assertEqual(notes[0].get("indicator"), "orange")
		self.assertIn(bad, notes[0]["message"])
		self.assertNotIn(good, notes[0]["message"])
		self.assertNotIn("HR API Missing Leave Type", json.dumps(messages))
		self.assertFalse([m for m in messages if m.get("indicator") == "red" or m.get("raise_exception")])

	def test_patch_isolates_failures_and_skips_long_ended_drafts(self):
		from future.patches.mobile import reroute_orphaned_leave_applications as patch

		good, bad, ended = self._apply(0), self._apply(1), self._apply(2)
		frappe.set_user("Administrator")
		self._break(bad)
		long_ago = add_days(nowdate(), -(patch.ENDED_DAYS_AGO + 30))
		frappe.db.set_value("Leave Application", ended, {"from_date": long_ago, "to_date": long_ago})
		for name in (good, bad, ended):
			frappe.db.set_value("Leave Application", name, "leave_approver", OTHER_APPROVER)  # orphaned
		frappe.flags.in_patch = True
		try:
			patch.execute()  # does not raise
		finally:
			frappe.flags.in_patch = False
		self.assertEqual(self._approver(good), MANAGER_USER)
		self.assertEqual(self._approver(bad), OTHER_APPROVER)
		self.assertTrue(self._error_logged(bad))
		self.assertEqual(self._approver(ended), OTHER_APPROVER)  # not emailed about
		self.assertEqual(self._rerouted_comments(ended), [])
		frappe.set_user(HR_MANAGER)
		audit = {r["name"]: r for r in approvers.audit_leave_routing()}
		self.assertTrue(audit[ended]["misrouted"])  # HR still finds it
		self.assertTrue(audit[bad]["misrouted"])
		self.assertNotIn(good, audit)


ROUTING_ROLE = "HR API Test HR Officer"
OFFICER = "omar.officer@alnoor.test"


class TestRoutingAdminRoles(IntegrationTestCase):
	"""Sites whose HR staff hold their own role list it in HR App Settings."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = run()
		if not frappe.db.exists("Role", ROUTING_ROLE):
			frappe.get_doc({"doctype": "Role", "role_name": ROUTING_ROLE, "desk_access": 1}).insert(
				ignore_permissions=True
			)
		_ensure_user(OFFICER, "Omar", ["Employee", ROUTING_ROLE])
		_ensure_user(OTHER_APPROVER, "Khalid", ["Employee", "Leave Approver"])
		# Employee write for the role, as a site's own HR role would have.
		if not frappe.db.exists("Custom DocPerm", {"parent": "Employee", "role": ROUTING_ROLE}):
			from frappe.permissions import add_permission, update_permission_property

			add_permission("Employee", ROUTING_ROLE, 0)
			update_permission_property("Employee", ROUTING_ROLE, 0, "write", 1)
		cls.original = frappe.db.get_value("Employee", cls.seed["employee"], "leave_approver")

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		cls._set_roles([])
		frappe.db.delete("Custom DocPerm", {"parent": "Employee", "role": ROUTING_ROLE})
		frappe.clear_cache(doctype="Employee")
		for user in (OFFICER, OTHER_APPROVER):
			frappe.delete_doc("User", user, force=1, ignore_permissions=True)
		super().tearDownClass()

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.local.lang = "en"
		self._set_roles([])
		frappe.db.set_value("Employee", self.seed["employee"], "leave_approver", self.original)

	@staticmethod
	def _set_roles(roles):
		settings = frappe.get_single("HR App Settings")
		settings.min_app_version = settings.min_app_version or "1.0.0"
		settings.set("routing_admin_roles", [{"role": r} for r in roles])
		settings.save(ignore_permissions=True)

	def _officer_changes_approver(self):
		frappe.set_user(OFFICER)
		doc = frappe.get_doc("Employee", self.seed["employee"])
		doc.leave_approver = OTHER_APPROVER
		doc.save()

	def test_custom_role_is_privileged_once_listed(self):
		with self.assertRaises(frappe.ValidationError) as ctx:
			self._officer_changes_approver()
		self.assertIn(MESSAGE, str(ctx.exception))
		frappe.set_user("Administrator")
		self._set_roles([ROUTING_ROLE])  # takes effect at once: the per-request cache is cleared
		self._officer_changes_approver()
		frappe.set_user("Administrator")
		self.assertEqual(
			frappe.db.get_value("Employee", self.seed["employee"], "leave_approver"), OTHER_APPROVER
		)
		self.assertIn(ROUTING_ROLE, approvers.routing_admin_roles())
		self.assertTrue({"HR User", "HR Manager", "System Manager"} <= approvers.routing_admin_roles())

	def test_roles_everyone_holds_are_rejected(self):
		for role in (
			"Employee",
			"Employee Self Service",
			"All",
			"Guest",
			"Desk User",
			"Leave Approver",
			"Expense Approver",
		):
			with self.subTest(role=role):
				with self.assertRaises(frappe.ValidationError) as ctx:
					self._set_roles([role])
				self.assertIn("cannot be a routing admin role", str(ctx.exception))
		frappe.local.lang = "ar"
		with self.assertRaises(frappe.ValidationError) as ctx:
			self._set_roles(["Guest"])
		self.assertIn("لا يمكن أن يكون", str(ctx.exception))
