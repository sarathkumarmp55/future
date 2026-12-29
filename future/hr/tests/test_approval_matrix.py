"""Per-employee HOD (future.hr.hod) and the HOD / approval matrix import (future.hr.approval_matrix).

Throwaway employees in the seed company; the sheet is built in memory like HR's "HOD and Leave
Approval All.xlsx" (a note row above the header, IDs in "New ID")."""

import io

import frappe
from frappe.tests import IntegrationTestCase
from openpyxl import Workbook

from future.hr import approval_matrix, hod
from future.hr.goals import policy as goals
from future.hr.resignation import policy as resignation
from future.mobile.connect.fields import ensure_connect_fields
from future.mobile.tests.seed import COMPANY, run

HEADERS = [
	"New ID", "Employee Name ", "Division", "Department", "Function", "Programme",
	"Hod ID", "Hod Name", "RM ID", "RM Name", "L1 ID", "L1 Name", "L2 ID", "L2 Name",
	"L3 ID", "L3 Name", "L4 ID", "L4 Name", "Employment Status",
]  # fmt: skip


def _sheet(rows: list[dict]) -> bytes:
	book = Workbook()
	sheet = book.active
	sheet.append(["", "", "", "", "", "", "HOD and RM can be different"])
	sheet.append(HEADERS)
	for row in rows:
		sheet.append([row.get(h, "") for h in HEADERS])
	out = io.BytesIO()
	book.save(out)
	return out.getvalue()


