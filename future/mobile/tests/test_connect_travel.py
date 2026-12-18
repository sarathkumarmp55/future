"""Travel in Future Connect (TR-34..TR-37): connect.travel (options, quote, trips), the travel keys and
odometer photos of api/v1/expense.create (TR-35), a travel claim without an expense approver of its own
(TR-25), and the additive approvals keys of travel claims and requests (TR-36). With the switch off, and
for a Future Connect 1.0.5 payload, everything answers as before.

The seed gives fatma (employee, department Operations) and huda (HR User, here Operations' HOD: the
Department Head). Every test runs inside a savepoint that is rolled back (test_travel_claim's setUp)."""

import json
import os
from io import BytesIO
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, get_datetime, nowdate
from PIL import Image
from werkzeug.datastructures import FileStorage, MultiDict

from future.hr.tests import test_travel_claim as base
from future.hr.tests import test_travel_request as trips_base
from future.hr.tests.test_travel_claim import HOTEL, HR_HEAD, OWN_VEHICLE, gps_jpeg, has_gps
from future.hr.travel import policy
from future.mobile.api.v1 import approvals, expense, requests
from future.mobile.connect import chain, travel
from future.mobile.tests.seed import COMPANY, EMPLOYEE_USER, HR_USER, MANAGER_USER
from future.mobile.utils import receipts as receipt_utils

REQUEST_ID = "0123456789abcdef0123456789abcdef"
FOOD = "ZZ Connect Travel Food"
# What released builds (Future Connect 1.0.5) get, key for key (BASE 7d169ab).
RELEASED_CREATE_KEYS = {"name", "status", "receipts", "duplicate"}
RELEASED_ITEM_KEYS = {"expense_type", "expense_date", "amount", "sanctioned_amount", "description"}
RELEASED_ROW_KEYS = {
	"name",
	"kind",
	"title",
	"employee_name",
	"from_date",
	"to_date",
	"days",
	"posting_date",
	"reason",
	"amount",
	"currency",
	"precision",
	"item_count",
}
TRAVEL_ROW_KEYS = {"claimed", "policy_amount", "needs_exception", "levels", "level_label", "decide_in_desk"}
TRAVEL_DETAIL_KEYS = {"levels", "level_label", "decide_in_desk"}
TRAVEL_LINE_KEYS = {
	"travel_item",
	"claimed",
	"policy_amount",
	"needs_exception",
	"reasons",
	"exception_reason",
	"exception_approved",
	"legacy",
}


def released_item(expense_type, amount="100.00", day=None) -> dict:
	"""A line as Future Connect 1.0.5 sends it (lib/features/travel/expense_models.dart)."""
	return {
		"expense_type": expense_type,
		"expense_date": day or nowdate(),
		"amount": amount,
		"description": "Trip",
	}


def vehicle_line(km=40, amount="200.00", **extra) -> dict:
	"""A Two-Wheeler line from a travel-aware build: ₹5 a km, 50 km a day for Middle Management."""
	return {**released_item(OWN_VEHICLE, amount), "vehicle": "Two-Wheeler", "km": km, **extra}


def hotel_line(amount="5000.00", **extra) -> dict:
	"""A one-night Bengaluru hotel (₹3,500 a night for Middle Management in category A)."""
	return {
		**released_item(HOTEL, amount),
		"city": "Bengaluru",
		"distance_km": base.INLAND,
		"nights": 1,
		**extra,
	}


def camera_jpeg(at_least: int) -> bytes:
	"""A geotagged JPEG of at least `at_least` bytes, as a phone camera's original (noise does not
	compress), within MAX_PIXELS."""
	side = 600
	while True:
		image = Image.frombytes("RGB", (side, side), os.urandom(side * side * 3))
		exif = Image.Exif()
		exif.get_ifd(0x8825).update({1: "N", 2: (12.0, 58.0, 20.0), 3: "E", 4: (77.0, 35.0, 40.0)})
		out = BytesIO()
		image.save(out, format="JPEG", quality=95, exif=exif)
		if out.tell() >= at_least:
			return out.getvalue()
		side += 300


def storage(name: str, raw: bytes) -> FileStorage:
	return FileStorage(stream=BytesIO(raw), filename="photo.jpg", name=name)


