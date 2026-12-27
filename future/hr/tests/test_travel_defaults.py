"""Travel policy masters: the "Apply Travel Defaults" HR action and the Employee grade fill
(future.hr.travel). Every test runs inside a savepoint that is rolled back, so futuretest keeps its data."""

import json

import frappe
from frappe.tests import IntegrationTestCase

from future.hr.travel import defaults, policy, policy_data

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
		# a site that already applied the defaults (demo data) has the grades and claim types: drop them
		# inside the savepoint, so every test starts as on a new site
		frappe.db.delete("Employee Grade", {"name": ("in", policy.GRADES)})
		frappe.db.delete("Expense Claim Account", {"parent": ("in", list(policy.CLAIM_TYPES.values()))})
		frappe.db.delete("Expense Claim Type", {"name": ("in", list(policy.CLAIM_TYPES.values()))})
		frappe.db.set_value(
			"Expense Claim Type", {"custom_travel_item": ("is", "set")}, "custom_travel_item", None
		)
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

	def test_employee_role_user_is_refused(self):
		email = "zz.travel.employee@example.com"
		if not frappe.db.exists("User", email):
			user = frappe.get_doc(
				{"doctype": "User", "email": email, "first_name": "ZZ Travel", "send_welcome_email": 0}
			)
			user.append("roles", {"role": "Employee"})
			user.insert(ignore_permissions=True)
		self.assertNotIn("HR Manager", frappe.get_roles(email))
		frappe.set_user(email)
		with self.assertRaises(frappe.PermissionError):
			_apply(dry_run=1)
		with self.assertRaises(frappe.PermissionError):
			_apply(dry_run=0)
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.count(policy.TABLES["travel_da_rates"]), 0)

	def test_seeded_tables_equal_the_policy(self):
		"""Every seeded row, and only those, against the PDF's values in policy_data."""
		_apply()
		pd = policy_data
		cats = pd.CITY_CATEGORIES

		def rows(field, fields):
			return {tuple(r[f] for f in fields) for r in _rows(field, fields)}

		self.assertEqual(
			rows("travel_city_categories", ["city", "category"]),
			{(city, cat) for cat, entries in pd.CITIES.items() for entry in entries for city in entry},
		)
		self.assertEqual(
			rows("travel_conveyance_rates", ["grade", "vehicle", "rate", "km_limit", "odometer_required"]),
			set(pd.CONVEYANCE),
		)
		self.assertEqual(
			rows("travel_da_rates", ["grade", "city_category", "amount"]),
			{(g, c, a) for g, amounts in pd.DA.items() for c, a in zip(cats, amounts, strict=True)},
		)
		self.assertEqual(
			rows("travel_hotel_limits", ["grade", "city_category", "amount"]),
			{(g, c, a) for g, amounts in pd.HOTEL.items() for c, a in zip(cats, amounts, strict=True)},
		)
		expected_fares = {
			(
				g,
				mode,
				cls,
				int((g, mode, cls) in pd.FARE_APPROVAL),
				int((g, mode) in pd.FARE_NO_VANDE_BHARAT),
				pd.FARE_REMARKS.get((g, mode)) or None,
			)
			for g, modes in pd.FARES.items()
			for mode, classes in modes.items()
			for cls in classes
		}
		seeded = {
			(g, m, c, a, v, r or None)
			for g, m, c, a, v, r in rows(
				"travel_fare_entitlements",
				["grade", "mode", "travel_class", "approval_required", "exclude_vande_bharat", "remarks"],
			)
		}
		self.assertEqual(seeded, expected_fares)
		matrix = [(r.nature, r.level) for r in _rows("travel_approval_matrix", ["nature", "level"])]
		self.assertEqual(matrix, [(n, lv) for n, levels in pd.APPROVALS.items() for lv in levels])
		designations = frappe.get_all("Designation", pluck="name")
		self.assertEqual(
			rows("travel_designation_grades", ["designation", "grade"]),
			{(d, defaults.annexure_grade(d)) for d in designations if defaults.annexure_grade(d)},
		)

	def test_fare_classes_are_cumulative_and_canonical(self):
		_apply()
		fares = {
			(r.grade, r.mode, r.travel_class)
			for r in _rows("travel_fare_entitlements", ["grade", "mode", "travel_class"])
		}
		self.assertIn((policy.TOP, "Air", "Premium Economy"), fares)
		self.assertNotIn((policy.MIDDLE, "Air", "Premium Economy"), fares)
		self.assertIn((policy.PRIMARY, "Rail", "AC Chair Car"), fares)
		self.assertIn((policy.ASSOCIATES, "Rail", "Second Sitting / General"), fares)
		self.assertNotIn((policy.ASSOCIATES, "Rail", "AC Chair Car"), fares)
		for _g, mode, cls in fares:
			self.assertIn(cls, policy_data.FARE_CLASSES[mode])
		chair = _row(
			"travel_fare_entitlements", grade=policy.PRIMARY, mode="Rail", travel_class="AC Chair Car"
		)
		self.assertEqual(chair.remarks, policy_data.NO_VANDE_BHARAT)

	def test_plural_designations_match(self):
		for name in ("Senior Associates", "Senior Executives", "Team Leads"):
			self.assertEqual(defaults.annexure_grade(name), policy.ASSOCIATES)
		self.assertEqual(defaults.annexure_grade("  team   LEAD "), policy.ASSOCIATES)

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

	def test_hr_zero_is_kept(self):
		"""Ruling TR-3: a deliberate 0 on an existing row is HR's value (km limit 0 = no limit)."""
		frappe.get_doc({"doctype": "Employee Grade", "__newname": policy.TOP}).insert()
		_add_row("travel_conveyance_rates", grade=policy.TOP, vehicle="Four-Wheeler", rate=12, km_limit=0)
		_add_row("travel_da_rates", grade=policy.TOP, city_category="A", amount=0)
		result = _apply()
		row = _row("travel_conveyance_rates", grade=policy.TOP, vehicle="Four-Wheeler")
		self.assertEqual(row.km_limit, 0)
		self.assertEqual(_row("travel_da_rates", grade=policy.TOP, city_category="A").amount, 0)
		kept = {(k["doctype"], k["name"], k["field"]) for k in result["kept"]}
		self.assertIn(("Travel Conveyance Rate", f"{policy.TOP} / Four-Wheeler", "km_limit"), kept)
		self.assertIn(("Travel DA Rate", f"{policy.TOP} / A", "amount"), kept)
		changed = {(c["doctype"], c["field"]) for c in result["changes"] if c["action"] == "set"}
		self.assertNotIn(("Travel Conveyance Rate", "km_limit"), changed)
		self.assertNotIn(("Travel DA Rate", "amount"), changed)

	def test_missing_value_is_filled(self):
		"""Only None / "" is missing: a row HR added without a grade gets the designation's grade. (Number
		columns are NOT NULL DEFAULT 0 in the database, so a number is never missing: its 0 is kept.)"""
		_add_row("travel_designation_grades", designation=self.matched, grade=None)
		result = _apply()
		self.assertEqual(_row("travel_designation_grades", designation=self.matched).grade, policy.PRIMARY)
		self.assertIn(
			("Travel Designation Grade", self.matched, "grade"),
			{(c["doctype"], c["name"], c["field"]) for c in result["changes"] if c["action"] == "set"},
		)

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

	def test_da_rules_seeded_and_hr_values_kept(self):
		"""Ruling TR-5: the DA hours and meal shares are settings; a value never stored is filled, a stored
		one (0 included) is HR's."""
		fields = tuple(policy_data.DA_RULES)
		frappe.db.delete("Singles", {"doctype": SETTINGS, "field": ("in", fields)})
		frappe.db.set_single_value(SETTINGS, "travel_meal_lunch_pct", 0)  # HR: no cut for lunch
		result = _apply()
		for field, value in policy_data.DA_RULES.items():
			expected = 0 if field == "travel_meal_lunch_pct" else value
			self.assertEqual(frappe.db.get_single_value(SETTINGS, field), expected, field)
		changed = {c["field"] for c in result["changes"] if c["doctype"] == SETTINGS}
		self.assertEqual(changed, set(fields) - {"travel_meal_lunch_pct"})
		kept = {k["field"] for k in result["kept"] if k["doctype"] == SETTINGS}
		self.assertEqual(kept, {"travel_meal_lunch_pct"})
		# HR clears a value the action applied: it is not filled again
		frappe.db.delete("Singles", {"doctype": SETTINGS, "field": "travel_meal_dinner_pct"})
		again = _apply()
		self.assertNotIn("travel_meal_dinner_pct", {c["field"] for c in again["changes"]})
		self.assertIn("travel_meal_dinner_pct", {k["field"] for k in again["kept"]})
		self.assertIn("travel_da_half_day_hours", policy.SETTINGS_FIELDS)  # after_migrate stores it

	def test_odometer_limit_seeded(self):
		"""TR-43: the odometer photo limit is seeded 8 when empty or 0 (0 means "not set": the server uses
		8 anyway); a value HR set is kept; a dry run changes nothing."""
		field = policy.ODOMETER_MB_FIELD
		self.assertIn(field, policy.SETTINGS_FIELDS)  # after_migrate stores the default
		self.assertEqual(str(frappe.get_meta(SETTINGS).get_field(field).default), "8")
		for unset in (None, 0):
			with self.subTest(unset):
				frappe.db.delete("Singles", {"doctype": SETTINGS, "field": field})
				frappe.db.set_single_value(SETTINGS, defaults.APPLIED_FIELD, None)
				if unset is not None:
					frappe.db.set_single_value(SETTINGS, field, unset)
				dry = _apply(dry_run=1)
				self.assertIn(field, {c["field"] for c in dry["changes"] if c["doctype"] == SETTINGS})
				self.assertIn(frappe.db.get_single_value(SETTINGS, field), (None, 0))
				_apply()
				self.assertEqual(frappe.db.get_single_value(SETTINGS, field), 8)
		frappe.db.set_single_value(SETTINGS, field, 5)  # HR's
		result = _apply()
		self.assertEqual(frappe.db.get_single_value(SETTINGS, field), 5)
		self.assertIn(field, {k["field"] for k in result["kept"] if k["doctype"] == SETTINGS})

	def test_switch_defaults_to_off(self):
		df = frappe.get_meta(SETTINGS).get_field("travel_policy_enabled")
		self.assertEqual(str(df.default), "0")
		for fieldname in ("custom_regular_traveller", "custom_vehicle_approved"):
			self.assertTrue(frappe.get_meta("Employee").has_field(fieldname))
		self.assertTrue(frappe.get_meta("Department").has_field("custom_director"))
		self.assertTrue(frappe.get_meta("Expense Claim Type").has_field("custom_travel_item"))