class TestApprovalMatrix(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		run()
		ensure_connect_fields()
		cls.department = frappe.db.get_value(
			"Department", {"department_name": "Operations", "company": COMPANY}
		)
		cls.made = []
		cls.head = cls._employee("Head")
		cls.zonal = cls._employee("Zonal")
		cls.first = cls._employee("First")
		cls.staff = cls._employee("Staff")
		cls.other = cls._employee("Other")

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		for name in cls.made:
			for field in ("custom_hod", "reports_to", *(f"custom_approval_level_{n}" for n in range(1, 5))):
				frappe.db.set_value("Employee", {field: name}, field, None, update_modified=False)
		for name in reversed(cls.made):
			frappe.delete_doc("Employee", name, force=1, ignore_permissions=True)
		for doctype, value in (("Employee Division", "Test Division"), ("Employee Programme", "Test Hybrid")):
			frappe.db.delete(doctype, {"name": value})
		frappe.db.commit()
		super().tearDownClass()

	@classmethod
	def _employee(cls, first: str) -> str:
		doc = frappe.get_doc(
			{
				"doctype": "Employee",
				"custom_payroll_group": "Staff",
				"first_name": f"Matrix {first}",
				"gender": "Female",
				"date_of_birth": "1990-01-01",
				"date_of_joining": "2020-01-01",
				"company": COMPANY,
				"department": cls.department,
				"status": "Active",
			}
		).insert(ignore_permissions=True)
		cls.made.append(doc.name)
		return doc.name

	def setUp(self):
		frappe.set_user("Administrator")
		fields = ("custom_hod", "reports_to", *(f"custom_approval_level_{n}" for n in range(1, 5)))
		for name in self.made:
			frappe.db.set_value("Employee", name, dict.fromkeys(fields), update_modified=False)
		frappe.db.set_value("Department", self.department, "custom_hod", None)

	# --- future.hr.hod

	def test_own_hod_first_then_department(self):
		frappe.db.set_value("Department", self.department, "custom_hod", self.other)
		self.assertEqual(hod.hod_of(self.staff), self.other)
		frappe.db.set_value("Employee", self.staff, "custom_hod", self.head)
		self.assertEqual(hod.hod_of(self.staff), self.head)
		self.assertEqual(goals.hods_of(self.staff)[0], self.head)
		self.assertIn(self.other, goals.hods_of(self.staff))

	def test_own_hod_marks_a_head_but_is_never_their_own(self):
		frappe.db.set_value("Employee", self.head, "custom_hod", self.head)
		self.assertTrue(hod.is_hod(self.head))
		self.assertTrue(resignation.is_hod(self.head))
		self.assertIsNone(hod.own_hod(self.head))
		self.assertEqual(hod.members([self.head]), set())

	def test_members_of_an_employee_hod(self):
		frappe.db.set_value("Employee", self.staff, "custom_hod", self.head)
		frappe.db.set_value("Employee", self.first, "custom_hod", self.head)
		self.assertEqual(hod.members([self.head]), {self.staff, self.first})
		self.assertIn(self.head, goals.hod_employees())

	def test_resignation_recommender_uses_employee_hod(self):
		user = frappe.db.get_value("Employee", {"user_id": ("is", "set"), "status": "Active"}, "user_id")
		holder = frappe.db.get_value("Employee", {"user_id": user})
		frappe.db.set_value("Employee", self.staff, "custom_hod", holder)
		_rm, hod_user, reasons = resignation.recommenders(self.staff)
		self.assertEqual(hod_user, user)
		self.assertNotIn("No HOD set for the department", reasons)

	# --- future.hr.approval_matrix

	def _row(self, employee, **cells):
		return {"New ID": employee, **cells}

	def _reset_staff(self):
		fields = ("custom_hod", "reports_to", "custom_division", "custom_function", "custom_programme")
		fields += tuple(f"custom_approval_level_{n}" for n in range(1, 5))
		for name in (self.staff, self.first, self.head):
			frappe.db.set_value("Employee", name, dict.fromkeys(fields), update_modified=False)
		for doctype, value in (("Employee Division", "Test Division"), ("Employee Programme", "Test Hybrid")):
			frappe.db.delete(doctype, {"name": value})

	def test_plan_reads_matrix_and_reports_problems(self):
		self._reset_staff()
		content = _sheet(
			[
				self._row(
					self.staff,
					**{
						"Hod ID": self.head,
						"RM ID": self.head,
						"L1 ID": self.first,
						"L2 ID": self.zonal,
						"Division": "Test Division",
						"Programme": "Test Hybrid",
						"Function": "NA",
					},
				),
				self._row(self.first, **{"L1 ID": self.first, "RM ID": "FTR99999"}),
				self._row(self.head, **{"Hod ID": self.head}),
				self._row("FTR99998", **{"RM ID": self.head}),
			]
		)
		result = approval_matrix.plan(content)
		changes = {c["employee"]: c["set"] for c in result["changes"]}
		self.assertEqual(
			{f: new for f, (_old, new) in changes[self.staff].items()},
			{
				"custom_hod": self.head,
				"reports_to": self.head,
				"custom_approval_level_1": self.first,
				"custom_approval_level_2": self.zonal,
				"custom_division": "Test Division",
				"custom_programme": "Test Hybrid",
			},
		)
		self.assertNotIn(self.first, changes)  # own L1 and unknown RM both left out: nothing to change
		self.assertEqual(changes[self.head], {"custom_hod": ["", self.head]})  # own HOD kept: a head
		self.assertEqual(result["skipped"], ["FTR99998"])
		self.assertEqual(len(result["problems"]), 2)
		self.assertEqual(
			result["new_masters"],
			{"Employee Division": ["Test Division"], "Employee Programme": ["Test Hybrid"]},
		)

	def test_apply_sets_matrix_and_empty_cell_clears_a_level(self):
		self._reset_staff()
		frappe.db.set_value("Employee", self.staff, "custom_approval_level_3", self.other)
		content = _sheet([self._row(self.staff, **{"RM ID": self.head, "L1 ID": self.first})])
		done = approval_matrix.apply_plan(approval_matrix.plan(content))
		self.assertEqual(done, {"applied": [self.staff], "failed": []})
		row = frappe.db.get_value(
			"Employee",
			self.staff,
			["reports_to", "custom_approval_level_1", "custom_approval_level_3"],
			as_dict=True,
		)
		self.assertEqual(
			(row.reports_to, row.custom_approval_level_1, row.custom_approval_level_3),
			(self.head, self.first, None),
		)
		# a second run changes nothing
		self.assertEqual(approval_matrix.plan(content)["changes"], [])

	def test_division_never_cleared_by_an_empty_cell(self):
		approval_matrix.apply_plan(
			approval_matrix.plan(_sheet([self._row(self.staff, Division="Test Division")]))
		)
		result = approval_matrix.plan(_sheet([self._row(self.staff, Division="")]))
		self.assertEqual(result["changes"], [])
		self.assertEqual(frappe.db.get_value("Employee", self.staff, "custom_division"), "Test Division")

	def test_only_hr_imports(self):
		frappe.set_user("Guest")
		with self.assertRaises(frappe.PermissionError):
			approval_matrix.import_matrix("/private/files/none.xlsx")


class TestOldChainSettingsLists(IntegrationTestCase):
	"""The patch that drops HR Admin / Team Lead also cleans them out of the Future HR Settings field lists
	(a stale name there made every save of the settings fail validation)."""

	def test_patch_replaces_old_fields_in_settings_lists(self):
		from future.patches import approval_levels_from_old_chain as patch

		frappe.db.set_single_value(
			"Future HR Settings",
			{
				"profile_request_blocklist": "status\ncustom_hr_admin\ncustom_team_lead\ncustom_hod\nuser_id",
				"employee_self_edit_fields": "cell_number\ncustom_team_lead",
			},
		)
		patch.fix_settings_lists()

		blocklist = frappe.db.get_single_value("Future HR Settings", "profile_request_blocklist").split("\n")
		self.assertEqual(
			blocklist,
			["status", "custom_hod", "custom_approval_level_1", "custom_approval_level_2",
			 "custom_approval_level_3", "custom_approval_level_4", "user_id"],
		)  # fmt: skip
		self.assertEqual(frappe.db.get_single_value("Future HR Settings", "employee_self_edit_fields"), "cell_number")
		frappe.get_doc("Future HR Settings").save()  # saves again