class TestConnectTravel(IntegrationTestCase):
	switch = base.TestTravelClaim.switch

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = base.run()
		frappe.db.commit()
		cls.employee = cls.seed["employee"]

	def setUp(self):
		trips_base.TestTravelRequest.setUp(self)
		if not frappe.db.exists("Expense Claim Type", FOOD):
			frappe.get_doc(
				{
					"doctype": "Expense Claim Type",
					"expense_type": FOOD,
					"accounts": [{"company": COMPANY, "default_account": f"Travel Expenses - {base.ABBR}"}],
				}
			).insert(ignore_permissions=True)

	def tearDown(self):
		trips_base.TestTravelRequest.tearDown(self)

	new_request = trips_base.TestTravelRequest.new_request

	# -- helpers -----------------------------------------------------------------------------------

	def as_employee(self, fn, *args, user=EMPLOYEE_USER, **kwargs):
		frappe.set_user(user)
		try:
			return fn(*args, **kwargs)
		finally:
			frappe.set_user("Administrator")

	def create(self, items, odometers=None, receipts=(), request_id=""):
		"""api/v1/expense._create as fatma; the claim's files are removed after the test."""
		result = self.as_employee(
			expense._create, self.employee, items, "Client visit", request_id, list(receipts), odometers
		)
		self.track_files(result["name"])
		return result

	def multipart(self, items, parts=(), request_id=""):
		"""api/v1/expense.create as the app posts it: `items` JSON plus file parts [(name, bytes)]."""
		files = MultiDict([(name, storage(name, raw)) for name, raw in parts])
		request = frappe._dict(files=files, headers={})
		with patch.object(frappe.local, "request", request, create=True):
			result = self.as_employee(expense.create, frappe.as_json(items), "Client visit", request_id)
		self.track_files(result["name"])
		return result

	def track_files(self, claim_name):
		self.files += frappe.get_all(
			"File", {"attached_to_doctype": "Expense Claim", "attached_to_name": claim_name}, pluck="name"
		)

	def photos(self):
		return {(0, "start"): gps_jpeg("white"), (0, "end"): gps_jpeg("black")}

	def get_as(self, user, kind, name):
		return self.as_employee(approvals.get, kind, name, user=user)

	def queue_as(self, user, kind):
		return self.as_employee(approvals.queue, kind, user=user)

	# -- options (TR-34) -----------------------------------------------------------------------------

	def test_options(self):
		trip = self.new_request(custom_advance_needed=1, custom_advance_amount=2000)
		result = self.as_employee(travel.options)
		self.assertTrue(result["enabled"])
		self.assertEqual(result["grade"], policy.MIDDLE)
		self.assertEqual(
			{i["item"] for i in result["items"]}, set(policy.CLAIM_TYPES)
		)  # every travel type the company has an account for
		vehicle = next(i for i in result["items"] if i["item"] == "Own Vehicle")
		self.assertEqual((vehicle["expense_type"], vehicle["unit"]), (OWN_VEHICLE, "km"))
		self.assertIn(
			{"vehicle": "Two-Wheeler", "rate": 5.0, "km_limit": 50.0, "odometer_required": True},
			result["vehicles"],
		)
		self.assertEqual(result["km_limits"]["Two-Wheeler"], 50.0)
		self.assertEqual(result["km_limits"]["Public Transport"], 10.0)
		self.assertTrue(result["fare_classes"]["Air"])
		self.assertTrue(
			all({"travel_class", "approval_required"} <= set(c) for c in result["fare_classes"]["Rail"])
		)
		self.assertEqual((result["deadline_days"], result["local_distance_km"]), (7, 50.0))
		self.assertIn({"city": "Bengaluru", "category": "A"}, result["city_categories"])
		self.assertEqual(result["hotel_limits"]["A"], 3500.0)
		[mine] = [t for t in result["trips"] if t["name"] == trip.name]
		self.assertEqual(
			(mine["from_city"], mine["to_city"], mine["status"], mine["advance_amount"]),
			("Chennai", "Bengaluru", "Open", 2000.0),
		)
		self.assertIn(trips_base.PURPOSE, result["purposes"])

	def test_options_odometer_limit(self):
		"""TR-43: the odometer photo limit is its own setting, 8 MB unless HR sets it (0 or empty = 8)."""
		self.assertEqual(self.as_employee(travel.options)["odometer_max_bytes"], 8 * 1_048_576)
		frappe.db.set_single_value(policy.SETTINGS, policy.ODOMETER_MB_FIELD, 12)
		self.assertEqual(self.as_employee(travel.options)["odometer_max_bytes"], 12 * 1_048_576)
		for unset in (0, None):
			frappe.db.set_single_value(policy.SETTINGS, policy.ODOMETER_MB_FIELD, unset)
			self.assertEqual(policy.odometer_max_bytes(), 8 * 1_048_576)

	def test_options_switch_off(self):
		self.switch(False)
		self.assertEqual(self.as_employee(travel.options), {"enabled": False})

	def test_no_employee_param_anywhere(self):
		"""The session's employee only: no endpoint takes an employee."""
		import inspect

		for fn in (travel.options, travel.quote, travel.trips_create, travel.trips_list, travel.trips_get):
			self.assertNotIn("employee", inspect.signature(fn).parameters)

	# -- quote (TR-34) -------------------------------------------------------------------------------

	def quote(self, item, **data):
		return self.as_employee(travel.quote, item, json.dumps(data))

	def test_quote_each_item(self):
		within = self.quote(
			"Own Vehicle", vehicle="Two-Wheeler", km=40, amount=200, odometer_start=True, odometer_end=True
		)
		self.assertEqual(
			(within["policy_amount"], within["unit"], within["needs_exception"], within["refused"]),
			(200.0, "km", False, False),
		)
		no_photos = self.quote(OWN_VEHICLE, vehicle="Two-Wheeler", km=40, amount=200)  # by expense type
		self.assertEqual((no_photos["policy_amount"], no_photos["needs_exception"]), (0.0, True))
		self.assertEqual(no_photos["limits"]["amount_if_approved"], 200.0)
		over = self.quote("Hotel", city="Bengaluru", distance_km=120, nights=1, amount=5000)
		self.assertEqual((over["policy_amount"], over["needs_exception"]), (3500.0, True))
		self.assertTrue(any("above the policy amount" in r for r in over["reasons"]))
		fare = self.quote("Fare", mode="Rail", travel_class="AC 3-Tier", amount=1200)
		self.assertEqual((fare["policy_amount"], fare["needs_exception"]), (1200.0, False))
		self.assertEqual(self.quote("Parking & Toll", amount=80)["policy_amount"], 80.0)

	def test_quote_is_the_servers_not_the_clients(self):
		"""Vehicle approval and the claim's preconditions come from the server, not the client."""
		frappe.db.set_value(
			"Employee", self.employee, {"custom_vehicle_approved": 0, "custom_regular_traveller": 0}
		)
		result = self.quote(
			"Own Vehicle",
			vehicle="Two-Wheeler",
			km=40,
			amount=200,
			odometer_start=True,
			odometer_end=True,
			vehicle_approved=True,
		)
		self.assertTrue(result["needs_exception"])
		self.assertTrue(any("prior approval" in r for r in result["reasons"]))
		inland = self.quote("Hotel", city="Bengaluru", distance_km=120, nights=1, amount=3000)
		self.assertTrue(any("approved Travel Request" in r for r in inland["reasons"]))
		late = self.quote("Parking & Toll", amount=80, expense_date=str(add_days(nowdate(), -20)))
		self.assertTrue(any("allows 7 days" in r for r in late["reasons"]))

	def test_quote_takes_no_city_category_from_the_client(self):
		"""The claim line takes no category: the quote does not either (only the city decides it)."""
		result = self.quote("Hotel", city_category="A", distance_km=120, nights=1, amount=3000)
		self.assertEqual(result["policy_amount"], 0.0)
		self.assertIn("Give the city of the trip.", result["reasons"])
		self.assertEqual(result["limits"]["city_category"], "C")

	def test_quote_writes_nothing(self):
		writes = frappe.db.transaction_writes
		self.quote("Hotel", city="Bengaluru", distance_km=120, nights=1, amount=5000)
		self.quote("Own Vehicle", vehicle="Two-Wheeler", km=80, amount=400)
		self.assertEqual(frappe.db.transaction_writes, writes)

	def test_quote_refusals(self):
		with self.assertRaisesRegex(frappe.ValidationError, f"{FOOD} is not a travel expense."):
			self.quote(FOOD, amount=10)
		with self.assertRaisesRegex(frappe.ValidationError, "Invalid request."):
			self.as_employee(travel.quote, "Hotel", "[1]")
		with self.assertRaisesRegex(frappe.ValidationError, "Invalid date."):
			self.quote("Daily Allowance", trip_start="tomorrow")
		self.switch(False)
		with self.assertRaisesRegex(frappe.ValidationError, travel.OFF_MESSAGE):
			self.quote("Hotel", amount=10)

	# -- trips (TR-34) -------------------------------------------------------------------------------

	def trip_data(self, **extra):
		start = add_days(nowdate(), 1)
		return {
			"from_city": "Chennai",
			"to_city": "Bengaluru",
			"distance_km": 330,
			"mode": "Rail",
			"travel_class": "AC 3-Tier",
			"trip_start": f"{start} 09:00",
			"trip_end": f"{add_days(nowdate(), 2)} 18:00:00",
			"purpose": "Client visit",
			"purpose_of_travel": trips_base.PURPOSE,
			"estimated_cost": "10000.00",
			"advance_amount": "4000.00",
			**extra,
		}

	def create_trip(self, request_id="", **extra):
		return self.as_employee(travel.trips_create, json.dumps(self.trip_data(**extra)), request_id)

	def test_trips_create_get_and_idempotent(self):
		result = self.create_trip(REQUEST_ID)
		self.assertFalse(result["duplicate"])
		doc = frappe.get_doc("Travel Request", result["name"])
		self.assertEqual((doc.employee, doc.owner), (self.employee, EMPLOYEE_USER))
		self.assertEqual(
			(doc.custom_to_city, doc.custom_mode, doc.custom_advance_needed, doc.custom_advance_amount),
			("Bengaluru", "Rail", 1, 4000),
		)
		self.assertEqual(doc.custom_trip_start, get_datetime(f"{add_days(nowdate(), 1)} 09:00:00"))
		self.assertEqual(
			[(lv["label"], lv["user_name"], lv["state"]) for lv in result["levels"]],
			[
				("Department Head", frappe.db.get_value("User", HR_USER, "full_name"), "current"),
				("HR Head", "Travel Head", "waiting"),
				("Finance Head", "Faisal", "waiting"),
			],
		)
		self.assertEqual((result["level_label"], result["status"]), ("Department Head", "Open"))
		self.assertEqual(result["pending_with"]["label"], "Department Head")
		self.assertIsNone(result["advance"])
		self.assertEqual(len(result["progress"]), 3)

		again = self.create_trip(REQUEST_ID, to_city="Mysuru")  # a retry: the request it made
		self.assertTrue(again["duplicate"])
		self.assertEqual(again["name"], result["name"])
		self.assertEqual(frappe.db.count("Travel Request", {"hr_api_request_id": REQUEST_ID}), 1)
		self.assertEqual(self.as_employee(travel.trips_get, result["name"])["name"], result["name"])

	def test_trip_get_shows_the_advance(self):
		name = self.create_trip()["name"]
		for user, _label in chain.stored_levels(frappe.get_doc("Travel Request", name)):
			self.as_employee(approvals.act, "travel", name, "approve", user=user)
		result = self.as_employee(travel.trips_get, name)
		self.assertEqual((result["status"], result["level_label"]), ("Approved", ""))
		self.assertEqual([lv["state"] for lv in result["levels"]], ["approved"] * 3)
		advance = result["advance"]
		self.assertEqual((advance["docstatus"], advance["advance_amount"]), (1, 4000.0))
		self.assertEqual(advance["name"], result["employee_advance"])

	def test_trips_list_newest_first(self):
		first = self.create_trip()["name"]
		second = self.create_trip(to_city="Mysuru")["name"]
		rows = self.as_employee(travel.trips_list)
		names = [r["name"] for r in rows]
		self.assertLess(names.index(second), names.index(first))
		row = rows[names.index(second)]
		self.assertEqual(
			(row["to_city"], row["status"], row["level_label"], row["kind"]),
			("Mysuru", "Open", "Department Head", "travel"),
		)

	def test_trip_is_its_employees_only(self):
		theirs = self.new_request()  # fatma's
		for name in (theirs.name, "HR-TRQ-NOPE"):
			with self.subTest(name), self.assertRaises(frappe.PermissionError):
				self.as_employee(travel.trips_get, name, user=MANAGER_USER)  # salim, another employee
		self.assertNotIn(
			theirs.name, [r["name"] for r in self.as_employee(travel.trips_list, user=MANAGER_USER)]
		)

	def test_trips_create_ignores_server_fields(self):
		"""Only the trip's own keys are read: who it is for, its company, levels, advance and status are the
		server's."""
		other = self.seed["manager"]
		result = self.create_trip(
			employee=other,
			company="Another Company",
			custom_approval_levels=json.dumps([[EMPLOYEE_USER, "Department Head"]]),
			custom_employee_advance="HR-EAD-ZZ-TEST",
			custom_approval_level=3,
			custom_current_approver=EMPLOYEE_USER,
			custom_approval_status="Approved",
			level=3,
			approver=EMPLOYEE_USER,
			status="Approved",
			docstatus=1,
		)
		doc = frappe.get_doc("Travel Request", result["name"])
		self.assertEqual((doc.employee, doc.company, doc.docstatus), (self.employee, COMPANY, 0))
		self.assertEqual(
			(doc.custom_approval_level, doc.custom_current_approver, doc.custom_approval_status),
			(1, HR_USER, "Pending"),
		)
		self.assertIsNone(doc.custom_employee_advance)
		self.assertEqual(
			[user for user, _label in chain.stored_levels(doc)],
			[HR_USER, HR_HEAD, "travel.finance@alnoor.test"],
		)

	def test_trips_create_checks(self):
		cases = {
			"Give the city the trip goes from and to.": {"to_city": ""},
			"Give the trip start and end.": {"trip_end": None},
			"Invalid date.": {"trip_start": "next week"},
			"Give the purpose of the trip.": {"purpose": " "},
			"Choose one of the purposes of travel.": {"purpose_of_travel": "Nope"},
			"Choose the mode: Air, Rail, Bus or Own Vehicle.": {"mode": "Boat"},
			"Enter an amount greater than zero.": {"advance_amount": "-5"},
			"Invalid request.": {"distance_km": "far"},
		}
		for message, extra in cases.items():
			with self.subTest(message), self.assertRaises(frappe.ValidationError) as ctx:
				self.create_trip(**extra)
			self.assertEqual(str(ctx.exception), message)
		with self.assertRaisesRegex(frappe.ValidationError, "cannot be more than the estimated cost"):
			self.create_trip(advance_amount="20000.00")

	def test_trips_create_switch_off(self):
		self.switch(False)
		before = frappe.db.count("Travel Request")
		with self.assertRaisesRegex(frappe.ValidationError, travel.OFF_MESSAGE):
			self.create_trip()
		self.assertEqual(frappe.db.count("Travel Request"), before)
		self.assertEqual(self.as_employee(travel.trips_list), [])  # nothing of the policy's; still answers

	# -- claim create: travel keys and odometer photos (TR-35) ---------------------------------------

	def test_travel_keys_copied_onto_the_line(self):
		trip = self.new_request()
		result = self.create(
			[
				hotel_line(
					trip_start=f"{nowdate()} 08:00",
					trip_end=f"{nowdate()} 20:00:00",
					travel_request=trip.name,
					exception_reason="Conference hotel",
				),
				{
					**released_item(base.CLAIM_TYPES["Fare"], "1200.00"),
					"mode": "rail",
					"travel_class": "AC 3-Tier",
					"train_name": "Shatabdi",
				},
				{
					**released_item(base.CLAIM_TYPES["Daily Allowance"], "500.00"),
					"city": "Bengaluru",
					"distance_km": base.INLAND,
					"trip_start": f"{nowdate()}T08:00:00",
					"trip_end": f"{nowdate()} 20:00",
					"meals": ["lunch"],
				},
			]
		)
		stay, fare, da = frappe.get_doc("Expense Claim", result["name"]).expenses
		self.assertEqual(
			(stay.custom_city, stay.custom_distance_km, stay.custom_nights, stay.custom_travel_request),
			("Bengaluru", base.INLAND, 1, trip.name),
		)
		self.assertEqual(stay.custom_trip_end, get_datetime(f"{nowdate()} 20:00:00"))
		self.assertEqual(stay.custom_exception_reason, "Conference hotel")
		self.assertEqual((stay.custom_policy_amount, stay.custom_needs_exception), (3500, 1))
		self.assertFalse(stay.custom_legacy_travel)
		self.assertEqual(
			(fare.custom_fare_mode, fare.custom_fare_class, fare.custom_train_name),
			("Rail", "AC 3-Tier", "Shatabdi"),
		)
		self.assertEqual((da.custom_meal_lunch, da.custom_meal_breakfast), (1, 0))
		# 12 hours in a category A city: ₹1,000, less 40% for the lunch provided
		self.assertEqual(
			(da.custom_policy_amount, da.custom_needs_exception, da.sanctioned_amount), (600, 0, 500)
		)

	def test_travel_key_checks(self):
		other = self.new_request()
		frappe.db.set_value("Travel Request", other.name, "employee", self.seed["manager"])
		cases = {
			"Line 1: choose the vehicle (Two-Wheeler or Four-Wheeler).": vehicle_line(vehicle="Bike"),
			"Invalid request.": vehicle_line(km="lots"),
			"Invalid date.": hotel_line(trip_start="2026-13-45 10:00"),
			f"Line 1: Travel Request {other.name} is not one of your trips.": hotel_line(
				travel_request=other.name
			),
		}
		for message, line in cases.items():
			with self.subTest(message), self.assertRaises(frappe.ValidationError) as ctx:
				self.create([line])
			self.assertEqual(str(ctx.exception), message)

	def test_odometer_photos_through_multipart(self):
		"""The app's multipart: odometer parts keep their GPS, are set on the line, are not receipts and do
		not count against the five receipts."""
		receipt = base.gps_jpeg("red")
		result = self.multipart(
			[vehicle_line()],
			[
				*[("receipts", receipt)] * receipt_utils.MAX_RECEIPTS,
				("odometer_start_0", gps_jpeg("white")),
				("odometer_end_0", gps_jpeg("black")),
			],
		)
		self.assertEqual(result["receipts"], receipt_utils.MAX_RECEIPTS)
		self.assertEqual(set(result), RELEASED_CREATE_KEYS)
		doc = frappe.get_doc("Expense Claim", result["name"])
		[row] = doc.expenses
		self.assertTrue(row.custom_odometer_start and row.custom_odometer_end)
		self.assertNotEqual(row.custom_odometer_start, row.custom_odometer_end)
		for url in (row.custom_odometer_start, row.custom_odometer_end):
			file = frappe.get_doc("File", {"file_url": url})
			self.assertTrue(has_gps(file.get_content()))
			self.assertEqual((file.owner, file.is_private), (EMPLOYEE_USER, 1))
		self.assertEqual(
			{
				f.file_name
				for f in frappe.get_all(
					"File", {"file_url": ("in", [row.custom_odometer_start])}, ["file_name"]
				)
			},
			{"odometer-1-start.jpg"},
		)
		self.assertEqual(len(receipt_utils.claim_receipts(doc.name)), receipt_utils.MAX_RECEIPTS)
		# priced with its photos: within the limits, no exception
		self.assertEqual(
			(row.custom_policy_amount, row.custom_needs_exception, row.sanctioned_amount), (200, 0, 200)
		)

	def test_odometer_without_reason_needs_it_after_the_photos(self):
		"""The insert waits for the photos; the save that adds them checks the exception reasons."""
		with self.assertRaisesRegex(frappe.ValidationError, "Give the exception reason"):
			self.create([vehicle_line(km=80, amount="400.00")], self.photos())
		result = self.create(
			[vehicle_line(km=80, amount="400.00", exception_reason="Two sites")], self.photos()
		)
		row = frappe.get_doc("Expense Claim", result["name"]).expenses[0]
		self.assertEqual((row.custom_policy_amount, row.custom_needs_exception), (250, 1))
		# without photos and without a reason: refused at once, as before
		with self.assertRaisesRegex(frappe.ValidationError, "Give the exception reason"):
			self.create([vehicle_line()])

	def test_odometer_part_checks(self):
		cases = {
			"Odometer photo (start) on line 1 is not a JPG or PNG image.": (
				[vehicle_line()],
				{(0, "start"): b"GIF89a"},
			),
			"Line 1 is not a travel expense: it takes no odometer photo.": (
				[released_item(FOOD)],
				{(0, "start"): gps_jpeg()},
			),
			"Invalid request.": ([vehicle_line()], {(3, "end"): gps_jpeg()}),
			# a travel type from a build without travel details (legacy): no photo either
			"Line 1 has no travel details: it takes no odometer photo.": (
				[released_item(OWN_VEHICLE)],
				{(0, "start"): gps_jpeg()},
			),
		}
		for message, (items, odometers) in cases.items():
			before = frappe.db.count("Expense Claim"), frappe.db.count("File")
			with self.subTest(message), self.assertRaises(frappe.ValidationError) as ctx:
				self.create(items, odometers)
			self.assertEqual(str(ctx.exception), message)
			self.assertEqual((frappe.db.count("Expense Claim"), frappe.db.count("File")), before)

	def test_camera_size_odometer_photo(self):
		"""TR-43: an original camera photo (3 MB, GPS kept) is accepted as an odometer photo; above the
		setting it is refused naming the limit; a receipt keeps its 1.5 MB limit."""
		big = camera_jpeg(3 * 1_048_576)
		result = self.multipart(
			[vehicle_line()], [("odometer_start_0", big), ("odometer_end_0", camera_jpeg(3 * 1_048_576))]
		)
		row = frappe.get_doc("Expense Claim", result["name"]).expenses[0]
		stored = frappe.get_doc("File", {"file_url": row.custom_odometer_start}).get_content()
		self.assertEqual(stored, big)  # as taken
		self.assertTrue(has_gps(stored))
		self.assertEqual(row.custom_needs_exception, 0)

		frappe.db.set_single_value(policy.SETTINGS, policy.ODOMETER_MB_FIELD, 2)
		before = frappe.db.count("Expense Claim"), frappe.db.count("File")
		with self.assertRaises(frappe.ValidationError) as ctx:
			self.multipart([vehicle_line()], [("odometer_start_0", big)])
		self.assertEqual(str(ctx.exception), "Odometer photo (start) on line 1 is larger than 2 MB.")
		with self.assertRaises(frappe.ValidationError) as ctx:
			self.create([released_item(FOOD)], receipts=[camera_jpeg(2 * 1_048_576)])
		self.assertEqual(str(ctx.exception), "Receipt 1 is larger than 1.5 MB.")
		self.assertEqual((frappe.db.count("Expense Claim"), frappe.db.count("File")), before)

	def test_odometer_part_names(self):
		"""Positions without leading zeros; one photo per line and side."""
		cases = {
			"Invalid request.": [("odometer_start_0", gps_jpeg()), ("odometer_start_00", gps_jpeg("black"))],
			"Line 1 has more than one start odometer photo.": [
				("odometer_start_0", gps_jpeg()),
				("odometer_start_0", gps_jpeg("black")),
			],
		}
		for message, parts in cases.items():
			before = frappe.db.count("Expense Claim"), frappe.db.count("File")
			with self.subTest(message), self.assertRaises(frappe.ValidationError) as ctx:
				self.multipart([vehicle_line()], parts)
			self.assertEqual(str(ctx.exception), message)
			self.assertEqual((frappe.db.count("Expense Claim"), frappe.db.count("File")), before)

	def test_odometer_failure_rolls_back_the_claim(self):
		real = receipt_utils.attach_odometer_photo
		calls = []

		def attach(claim_name, file_name, content):
			if calls:
				raise frappe.ValidationError("disk full")
			calls.append(claim_name)
			url = real(claim_name, file_name, content)
			self.files += frappe.get_all("File", {"file_url": url}, pluck="name")
			return url

		def counts():
			return (
				frappe.db.count("Expense Claim"),
				frappe.db.count("File"),
				frappe.db.count("Comment", {"reference_doctype": "Expense Claim"}),
			)

		before = counts()
		frappe.db.savepoint("odometer_failure")
		with (
			patch.object(expense, "attach_odometer_photo", attach),
			self.assertRaisesRegex(frappe.ValidationError, "disk full"),
		):
			# the endpoint as the app calls it: multipart with both photos
			self.multipart(
				[vehicle_line()],
				[("odometer_start_0", gps_jpeg("white")), ("odometer_end_0", gps_jpeg("black"))],
			)
		self.assertTrue(frappe.db.exists("Expense Claim", calls[0]))  # until the request rolls back
		frappe.db.rollback(save_point="odometer_failure")  # what the failed request's rollback does
		self.assertEqual(counts(), before)
		self.assertFalse(frappe.db.exists("Comment", {"reference_name": calls[0]}))
		self.assertFalse(
			frappe.db.exists(
				"PWA Notification",
				{"reference_document_type": "Expense Claim", "reference_document_name": calls[0]},
			)
		)

	def test_released_payload_unchanged(self):
		"""A 1.0.5 payload (no travel keys, no odometer parts): switch off, exactly as before; switch on,
		a non-travel line as before and a travel-type line accepted and flagged."""
		self.switch(False)
		off = self.multipart([released_item(FOOD), released_item(HOTEL, "5000.00")], request_id=REQUEST_ID)
		self.assertEqual(off, {"name": off["name"], "status": "Open", "receipts": 0, "duplicate": False})
		rows = frappe.get_doc("Expense Claim", off["name"]).expenses
		self.assertEqual([r.sanctioned_amount for r in rows], [100, 5000])
		self.assertFalse(any(r.custom_travel_item or r.custom_legacy_travel for r in rows))
		detail = self.as_employee(requests.get, "expense", off["name"])
		self.assertTrue(all(set(i) == RELEASED_ITEM_KEYS for i in detail["items"]))
		self.assertFalse(TRAVEL_DETAIL_KEYS & set(detail))
		# odometer parts from a newer build are ignored while the policy is off, as any unknown part
		ignored = self.multipart([released_item(FOOD)], [("odometer_start_0", gps_jpeg())])
		self.assertEqual(ignored["receipts"], 0)
		self.assertEqual(len(frappe.get_all("File", {"attached_to_name": ignored["name"]})), 0)

		self.switch(True)
		plain = self.multipart([released_item(FOOD)])
		self.assertEqual(set(plain), RELEASED_CREATE_KEYS)
		detail = self.as_employee(requests.get, "expense", plain["name"])
		self.assertEqual(set(detail["items"][0]), RELEASED_ITEM_KEYS)
		self.assertFalse(TRAVEL_DETAIL_KEYS & set(detail))
		legacy = self.multipart([released_item(HOTEL, "5000.00")])
		[row] = frappe.get_doc("Expense Claim", legacy["name"]).expenses
		self.assertEqual(
			(row.custom_legacy_travel, row.custom_needs_exception, row.sanctioned_amount), (1, 1, 0)
		)

	# -- TR-25: no expense approver of their own -------------------------------------------------------

	def test_travel_claim_without_an_approver_of_their_own(self):
		with (
			patch.object(expense, "first_approver", return_value=None),
			patch.object(expense, "default_expense_approver", return_value=None),
		):
			result = self.create([hotel_line(exception_reason="Conference hotel")])
			doc = frappe.get_doc("Expense Claim", result["name"])
			self.assertEqual((doc.expense_approver, doc.custom_approval_level), (HR_USER, 1))
			with self.assertRaisesRegex(frappe.ValidationError, expense.NO_APPROVER):
				self.create([released_item(FOOD)])  # a non-travel claim is refused, as before

	# -- approvals rows (TR-36) ------------------------------------------------------------------------

	def travel_claim(self):
		"""Fatma's food line, an own-vehicle line within the limits (photos) and an over-limit hotel."""
		result = self.create(
			[vehicle_line(), hotel_line(exception_reason="Conference hotel"), released_item(FOOD, "40.00")],
			self.photos(),
		)
		return result["name"]

	def test_expense_rows_show_policy_and_levels(self):
		name = self.travel_claim()
		self.assertEqual(
			[label for _user, label in chain.stored_levels(frappe.get_doc("Expense Claim", name))],
			["Department Head", "HR Head", "Management"],
		)
		[row] = [r for r in self.queue_as(HR_USER, "expense") if r["name"] == name]
		self.assertEqual(set(row), RELEASED_ROW_KEYS | TRAVEL_ROW_KEYS)
		self.assertEqual(
			(row["claimed"], row["policy_amount"], row["needs_exception"], row["level_label"]),
			(5240.0, 3740.0, True, "Department Head"),
		)
		self.assertEqual(
			[(lv["label"], lv["state"]) for lv in row["levels"]],
			[("Department Head", "current"), ("HR Head", "waiting"), ("Management", "waiting")],
		)
		self.assertFalse(row["decide_in_desk"])

		detail = self.get_as(HR_USER, "expense", name)
		self.assertTrue(detail["decidable_in_app"])
		vehicle, stay, food = detail["items"]
		self.assertEqual(set(food), RELEASED_ITEM_KEYS)
		self.assertEqual(set(stay), RELEASED_ITEM_KEYS | TRAVEL_LINE_KEYS)
		self.assertEqual(
			(stay["claimed"], stay["policy_amount"], stay["needs_exception"], stay["exception_approved"]),
			(5000.0, 3500.0, True, False),
		)
		self.assertTrue(stay["reasons"])
		self.assertEqual((vehicle["policy_amount"], vehicle["needs_exception"]), (200.0, False))
		self.assertEqual(detail["level_label"], "Department Head")

		self.as_employee(approvals.act, "expense", name, "approve", user=HR_USER)
		[row] = [r for r in self.queue_as(HR_HEAD, "expense") if r["name"] == name]
		self.assertEqual(row["level_label"], "HR Head")
		self.assertEqual([lv["state"] for lv in row["levels"]], ["approved", "current", "waiting"])

	def test_claim_settling_an_advance_is_decided_in_the_desk(self):
		name = self.travel_claim()
		frappe.get_doc(
			{
				"doctype": "Expense Claim Advance",
				"parent": name,
				"parenttype": "Expense Claim",
				"parentfield": "advances",
				"employee_advance": "HR-EAD-ZZ-TEST",
				"advance_paid": 100,
				"allocated_amount": 100,
			}
		).db_insert()
		[row] = [r for r in self.queue_as(HR_USER, "expense") if r["name"] == name]
		self.assertTrue(row["decide_in_desk"])
		detail = self.get_as(HR_USER, "expense", name)
		self.assertTrue(detail["decide_in_desk"])
		self.assertEqual((detail["decidable_in_app"], detail["actions"]), (False, []))
		level = frappe.db.get_value("Expense Claim", name, "custom_approval_level")
		with self.assertRaisesRegex(frappe.ValidationError, "Decide it in the desk."):
			self.as_employee(approvals.act, "expense", name, "approve", user=HR_USER)
		self.assertEqual(frappe.db.get_value("Expense Claim", name, "custom_approval_level"), level)

	def test_queue_queries_do_not_grow_with_travel_rows(self):
		"""The travel keys of a queue's claims cost the same few queries whatever its length."""

		def queries_for_queue():
			seen = []
			real = frappe.db.sql

			def spy(query, *args, **kwargs):
				seen.append(str(query))
				return real(query, *args, **kwargs)

			frappe.set_user(HR_USER)
			try:
				with patch.object(frappe.db, "sql", spy):
					rows = approvals.queue("expense")
			finally:
				frappe.set_user("Administrator")
			self.assertTrue(all(TRAVEL_ROW_KEYS <= set(r) for r in rows))
			return len(rows), len(seen)

		self.travel_claim()
		self.queue_as(HR_USER, "expense")  # warm the caches
		one = queries_for_queue()
		for _n in range(4):
			self.travel_claim()
		five = queries_for_queue()
		self.assertEqual((one[0], five[0]), (1, 5))
		self.assertLessEqual(five[1], one[1] + 2, (one, five))

	def test_non_travel_and_switch_off_rows_unchanged(self):
		plain = self.create([released_item(FOOD)])["name"]  # salim is fatma's expense approver
		[row] = [r for r in self.queue_as(MANAGER_USER, "expense") if r["name"] == plain]
		self.assertEqual(set(row), RELEASED_ROW_KEYS)
		self.assertFalse(TRAVEL_DETAIL_KEYS & set(self.get_as(MANAGER_USER, "expense", plain)))

		name = self.travel_claim()
		self.switch(False)
		[row] = [r for r in self.queue_as(HR_USER, "expense") if r["name"] == name]
		self.assertEqual(set(row), RELEASED_ROW_KEYS)
		detail = self.get_as(HR_USER, "expense", name)
		self.assertFalse(TRAVEL_DETAIL_KEYS & set(detail))
		self.assertTrue(all(set(i) == RELEASED_ITEM_KEYS for i in detail["items"]))

	def test_travel_kind_rows_show_levels(self):
		name = self.create_trip()["name"]
		with trips_base.app_asks_for("travel"):
			[row] = [r for r in self.queue_as(HR_USER, "travel") if r["name"] == name]
			self.assertEqual(row["level_label"], "Department Head")
			self.assertEqual(
				[(lv["label"], lv["state"]) for lv in row["levels"]],
				[("Department Head", "current"), ("HR Head", "waiting"), ("Finance Head", "waiting")],
			)
			detail = self.get_as(HR_USER, "travel", name)
		self.assertEqual(
			[(lv["level"], lv["label"], lv["state"]) for lv in detail["levels"]],
			[(1, "Department Head", "current"), (2, "HR Head", "waiting"), (3, "Finance Head", "waiting")],
		)
		self.assertEqual(detail["levels"][1]["approver"]["user"], HR_HEAD)
		self.assertEqual(detail["levels"][1]["user_name"], "Travel Head")
