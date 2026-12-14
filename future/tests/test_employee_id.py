import frappe
from frappe.tests import IntegrationTestCase

from future.hr.employee_id import fill_groups_from_ids, group_id_check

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
		self.tag = tag = "ABCDEFGH"[sorted(n for n in dir(self) if n.startswith("test_")).index(self._testMethodName)]
		for group, prefix in (("Staff", "ZF"), ("Consultant", "ZC"), ("Apprentice", "ZT")):
			settings.append("employee_id_series", {"payroll_group": group, "prefix": prefix + tag, "digits": 5})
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
		self.assertEqual(frappe.db.get_value("Employee", blank.name, "custom_payroll_group"), "Consultant")
		self.assertEqual(frappe.db.get_value("Employee", kept.name, "custom_payroll_group"), "Staff")
		mismatch = {row["name"]: row["group_by_id"] for row in group_id_check()["mismatch"]}
		self.assertEqual(mismatch.get(kept.name), "Apprentice")

	def test_settings_reject_bad_rows(self):
		settings = frappe.get_single("Future HR Settings")
		settings.append("employee_id_series", {"payroll_group": "Staff", "prefix": "XX", "digits": 5})
		self.assertRaises(frappe.ValidationError, settings.save)
		settings.reload()
		settings.employee_id_series[0].prefix = "1AB"
		self.assertRaises(frappe.ValidationError, settings.save)
		settings.reload()
		settings.employee_id_series[0].digits = 2
		self.assertRaises(frappe.ValidationError, settings.save)
