"""Travel policy masters: the "Apply Travel Defaults" HR action and the Employee grade fill
(future.hr.travel). Every test runs inside a savepoint that is rolled back, so futuretest keeps its data."""

import json

import frappe
from frappe.tests import IntegrationTestCase

from future.hr.travel import defaults, policy

SETTINGS = policy.SETTINGS
MATCHED = "Zonal Coordinator"  # Annexure 1: Primary Management
MATCHED_UPPER = "SENIOR VICE PRESIDENT"  # Annexure 1: Senior Management, in other case
UNMATCHED = "ZZ Travel Unmapped Role"


def _designation(name):
	if not frappe.db.exists("Designation", name):
		frappe.get_doc({"doctype": "Designation", "designation_name": name}).insert(ignore_permissions=True)
	return frappe.db.get_value("Designation", name)  # the stored spelling


def _rows(parentfield, fields):
	return frappe.get_all(
		policy.TABLES[parentfield],
		filters={"parent": SETTINGS, "parenttype": SETTINGS, "parentfield": parentfield},
		fields=fields,
		order_by="idx asc",
	)


def _row(parentfield, **filters):
	rows = frappe.get_all(
		policy.TABLES[parentfield],
		filters={"parent": SETTINGS, "parenttype": SETTINGS, "parentfield": parentfield, **filters},
		fields=["*"],
	)
	return rows[0] if rows else None


def _add_row(parentfield, **values):
	idx = len(_rows(parentfield, ["name"])) + 1
	doc = frappe.get_doc(
		{
			"doctype": policy.TABLES[parentfield],
			"parent": SETTINGS,
			"parenttype": SETTINGS,
			"parentfield": parentfield,
			"idx": idx,
			**values,
		}
	)
	doc.db_insert()
	return doc.name


def _employee(designation, **values):
	doc = frappe.get_doc(
		{
			"doctype": "Employee",
			"first_name": "Travel",
			"last_name": "Grade",
			"gender": "Female",
			"date_of_birth": "1995-05-05",
			"date_of_joining": "2026-01-05",
			"company": frappe.db.get_value("Company", {}, "name", order_by="creation asc"),
			"status": "Active",
			"custom_payroll_group": "Staff",
			"designation": designation,
			**values,
		}
	)
	return doc.insert(ignore_permissions=True)


def _apply(dry_run=0):
	return defaults.apply_travel_defaults(dry_run=dry_run)


def _table(parentfield):
	out = []
	for row in _rows(parentfield, ["*"]):
		for key in ("name", "creation", "modified", "owner", "modified_by"):
			row.pop(key, None)
		out.append(json.dumps(row, default=str, sort_keys=True))
	return sorted(out)


def _state():
	"""What the action can change: settings rows, grades, claim types and their travel item."""
	return {
		"rows": {field: _table(field) for field in policy.TABLES},
		"grades": sorted(frappe.get_all("Employee Grade", pluck="name")),
		"types": sorted(
			(t.name, t.custom_travel_item or "")
			for t in frappe.get_all("Expense Claim Type", fields=["name", "custom_travel_item"])
		),
		"applied": frappe.db.get_single_value(SETTINGS, defaults.APPLIED_FIELD),
	}


