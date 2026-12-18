"""The travel engine (future.hr.travel.engine): pricing each travel line from the settings tables.

Every test seeds the tables with Apply Travel Defaults inside a savepoint that is rolled back, so
futuretest keeps its data. The expected numbers come from the policy data (policy_data), the engine
reads only the settings tables."""

import frappe
from frappe.tests import IntegrationTestCase

from future.hr.travel import defaults, engine, policy, policy_data
from future.hr.travel.policy import ASSOCIATES, MIDDLE, PRIMARY, TOP

SETTINGS = policy.SETTINGS
CATEGORY_CITY = {"A": "Bengaluru", "B": "Kochi", "C": "Ooty"}
INLAND = 120  # one-way km from the reporting location: an inland trip


def _row(parentfield, **filters):
	return frappe.get_all(
		policy.TABLES[parentfield],
		filters={"parent": SETTINGS, "parentfield": parentfield, **filters},
		pluck="name",
	)[0]


def _set_row(parentfield, values, **filters):
	frappe.db.set_value(policy.TABLES[parentfield], _row(parentfield, **filters), values)
	engine.clear_cache()


class TestTravelEngine(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.savepoint("travel_engine_test")
		for parentfield, child in policy.TABLES.items():
			frappe.db.delete(child, {"parent": SETTINGS, "parentfield": parentfield})
		frappe.db.set_single_value(SETTINGS, {defaults.APPLIED_FIELD: None})
		defaults.apply_travel_defaults(dry_run=0)
		frappe.clear_document_cache(SETTINGS, SETTINGS)
		engine.clear_cache()

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="travel_engine_test")
		frappe.clear_document_cache(SETTINGS, SETTINGS)
		engine.clear_cache()

	def quote(self, grade, item, **data):
		return engine.quote({"grade": grade}, item, data)

	# -- grade and city --------------------------------------------------------------------------

	def test_grade_of_uses_employee_grade_then_designation(self):
		designation = "ZZ Travel Engine Role"
		if not frappe.db.exists("Designation", designation):
			frappe.get_doc({"doctype": "Designation", "designation_name": designation}).insert()
		frappe.get_doc(
			{
				"doctype": policy.TABLES["travel_designation_grades"],
				"parent": SETTINGS,
				"parenttype": SETTINGS,
				"parentfield": "travel_designation_grades",
				"idx": 999,
				"designation": designation,
				"grade": PRIMARY,
			}
		).db_insert()
		employee = frappe.get_doc(
			{
				"doctype": "Employee",
				"first_name": "Travel",
				"last_name": "Engine",
				"gender": "Female",
				"date_of_birth": "1995-05-05",
				"date_of_joining": "2026-01-05",
				"company": frappe.db.get_value("Company", {}, "name", order_by="creation asc"),
				"status": "Active",
				"custom_payroll_group": "Staff",
				"designation": designation,
			}
		).insert(ignore_permissions=True)
		frappe.db.set_value("Employee", employee.name, "grade", None)
		self.assertEqual(engine.grade_of(employee.name), PRIMARY)  # from the designation
		frappe.db.set_value("Employee", employee.name, "grade", TOP)
		self.assertEqual(engine.grade_of(employee.name), TOP)  # HR's grade wins
		self.assertEqual(engine.grade_of({"grade": MIDDLE}), MIDDLE)
		self.assertIsNone(engine.grade_of({"designation": "ZZ No Such Role"}))

	def test_city_category_from_table_and_aliases_else_c(self):
		self.assertEqual(engine.city_category("Bengaluru"), "A")
		self.assertEqual(engine.city_category("  bangalore "), "A")
		self.assertEqual(engine.city_category("Navi Mumbai"), "A")
		self.assertEqual(engine.city_category("KOCHI"), "B")
		self.assertEqual(engine.city_category("Ooty"), "C")
		self.assertIsNone(engine.city_category(""))
		_set_row("travel_city_categories", {"category": "B"}, city="Pune")
		self.assertEqual(engine.city_category("Pune"), "B")  # HR's table, not the policy

	def test_no_grade_needs_exception(self):
		result = engine.quote({}, "Daily Allowance", {"city": "Kochi", "distance_km": INLAND})
		self.assertTrue(result["needs_exception"])
		self.assertEqual(result["policy_amount"], 0)
		self.assertIn("no travel grade", " ".join(result["reasons"]))

	def test_unknown_item_raises(self):
		with self.assertRaises(ValueError):
			self.quote(MIDDLE, "Other", amount=100)

	# -- own vehicle -----------------------------------------------------------------------------

	def test_own_vehicle_rates_from_policy_table(self):
		for grade, vehicle, rate, km_limit, odometer in policy_data.CONVEYANCE:
			with self.subTest(grade=grade, vehicle=vehicle):
				result = self.quote(
					grade,
					"Own Vehicle",
					vehicle=vehicle,
					km=10,
					amount=10 * rate,
					vehicle_approved=1,
					odometer_start="/f/a.jpg",
					odometer_end="/f/b.jpg",
				)
				self.assertEqual(result["policy_amount"], 10 * rate)
				self.assertEqual(result["unit"], "km")
				self.assertEqual(result["limits"]["rate"], rate)
				self.assertEqual(result["limits"]["km_limit"], km_limit)
				self.assertEqual(result["limits"]["odometer_required"], bool(odometer))
				self.assertFalse(result["needs_exception"], result["reasons"])

	def test_own_vehicle_km_limit_per_day(self):
		base = {"vehicle": "Two-Wheeler", "vehicle_approved": 1}
		result = self.quote(TOP, "Own Vehicle", km=60, amount=420, **base)
		self.assertEqual(result["policy_amount"], 350)  # 50 km × ₹7
		self.assertTrue(result["needs_exception"])
		self.assertIn("50 km", " ".join(result["reasons"]))
		# two calendar days: 100 km allowed
		result = self.quote(
			TOP,
			"Own Vehicle",
			km=90,
			amount=630,
			trip_start="2026-12-01 09:00:00",
			trip_end="2026-12-02 18:00:00",
			**base,
		)
		self.assertEqual(result["policy_amount"], 630)
		self.assertFalse(result["needs_exception"], result["reasons"])
		result = self.quote(
			TOP, "Own Vehicle", vehicle="Four-Wheeler", km=100, amount=1200, vehicle_approved=1
		)
		self.assertFalse(result["needs_exception"], result["reasons"])

	def test_own_vehicle_needs_prior_approval(self):
		result = self.quote(TOP, "Own Vehicle", vehicle="Two-Wheeler", km=10, amount=70)
		self.assertTrue(result["needs_exception"])
		self.assertIn("prior approval", " ".join(result["reasons"]))
		# TR-8: a missing permission pays 0 until the exception is approved
		self.assertEqual(result["policy_amount"], 0)
		self.assertEqual(result["limits"]["amount_if_approved"], 70)

	def test_own_vehicle_odometer_photos_required(self):
		base = {"vehicle": "Two-Wheeler", "km": 10, "vehicle_approved": 1}
		result = self.quote(MIDDLE, "Own Vehicle", amount=50, odometer_start="/f/a.jpg", **base)
		self.assertTrue(result["needs_exception"])
		self.assertIn("odometer", " ".join(result["reasons"]).lower())
		self.assertEqual(result["policy_amount"], 0)
		self.assertEqual(result["limits"]["amount_if_approved"], 50)
		self.assertFalse(self.quote(TOP, "Own Vehicle", amount=70, **base)["needs_exception"])

	def test_own_vehicle_multi_day_partial_days(self):
		# 20:00 to 08:00 the next day: two calendar days, 100 km allowed on a two-wheeler
		base = {"vehicle": "Two-Wheeler", "vehicle_approved": 1, "trip_start": "2026-12-01 20:00:00"}
		result = self.quote(TOP, "Own Vehicle", km=90, amount=630, trip_end="2026-12-02 08:00:00", **base)
		self.assertEqual(result["limits"]["days"], 2)
		self.assertEqual(result["policy_amount"], 630)
		self.assertFalse(result["needs_exception"], result["reasons"])
		# ending at midnight: one day only, so the cap is 50 km (an amount limit: the cap is kept)
		result = self.quote(TOP, "Own Vehicle", km=90, amount=630, trip_end="2026-12-02 00:00:00", **base)
		self.assertEqual(result["limits"]["days"], 1)
		self.assertEqual(result["policy_amount"], 350)
		self.assertNotIn("amount_if_approved", result["limits"])
		self.assertTrue(result["needs_exception"])

	def test_own_vehicle_invalid_dates_need_exception(self):
		result = self.quote(
			TOP,
			"Own Vehicle",
			vehicle="Two-Wheeler",
			km=10,
			amount=70,
			vehicle_approved=1,
			trip_start="2026-12-02 09:00:00",
			trip_end="2026-12-01 09:00:00",
		)
		self.assertTrue(result["needs_exception"])
		self.assertEqual(result["policy_amount"], 0)
		self.assertEqual(result["limits"]["amount_if_approved"], 70)

	def test_vehicle_and_category_input_normalised(self):
		result = self.quote(TOP, "Own Vehicle", vehicle=" two-wheeler ", km=10, amount=70, vehicle_approved=1)
		self.assertEqual(result["policy_amount"], 70)
		self.assertFalse(result["needs_exception"], result["reasons"])
		result = self.quote(MIDDLE, "Hotel", city_category=" b ", distance_km=INLAND, nights=1, amount=3000)
		self.assertEqual(result["limits"]["city_category"], "B")
		self.assertFalse(result["needs_exception"], result["reasons"])

	def test_own_vehicle_no_rate_for_grade(self):
		result = self.quote(ASSOCIATES, "Own Vehicle", vehicle="Four-Wheeler", km=10, vehicle_approved=1)
		self.assertEqual(result["policy_amount"], 0)
		self.assertTrue(result["needs_exception"])
		self.assertIn("Four-Wheeler", " ".join(result["reasons"]))

	# -- public transport, parking & toll --------------------------------------------------------

	def test_public_transport_actuals_up_to_10_km(self):
		result = self.quote(ASSOCIATES, "Public Transport", km=10, amount=180.5)
		self.assertEqual(result["policy_amount"], 180.5)
		self.assertFalse(result["needs_exception"], result["reasons"])
		result = self.quote(ASSOCIATES, "Public Transport", km=10.5, amount=190)
		self.assertTrue(result["needs_exception"])
		self.assertIn("10 km", " ".join(result["reasons"]))
		self.assertEqual(result["policy_amount"], 0)  # TR-8: prior approval needed
		self.assertEqual(result["limits"]["amount_if_approved"], 190)
		result = self.quote(ASSOCIATES, "Public Transport", amount=190)  # no km
		self.assertTrue(result["needs_exception"])
		self.assertEqual(result["policy_amount"], 0)
		frappe.db.set_single_value(SETTINGS, "travel_public_transport_km", 15)
		engine.clear_cache()
		self.assertFalse(self.quote(ASSOCIATES, "Public Transport", km=12, amount=190)["needs_exception"])

	def test_parking_toll_actuals(self):
		result = self.quote(PRIMARY, "Parking & Toll", amount=245.75)
		self.assertEqual(result["policy_amount"], 245.75)
		self.assertEqual(result["unit"], "actuals")
		self.assertFalse(result["needs_exception"])

	# -- daily allowance -------------------------------------------------------------------------

	def test_da_rates_from_policy_table(self):
		for grade, amounts in policy_data.DA.items():
			for category, amount in zip(policy_data.CITY_CATEGORIES, amounts, strict=True):
				with self.subTest(grade=grade, category=category):
					result = self.quote(
						grade,
						"Daily Allowance",
						city=CATEGORY_CITY[category],
						distance_km=INLAND,
						trip_start="2026-12-01 06:00:00",
						trip_end="2026-12-01 20:00:00",
					)
					self.assertEqual(result["policy_amount"], amount)
					self.assertEqual(result["limits"]["daily"], amount)
					self.assertEqual(result["limits"]["city_category"], category)
					self.assertEqual(result["unit"], "day")

	def test_da_hours_rule(self):
		cases = (
			("2026-12-01 09:00:00", "2026-12-01 14:59:00", 0),  # under 6 hours: nil
			("2026-12-01 09:00:00", "2026-12-01 15:00:00", 500),  # 6 hours: half
			("2026-12-01 09:00:00", "2026-12-01 20:59:00", 500),  # under 12 hours: half
			("2026-12-01 09:00:00", "2026-12-01 21:00:00", 1000),  # 12 hours: full
		)
		for start, end, expected in cases:
			with self.subTest(start=start, end=end):
				result = self.quote(
					MIDDLE,
					"Daily Allowance",
					city="Kochi",
					distance_km=INLAND,
					trip_start=start,
					trip_end=end,
				)
				self.assertEqual(result["policy_amount"], expected)

	def test_da_calendar_day_split_with_meals(self):
		# Middle Management in Kochi (B): ₹1,000 a day
		base = {"city": "Kochi", "distance_km": INLAND}
		# across midnight: 6 h on the first day (half), 5 h on the second (nil)
		result = self.quote(
			MIDDLE,
			"Daily Allowance",
			trip_start="2026-12-01 18:00:00",
			trip_end="2026-12-02 05:00:00",
			**base,
		)
		self.assertEqual(result["policy_amount"], 500)
		self.assertEqual([d["hours"] for d in result["limits"]["days"]], [6, 5])
		self.assertEqual([d["amount"] for d in result["limits"]["days"]], [500, 0])

		# three calendar days: 4 h (nil), 24 h (full, lunch given), 9 h (half, breakfast given)
		trip = {"trip_start": "2026-12-01 20:00:00", "trip_end": "2026-12-03 09:00:00", **base}
		result = self.quote(MIDDLE, "Daily Allowance", **trip)
		self.assertEqual(result["policy_amount"], 1500)
		result = self.quote(
			MIDDLE,
			"Daily Allowance",
			meals={"2026-12-02": ["Lunch"], "2026-12-03": ["Breakfast"]},
			amount=1500,
			**trip,
		)
		days = result["limits"]["days"]
		self.assertEqual([d["date"] for d in days], ["2026-12-01", "2026-12-02", "2026-12-03"])
		self.assertEqual([d["share"] for d in days], [0, 1, 0.5])
		self.assertEqual([d["amount"] for d in days], [0, 600, 400])  # less 40 %, less 20 %
		self.assertEqual(result["policy_amount"], 1000)
		self.assertTrue(result["needs_exception"])  # claimed 1,500 over the policy 1,000
		self.assertIn("1,000", " ".join(result["reasons"]))

		# meals given every day (a list): all three meals = no DA that day
		result = self.quote(MIDDLE, "Daily Allowance", meals=["Breakfast", "Lunch", "Dinner"], **trip)
		self.assertEqual(result["policy_amount"], 0)
		result = self.quote(MIDDLE, "Daily Allowance", meals=["dinner"], **trip)
		self.assertEqual(result["policy_amount"], 900)  # 600 + 300

	def test_da_local_trip_nil(self):
		trip = {"city": "Kochi", "trip_start": "2026-12-01 06:00:00", "trip_end": "2026-12-01 20:00:00"}
		result = self.quote(MIDDLE, "Daily Allowance", distance_km=50, amount=1000, **trip)
		self.assertEqual(result["policy_amount"], 0)
		self.assertTrue(result["needs_exception"])
		self.assertIn("local trip", " ".join(result["reasons"]).lower())
		self.assertEqual(
			self.quote(MIDDLE, "Daily Allowance", distance_km=50.5, **trip)["policy_amount"], 1000
		)
		result = self.quote(MIDDLE, "Daily Allowance", **trip)  # distance not given
		self.assertTrue(result["needs_exception"])
		self.assertIn("distance", " ".join(result["reasons"]).lower())
		self.assertEqual(result["policy_amount"], 0)
		self.assertEqual(result["limits"]["amount_if_approved"], 1000)

	def test_da_needs_trip_times(self):
		result = self.quote(MIDDLE, "Daily Allowance", city="Kochi", distance_km=INLAND, amount=1000)
		self.assertEqual(result["policy_amount"], 0)
		self.assertTrue(result["needs_exception"])
		result = self.quote(
			MIDDLE,
			"Daily Allowance",
			city="Kochi",
			distance_km=INLAND,
			trip_start="2026-12-02 09:00:00",
			trip_end="2026-12-01 09:00:00",
		)
		self.assertTrue(result["needs_exception"])

	def test_da_trip_ending_at_midnight_adds_no_day(self):
		result = self.quote(
			MIDDLE,
			"Daily Allowance",
			city="Kochi",
			distance_km=INLAND,
			trip_start="2026-12-01 10:00:00",
			trip_end="2026-12-02 00:00:00",
		)
		self.assertEqual([d["date"] for d in result["limits"]["days"]], ["2026-12-01"])
		self.assertEqual(result["policy_amount"], 1000)  # 14 h

	def test_da_days_sum_to_the_line(self):
		_set_row("travel_da_rates", {"amount": 1000.01}, grade=MIDDLE, city_category="B")
		result = self.quote(
			MIDDLE,
			"Daily Allowance",
			city="Kochi",
			distance_km=INLAND,
			trip_start="2026-12-01 15:00:00",
			trip_end="2026-12-02 08:00:00",
		)
		days = [d["amount"] for d in result["limits"]["days"]]
		self.assertEqual(days, [500.01, 500.01])  # 9 h and 8 h: half of 1,000.01 each, rounded
		self.assertEqual(result["policy_amount"], 1000.02)

	def test_da_rules_follow_settings(self):
		trip = {
			"city": "Kochi",
			"distance_km": INLAND,
			"trip_start": "2026-12-01 09:00:00",
			"trip_end": "2026-12-01 17:00:00",  # 8 hours
		}
		self.assertEqual(self.quote(MIDDLE, "Daily Allowance", **trip)["policy_amount"], 500)
		frappe.db.set_single_value(
			SETTINGS,
			{
				"travel_da_half_day_hours": 4,
				"travel_da_full_day_hours": 8,
				"travel_da_half_day_pct": 60,
				"travel_meal_breakfast_pct": 10,
				"travel_meal_lunch_pct": 30,
				"travel_meal_dinner_pct": 50,
			},
		)
		engine.clear_cache()
		self.assertEqual(
			self.quote(MIDDLE, "Daily Allowance", **trip)["policy_amount"], 1000
		)  # full from 8 h
		short = {**trip, "trip_end": "2026-12-01 13:00:00"}  # 4 hours: 60 %
		self.assertEqual(self.quote(MIDDLE, "Daily Allowance", **short)["policy_amount"], 600)
		for meal, expected in (("Breakfast", 900), ("Lunch", 700), ("Dinner", 500)):
			with self.subTest(meal=meal):
				result = self.quote(MIDDLE, "Daily Allowance", meals=[meal], **trip)
				self.assertEqual(result["policy_amount"], expected)

	# -- hotel -----------------------------------------------------------------------------------

	def test_hotel_limits_from_policy_table(self):
		for grade, amounts in policy_data.HOTEL.items():
			for category, amount in zip(policy_data.CITY_CATEGORIES, amounts, strict=True):
				with self.subTest(grade=grade, category=category):
					result = self.quote(
						grade,
						"Hotel",
						city=CATEGORY_CITY[category],
						distance_km=INLAND,
						nights=2,
						amount=amount,
					)
					self.assertEqual(result["policy_amount"], 2 * amount)
					self.assertEqual(result["limits"]["per_night"], amount)
					self.assertEqual(result["unit"], "night")
					self.assertFalse(result["needs_exception"], result["reasons"])

	def test_hotel_nights_and_above_limit_exception(self):
		# nights from the trip dates
		result = self.quote(
			MIDDLE,
			"Hotel",
			city="Mumbai",
			distance_km=INLAND,
			trip_start="2026-12-01 09:00:00",
			trip_end="2026-12-04 10:00:00",
			amount=11000,
		)
		self.assertEqual(result["limits"]["nights"], 3)
		self.assertEqual(result["policy_amount"], 10500)  # 3 × ₹3,500
		self.assertTrue(result["needs_exception"])
		self.assertIn("3,500", " ".join(result["reasons"]))
		result = self.quote(MIDDLE, "Hotel", city="Mumbai", distance_km=10, nights=1, amount=3000)
		self.assertEqual(result["policy_amount"], 0)  # local trip: no hotel
		self.assertTrue(result["needs_exception"])

	def test_hotel_zero_nights_needs_exception(self):
		result = self.quote(MIDDLE, "Hotel", city="Mumbai", distance_km=INLAND, nights=0, amount=3000)
		self.assertTrue(result["needs_exception"])
		self.assertEqual(result["policy_amount"], 0)
		self.assertIn("nights", " ".join(result["reasons"]))

	def test_hotel_company_booked_refused(self):
		result = self.quote(
			MIDDLE, "Hotel", city="Mumbai", distance_km=INLAND, nights=1, amount=3000, company_booked=1
		)
		self.assertTrue(result["refused"])
		self.assertEqual(result["policy_amount"], 0)
		self.assertIn("company booked", " ".join(result["reasons"]).lower())
		self.assertFalse(self.quote(MIDDLE, "Hotel", city="Mumbai", distance_km=INLAND, nights=1)["refused"])

	# -- fare ------------------------------------------------------------------------------------

	def test_fare_entitlement_from_policy_table(self):
		for grade, modes in policy_data.FARES.items():
			for mode, classes in policy_data.FARE_CLASSES.items():
				for travel_class in classes:
					with self.subTest(grade=grade, mode=mode, travel_class=travel_class):
						result = self.quote(grade, "Fare", mode=mode, travel_class=travel_class, amount=2000)
						allowed = travel_class in modes[mode]
						approval = (grade, mode, travel_class) in policy_data.FARE_APPROVAL
						self.assertEqual(
							result["needs_exception"], not allowed or approval, result["reasons"]
						)
						self.assertEqual(result["policy_amount"], 2000 if allowed and not approval else 0)
						self.assertEqual(result["limits"]["allowed_classes"], list(modes[mode]))
						if approval:
							self.assertIn("approval required", " ".join(result["reasons"]))
							self.assertEqual(result["limits"]["amount_if_approved"], 2000)

	def test_fare_class_matched_without_case_or_spacing(self):
		result = self.quote(MIDDLE, "Fare", mode="rail", travel_class=" ac 2-tier ", amount=900)
		self.assertFalse(result["needs_exception"], result["reasons"])
		self.assertTrue(self.quote(MIDDLE, "Fare", mode="Rail", amount=900)["needs_exception"])

	def test_fare_vande_bharat_excluded_for_primary_and_associates(self):
		for grade, travel_class in ((PRIMARY, "AC 3-Tier"), (ASSOCIATES, "Sleeper")):
			with self.subTest(grade=grade):
				fare = {"mode": "Rail", "travel_class": travel_class, "amount": 1500}
				self.assertFalse(
					self.quote(grade, "Fare", train_name="12625 Kerala Express", **fare)["needs_exception"]
				)
				result = self.quote(grade, "Fare", train_name="20634 VANDE  Bharat Exp", **fare)
				self.assertTrue(result["needs_exception"])
				self.assertEqual(result["policy_amount"], 0)
				self.assertIn("Vande Bharat", " ".join(result["reasons"]))
		result = self.quote(
			MIDDLE, "Fare", mode="Rail", travel_class="AC 2-Tier", train_name="Vande Bharat", amount=1
		)
		self.assertFalse(result["needs_exception"], result["reasons"])
		# no train name: not a Vande Bharat ticket
		result = self.quote(PRIMARY, "Fare", mode="Rail", travel_class="AC 3-Tier", amount=1500)
		self.assertFalse(result["needs_exception"], result["reasons"])
		self.assertEqual(result["policy_amount"], 1500)
		# the check column decides, not the remark (which is kept)
		row = {"grade": PRIMARY, "mode": "Rail", "travel_class": "AC 3-Tier"}
		self.assertEqual(
			frappe.db.get_value(
				policy.TABLES["travel_fare_entitlements"], _row("travel_fare_entitlements", **row), "remarks"
			),
			policy_data.NO_VANDE_BHARAT,
		)
		_set_row("travel_fare_entitlements", {"exclude_vande_bharat": 0}, **row)
		result = self.quote(
			PRIMARY, "Fare", train_name="Vande Bharat", mode="Rail", travel_class="AC 3-Tier", amount=1500
		)
		self.assertFalse(result["needs_exception"], result["reasons"])

	# -- the engine ------------------------------------------------------------------------------

	def test_engine_reads_settings_not_policy_constants(self):
		_set_row("travel_da_rates", {"amount": 900}, grade=MIDDLE, city_category="B")
		result = self.quote(
			MIDDLE,
			"Daily Allowance",
			city="Kochi",
			distance_km=INLAND,
			trip_start="2026-12-01 06:00:00",
			trip_end="2026-12-01 20:00:00",
		)
		self.assertEqual(result["policy_amount"], 900)
		_set_row("travel_conveyance_rates", {"km_limit": 0}, grade=TOP, vehicle="Two-Wheeler")
		result = self.quote(
			TOP, "Own Vehicle", vehicle="Two-Wheeler", km=500, amount=3500, vehicle_approved=1
		)
		self.assertFalse(result["needs_exception"], result["reasons"])  # 0 = no km limit

	def test_items_are_the_claim_type_items(self):
		self.assertEqual(set(engine.ITEMS), set(policy.CLAIM_TYPES))

	def test_settings_save_clears_the_cache(self):
		trip = {
			"city": "Kochi",
			"distance_km": INLAND,
			"trip_start": "2026-12-01 06:00:00",
			"trip_end": "2026-12-01 20:00:00",
		}
		self.assertEqual(self.quote(MIDDLE, "Daily Allowance", **trip)["policy_amount"], 1000)
		name = _row("travel_da_rates", grade=MIDDLE, city_category="B")
		frappe.db.set_value(policy.TABLES["travel_da_rates"], name, "amount", 950)
		self.assertEqual(self.quote(MIDDLE, "Daily Allowance", **trip)["policy_amount"], 1000)  # cached
		frappe.get_doc(SETTINGS).run_method("on_update")
		self.assertEqual(self.quote(MIDDLE, "Daily Allowance", **trip)["policy_amount"], 950)

	def test_rounding_half_up_per_line(self):
		_set_row("travel_conveyance_rates", {"rate": 5.25}, grade=TOP, vehicle="Two-Wheeler")
		result = self.quote(TOP, "Own Vehicle", vehicle="Two-Wheeler", km=0.5, vehicle_approved=1)
		self.assertEqual(result["policy_amount"], 2.63)  # 2.625 half up
		self.assertEqual(self.quote(PRIMARY, "Parking & Toll", amount=10.005)["policy_amount"], 10.01)

	def test_quote_writes_nothing(self):
		writes = frappe.db.transaction_writes
		self.quote(MIDDLE, "Hotel", city="Mumbai", distance_km=INLAND, nights=1, amount=3000)
		self.quote(MIDDLE, "Fare", mode="Air", travel_class="Business", amount=9000)
		self.assertEqual(frappe.db.transaction_writes, writes)
