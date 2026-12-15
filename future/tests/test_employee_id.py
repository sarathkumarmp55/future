import frappe
from frappe.tests import IntegrationTestCase

from future.hr.employee_id import (
	change_group,
	fill_groups_from_ids,
	group_id_check,
	preview_employee_id,
)

COMPANY = None


def _company():
	return frappe.db.get_value("Company", {}, "name", order_by="creation asc")


def _employee(group=None, name=None, first="Id Test"):
	doc = frappe.get_doc(
		{
			"doctype": "Employee",
			"first_name": first,
			"gender": "Female",
			"date_of_birth": "1995-05-05",
			"date_of_joining": "2026-01-01",
			"company": _company(),
			"status": "Active",
			"custom_payroll_group": group,
		}
	)
	if name:
		doc.name = name
		doc.flags.name_set = True
		frappe.flags.in_import = True
		try:
			doc.insert(ignore_permissions=True, ignore_mandatory=True, set_name=name)
		finally:
			frappe.flags.in_import = False
		return doc
	return doc.insert(ignore_permissions=True)


class TestEmployeeID(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		settings = frappe.get_single("Future HR Settings")
		settings.set("employee_id_series", [])
		# a letter per test: employees made by one test stay for the class (one transaction)
		self.tag = tag = "ABCDEFGHIJKLMN"[
			sorted(n for n in dir(self) if n.startswith("test_")).index(self._testMethodName)
		]
		for group, prefix in (
			("Staff", "ZF"),
			("Consultant", "ZC"),
			("Apprentice", "ZT"),
		):
			settings.append(
				"employee_id_series",
				{"payroll_group": group, "prefix": prefix + tag, "digits": 5},
			)
		settings.save()

	def test_new_employee_gets_the_groups_prefix_after_the_highest_id(self):
		_employee(name=f"ZF{self.tag}00375", first="Imported")
		first = _employee("Staff")
		self.assertEqual(first.name, f"ZF{self.tag}00376")
		self.assertEqual(first.employee, f"ZF{self.tag}00376")
		self.assertEqual(_employee("Staff").name, f"ZF{self.tag}00377")
		self.assertEqual(_employee("Consultant").name, f"ZC{self.tag}00001")
		self.assertEqual(_employee("Apprentice").name, f"ZT{self.tag}00001")

	def test_a_higher_imported_id_moves_the_number_on(self):
		self.assertEqual(_employee("Staff").name, f"ZF{self.tag}00001")
		_employee(name=f"ZF{self.tag}00500", first="Imported")
		self.assertEqual(_employee("Staff").name, f"ZF{self.tag}00501")

	def test_group_is_mandatory(self):
		with self.assertRaises(frappe.MandatoryError):
			_employee(None)

	def test_fill_groups_from_ids_only_fills_blanks(self):
		blank = _employee(name=f"ZC{self.tag}00042", first="Blank")
		frappe.db.set_value("Employee", blank.name, "custom_payroll_group", None)
		kept = _employee("Staff", name=f"ZT{self.tag}00042", first="Kept")
		fill_groups_from_ids()
		self.assertEqual(
			frappe.db.get_value("Employee", blank.name, "custom_payroll_group"),
			"Consultant",
		)
		self.assertEqual(frappe.db.get_value("Employee", kept.name, "custom_payroll_group"), "Staff")
		mismatch = {row["name"]: row["group_by_id"] for row in group_id_check()["mismatch"]}
		self.assertEqual(mismatch.get(kept.name), "Apprentice")

	def test_settings_reject_bad_rows(self):
		settings = frappe.get_single("Future HR Settings")
		settings.append(
			"employee_id_series",
			{"payroll_group": "Staff", "prefix": "XX", "digits": 5},
		)
		self.assertRaises(frappe.ValidationError, settings.save)
		settings.reload()
		settings.employee_id_series[0].prefix = "1AB"
		self.assertRaises(frappe.ValidationError, settings.save)
		settings.reload()
		settings.employee_id_series[0].digits = 2
		self.assertRaises(frappe.ValidationError, settings.save)

	def test_a_deleted_last_id_is_reused(self):
		_employee("Staff")
		last = _employee("Staff")
		self.assertEqual(last.name, f"ZF{self.tag}00002")
		frappe.delete_doc("Employee", last.name, ignore_permissions=True)
		self.assertEqual(_employee("Staff").name, f"ZF{self.tag}00002")

	def test_an_older_gap_is_not_reused(self):
		first = _employee("Staff")
		_employee("Staff")
		frappe.delete_doc("Employee", first.name, ignore_permissions=True)
		self.assertEqual(_employee("Staff").name, f"ZF{self.tag}00003")

	def test_preview_shows_the_next_id_without_using_it(self):
		_employee("Staff")
		self.assertEqual(preview_employee_id("Staff"), f"ZF{self.tag}00002")
		self.assertEqual(preview_employee_id("Staff"), f"ZF{self.tag}00002")
		self.assertEqual(_employee("Staff").name, f"ZF{self.tag}00002")
		self.assertIsNone(preview_employee_id("No Such Group"))

	def test_changing_the_group_renames_the_employee(self):
		wrong = _employee("Staff")
		new_name = change_group(wrong.name, "Apprentice")
		self.assertEqual(new_name, f"ZT{self.tag}00001")
		self.assertFalse(frappe.db.exists("Employee", wrong.name))
		row = frappe.db.get_value(
			"Employee",
			new_name,
			["custom_payroll_group", "employee", "custom_old_employee_code"],
			as_dict=True,
		)
		self.assertEqual(row.custom_payroll_group, "Apprentice")
		self.assertEqual(row.employee, new_name)
		self.assertEqual(row.custom_old_employee_code, wrong.name)
		# the freed Staff ID was the last one, so it is used again
		self.assertEqual(_employee("Staff").name, wrong.name)

	def test_change_group_keeps_an_existing_old_code_and_a_matching_id(self):
		emp = _employee("Staff")
		frappe.db.set_value("Employee", emp.name, "custom_old_employee_code", "LEGACY-7")
		new_name = change_group(emp.name, "Consultant")
		self.assertEqual(
			frappe.db.get_value("Employee", new_name, "custom_old_employee_code"),
			"LEGACY-7",
		)
		# already in that group's series: nothing to rename
		self.assertEqual(change_group(new_name, "Consultant"), new_name)

	def test_saving_a_new_group_directly_on_a_mismatched_id_is_refused(self):
		emp = frappe.get_doc("Employee", _employee("Staff").name)
		emp.custom_payroll_group = "Consultant"
		self.assertRaises(frappe.ValidationError, emp.save)
		# other edits to an employee whose ID does not match its group still save
		legacy = _employee("Apprentice", name=f"ZF{self.tag}00900", first="Legacy").name
		series = (frappe.get_meta("Employee").get_field("naming_series").options or "").split("\n")[0]
		frappe.db.set_value("Employee", legacy, "naming_series", series)
		legacy = frappe.get_doc("Employee", legacy)
		legacy.first_name = "Legacy Edited"
		legacy.save()

	def test_only_hr_may_change_the_group(self):
		emp = _employee("Staff")
		frappe.set_user("Guest")
		try:
			self.assertRaises(frappe.PermissionError, change_group, emp.name, "Apprentice")
		finally:
			frappe.set_user("Administrator")