class TestTravelDefaults(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.savepoint("travel_defaults_test")
		# a clean start: no travel rows, nothing remembered, the switch off
		for parentfield, child in policy.TABLES.items():
			frappe.db.delete(child, {"parent": SETTINGS, "parentfield": parentfield})
		frappe.db.set_single_value(SETTINGS, {defaults.APPLIED_FIELD: None, "travel_policy_enabled": 0})
		self.matched = _designation(MATCHED)
		self.matched_upper = _designation(MATCHED_UPPER)
		self.unmatched = _designation(UNMATCHED)
		frappe.clear_document_cache(SETTINGS, SETTINGS)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="travel_defaults_test")
		frappe.clear_document_cache(SETTINGS, SETTINGS)

	# -- dry run ---------------------------------------------------------------------------------

	def test_dry_run_changes_nothing(self):
		before = _state()
		result = _apply(dry_run=1)
		self.assertTrue(result["dry_run"])
		self.assertTrue(result["changes"])
		self.assertEqual(_state(), before)
		labels = {(c["doctype"], c["name"]) for c in result["changes"]}
		self.assertIn(("Employee Grade", policy.MIDDLE), labels)

	def test_dry_run_reports_unmatched_designations(self):
		result = _apply(dry_run=1)
		notes = " ".join(result["notes"])
		self.assertIn(UNMATCHED, notes)
		self.assertIn(UNMATCHED, defaults.unmatched_designations())
		self.assertNotIn(self.matched, defaults.unmatched_designations())

	def test_only_hr_may_apply(self):
		frappe.set_user("Guest")
		with self.assertRaises(frappe.PermissionError):
			_apply(dry_run=1)

	# -- apply -----------------------------------------------------------------------------------

	def test_apply_seeds_the_policy_tables(self):
		result = _apply()
		self.assertFalse(result["dry_run"])
		for grade in policy.GRADES:
			self.assertTrue(frappe.db.exists("Employee Grade", grade))
		da = _row("travel_da_rates", grade=policy.MIDDLE, city_category="C")
		self.assertEqual(da.amount, 800)
		self.assertEqual(_row("travel_da_rates", grade=policy.TOP, city_category="A").amount, 1500)
		self.assertEqual(_row("travel_hotel_limits", grade=policy.ASSOCIATES, city_category="C").amount, 1750)
		self.assertEqual(_row("travel_hotel_limits", grade=policy.TOP, city_category="A").amount, 8000)
		two = _row("travel_conveyance_rates", grade=policy.ASSOCIATES, vehicle="Two-Wheeler")
		self.assertEqual((two.rate, two.km_limit, two.odometer_required), (6, 50, 1))
		self.assertIsNone(_row("travel_conveyance_rates", grade=policy.ASSOCIATES, vehicle="Four-Wheeler"))
		four = _row("travel_conveyance_rates", grade=policy.PRIMARY, vehicle="Four-Wheeler")
		self.assertEqual((four.rate, four.km_limit, four.odometer_required), (10, 100, 1))
		top_four = _row("travel_conveyance_rates", grade=policy.TOP, vehicle="Four-Wheeler")
		self.assertEqual((top_four.rate, top_four.odometer_required), (12, 0))
		air = _row("travel_fare_entitlements", grade=policy.PRIMARY, mode="Air", travel_class="Economy")
		self.assertEqual(air.approval_required, 1)
		self.assertEqual(
			_row(
				"travel_fare_entitlements", grade=policy.MIDDLE, mode="Air", travel_class="Economy"
			).approval_required,
			0,
		)
		self.assertIsNone(
			_row("travel_fare_entitlements", grade=policy.MIDDLE, mode="Rail", travel_class="AC 1-Tier")
		)
		self.assertEqual(_row("travel_city_categories", city="Kochi").category, "B")
		self.assertEqual(_row("travel_city_categories", city="Bengaluru").category, "A")
		advance = [
			r.level
			for r in _rows("travel_approval_matrix", ["nature", "level"])
			if r.nature == "Travel Advance"
		]
		self.assertEqual(advance, ["Department Head", "HR Head", "Finance Head"])
		self.assertEqual(_row("travel_designation_grades", designation=self.matched).grade, policy.PRIMARY)
		self.assertEqual(_row("travel_designation_grades", designation=self.matched_upper).grade, policy.TOP)
		self.assertIsNone(_row("travel_designation_grades", designation=self.unmatched))
		for item, name in policy.CLAIM_TYPES.items():
			self.assertEqual(frappe.db.get_value("Expense Claim Type", name, "custom_travel_item"), item)
		# remembered, and an audit note on the settings' timeline
		self.assertIn("Employee Grade", frappe.db.get_single_value(SETTINGS, defaults.APPLIED_FIELD))
		comment = frappe.get_all(
			"Comment",
			filters={"reference_doctype": SETTINGS, "content": ("like", "%Applied travel policy defaults%")},
			pluck="content",
		)
		self.assertTrue(comment and UNMATCHED in comment[0])

	def test_second_apply_changes_nothing(self):
		_apply()
		after_first = _state()
		again = _apply(dry_run=1)
		self.assertEqual(again["changes"], [])
		self.assertEqual(_apply()["changes"], [])
		self.assertEqual(_state(), after_first)

	def test_never_overwrites_hr_values(self):
		# HR's own value before the first apply
		_add_row("travel_da_rates", grade=None, city_category="C", amount=0)  # a blank row is ignored
		frappe.get_doc({"doctype": "Employee Grade", "__newname": policy.MIDDLE}).insert()
		_add_row("travel_da_rates", grade=policy.MIDDLE, city_category="C", amount=900)
		_add_row("travel_approval_matrix", nature="Local Conveyance", level="HR Head")
		_add_row("travel_designation_grades", designation=self.matched, grade=policy.MIDDLE)
		result = _apply()
		self.assertEqual(_row("travel_da_rates", grade=policy.MIDDLE, city_category="C").amount, 900)
		self.assertIn(("Travel DA Rate", "amount"), {(k["doctype"], k["field"]) for k in result["kept"]})
		local = [
			r.level
			for r in _rows("travel_approval_matrix", ["nature", "level"])
			if r.nature == "Local Conveyance"
		]
		self.assertEqual(local, ["HR Head"])
		self.assertEqual(_row("travel_designation_grades", designation=self.matched).grade, policy.MIDDLE)

		# HR changes a seeded value and deletes a seeded row and grade: none of it comes back
		hotel = _row("travel_hotel_limits", grade=policy.TOP, city_category="A")
		frappe.db.set_value("Travel Hotel Limit", hotel.name, "amount", 9000)
		city = _row("travel_city_categories", city="Kochi")
		frappe.db.delete("Travel City Category", city.name)
		frappe.db.delete("Travel DA Rate", {"grade": policy.ASSOCIATES})
		frappe.db.delete("Travel Hotel Limit", {"grade": policy.ASSOCIATES})
		frappe.db.delete("Travel Conveyance Rate", {"grade": policy.ASSOCIATES})
		frappe.db.delete("Travel Fare Entitlement", {"grade": policy.ASSOCIATES})
		frappe.delete_doc("Employee Grade", policy.ASSOCIATES, force=True)
		frappe.db.set_value("Expense Claim Type", policy.CLAIM_TYPES["Hotel"], "custom_travel_item", "")
		frappe.clear_document_cache(SETTINGS, SETTINGS)

		again = _apply()
		self.assertEqual(again["changes"], [])
		self.assertEqual(_row("travel_hotel_limits", grade=policy.TOP, city_category="A").amount, 9000)
		self.assertIsNone(_row("travel_city_categories", city="Kochi"))
		self.assertFalse(frappe.db.exists("Employee Grade", policy.ASSOCIATES))
		self.assertFalse(
			frappe.db.get_value("Expense Claim Type", policy.CLAIM_TYPES["Hotel"], "custom_travel_item")
		)
		kept = {(k["doctype"], k["name"]) for k in again["kept"]}
		self.assertIn(("Employee Grade", policy.ASSOCIATES), kept)

	def test_existing_travel_claim_type_is_used(self):
		frappe.get_doc(
			{
				"doctype": "Expense Claim Type",
				"expense_type": "ZZ Travel Lodging",
				"custom_travel_item": "Hotel",
			}
		).insert()
		_apply()
		self.assertFalse(frappe.db.exists("Expense Claim Type", policy.CLAIM_TYPES["Hotel"]))

	def test_blank_claim_type_of_the_policy_name_is_marked(self):
		name = policy.CLAIM_TYPES["Fare"]
		if not frappe.db.exists("Expense Claim Type", name):
			frappe.get_doc({"doctype": "Expense Claim Type", "expense_type": name}).insert()
		frappe.db.set_value("Expense Claim Type", name, "custom_travel_item", "")
		result = _apply()
		self.assertEqual(frappe.db.get_value("Expense Claim Type", name, "custom_travel_item"), "Fare")
		self.assertIn(
			("Expense Claim Type", name, "custom_travel_item"),
			{(c["doctype"], c["name"], c["field"]) for c in result["changes"]},
		)

	# -- Employee grade from designation ---------------------------------------------------------

	def test_grade_filled_only_when_switch_on(self):
		_apply()
		off = _employee(self.matched)
		self.assertFalse(off.grade)  # switch off: nothing changes

		frappe.db.set_single_value(SETTINGS, "travel_policy_enabled", 1)
		frappe.clear_document_cache(SETTINGS, SETTINGS)
		off.reload()
		off.save(ignore_permissions=True)
		self.assertEqual(off.grade, policy.PRIMARY)
		self.assertEqual(_employee(self.matched).grade, policy.PRIMARY)
		hr_set = _employee(self.matched, grade=policy.MIDDLE)
		self.assertEqual(hr_set.grade, policy.MIDDLE)  # HR's grade is kept
		self.assertFalse(_employee(self.unmatched).grade)

	def test_settings_form_cannot_forge_applied_list(self):
		_apply()
		stored = frappe.db.get_single_value(SETTINGS, defaults.APPLIED_FIELD)
		doc = frappe.get_doc(SETTINGS)
		doc.set(defaults.APPLIED_FIELD, "[]")
		doc.run_method("validate")
		self.assertEqual(doc.get(defaults.APPLIED_FIELD), stored)

	def test_switch_defaults_to_off(self):
		df = frappe.get_meta(SETTINGS).get_field("travel_policy_enabled")
		self.assertEqual(str(df.default), "0")
		for fieldname in ("custom_regular_traveller", "custom_vehicle_approved"):
			self.assertTrue(frappe.get_meta("Employee").has_field(fieldname))
		self.assertTrue(frappe.get_meta("Department").has_field("custom_director"))
		self.assertTrue(frappe.get_meta("Expense Claim Type").has_field("custom_travel_item"))
