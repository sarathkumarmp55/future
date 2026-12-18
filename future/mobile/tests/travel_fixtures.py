"""Real responses of the travel endpoints (TR-37), as JSON fixtures for the Flutter apps:

    bench --site futuretest.local execute future.mobile.tests.travel_fixtures.dump \\
        --kwargs "{'out_dir': '<dir>'}"

Own throwaway users, employees and department: a Middle Management employee (regular traveller, vehicle
approved) in a department whose head is the Department Head, an HR Head, a Finance Head and Management. The
travel defaults are applied and the policy switched on; then the real endpoints are called as each user
(Future Connect, `X-Future-Kinds: travel`), and the whole transaction is rolled back, checking that nothing
is left and the settings are as they were. Test sites only.

Files: travel.options, travel.options.off, travel.quote.<item> (one per travel item, and
travel.quote.hotel_exception above the hotel limit), trips.list, trips.get, expense.create.travel,
approvals.expense.travel_row, approvals.travel.row."""

import json
import os
from contextlib import ExitStack, contextmanager
from io import BytesIO
from unittest import mock

import frappe
from frappe.utils import add_days, nowdate
from PIL import Image
from werkzeug.datastructures import FileStorage, Headers, MultiDict

from future.hr.travel import defaults, engine, policy
from future.mobile.api.v1 import approvals, expense
from future.mobile.connect import travel
from future.mobile.tests import seed
from future.mobile.tests.performance_fixtures import DEPARTMENT, DOMAIN, LAST_NAME, _World

SETTINGS = policy.SETTINGS
PURPOSE = "Perffixture Client Visit"
REQUEST_ID = "a1b2c3d4e5f60718293a4b5c6d7e8f90"
QUOTES = {
	"own_vehicle": (
		"Own Vehicle",
		{
			"vehicle": "Two-Wheeler",
			"km": 40,
			"amount": "200.00",
			"odometer_start": True,
			"odometer_end": True,
		},
	),
	"public_transport": ("Public Transport", {"km": 8, "amount": "60.00"}),
	"daily_allowance": (
		"Daily Allowance",
		{
			"city": "Kochi",
			"distance_km": 220,
			"trip_start": f"{add_days(nowdate(), -2)} 07:00:00",
			"trip_end": f"{add_days(nowdate(), -1)} 21:00:00",
			"meals": ["Breakfast"],
			"amount": "1500.00",
		},
	),
	"hotel": ("Hotel", {"city": "Kochi", "distance_km": 220, "nights": 1, "amount": "2800.00"}),
	"hotel_exception": ("Hotel", {"city": "Bengaluru", "distance_km": 330, "nights": 1, "amount": "5000.00"}),
	"fare": ("Fare", {"mode": "Rail", "travel_class": "AC 3-Tier", "amount": "1450.00"}),
	"parking_toll": ("Parking & Toll", {"amount": "120.00"}),
}


def dump(out_dir: str) -> list[str]:
	if not seed.seed_allowed():
		frappe.throw("The travel fixtures can only be made on a test site.", frappe.PermissionError)
	seed.run()
	frappe.db.commit()  # the seed is the site's own test data; everything after is rolled back
	before = _settings_state()
	os.makedirs(out_dir, exist_ok=True)
	written = {}
	with ExitStack() as stack:
		stack.enter_context(mock.patch("future.mobile.push.sender._enqueue"))
		try:
			frappe.set_user("Administrator")
			written = _build()
		finally:
			frappe.set_user("Administrator")
			frappe.db.rollback()
			frappe.clear_document_cache(SETTINGS, SETTINGS)
			engine.clear_cache()
			_check_nothing_left(before)
	paths = []
	for key, value in written.items():
		path = os.path.join(out_dir, f"{key}.json")
		with open(path, "w") as f:
			f.write(frappe.as_json(value, indent=2))
			f.write("\n")
		paths.append(path)
	return paths


@contextmanager
def _connect(files=None):
	"""A Future Connect request that asks for the travel kind (Task 7 sends the header)."""
	headers = Headers({"X-Future-App": "connect", "X-Future-Kinds": "travel"})
	request = frappe._dict(path="/api/method/x", headers=headers, method="GET", files=files)
	with mock.patch.object(frappe.local, "request", request, create=True):
		yield


def _as(user, fn, *args, files=None, **kwargs):
	frappe.set_user(user)
	try:
		with _connect(files):
			return fn(*args, **kwargs)
	finally:
		frappe.set_user("Administrator")


def _photo(colour) -> bytes:
	"""A small JPEG with a GPS position in its EXIF, as the app's camera takes it."""
	image = Image.new("RGB", (32, 32), colour)
	exif = Image.Exif()
	gps = exif.get_ifd(0x8825)
	gps.update({1: "N", 2: (9.0, 58.0, 12.0), 3: "E", 4: (76.0, 17.0, 3.0)})
	out = BytesIO()
	image.save(out, format="JPEG", exif=exif)
	return out.getvalue()


def _build() -> dict:
	w = _World()
	defaults.apply_travel_defaults(dry_run=0)
	hod_user = w.user("Deepa")
	hod = w.employee("Deepa", hod_user, grade=policy.TOP)
	department = w.department(hod)
	hr_head = w.user("Harish")
	finance = w.user("Farah")
	management = w.user("Manoj")
	frappe.db.set_single_value(
		SETTINGS,
		{
			policy.ENABLED_FIELD: 1,
			"travel_hr_head": hr_head,
			"travel_finance_head": finance,
			"travel_management_user": management,
			"travel_claim_deadline_days": 7,
		},
	)
	frappe.clear_document_cache(SETTINGS, SETTINGS)
	engine.clear_cache()
	staff_user = w.user("Rahul")
	w.employee(
		"Rahul",
		staff_user,
		department=department,
		reports_to=hod,
		grade=policy.MIDDLE,
		custom_regular_traveller=1,
		custom_vehicle_approved=1,
		date_of_joining=add_days(nowdate(), -400),
	)
	frappe.db.set_value("Employee", hod, "department", department)
	for expense_type in policy.CLAIM_TYPES.values():
		doc = frappe.get_doc("Expense Claim Type", expense_type)
		if not any(a.company == seed.COMPANY for a in doc.accounts):
			doc.append(
				"accounts", {"company": seed.COMPANY, "default_account": f"Travel Expenses - {seed.ABBR}"}
			)
			doc.save(ignore_permissions=True)
	if not frappe.db.exists("Purpose of Travel", PURPOSE):
		frappe.get_doc({"doctype": "Purpose of Travel", "purpose_of_travel": PURPOSE}).insert(
			ignore_permissions=True
		)

	written = {}
	# a trip planned in the app, with an advance: three levels (Department Head, HR Head, Finance Head)
	trip = _as(
		staff_user,
		travel.trips_create,
		json.dumps(
			{
				"from_city": "Thrissur",
				"to_city": "Bengaluru",
				"distance_km": 330,
				"mode": "Rail",
				"travel_class": "AC 3-Tier",
				"trip_start": f"{add_days(nowdate(), 3)} 07:00:00",
				"trip_end": f"{add_days(nowdate(), 5)} 21:00:00",
				"purpose": "Partner college visit",
				"purpose_of_travel": PURPOSE,
				"estimated_cost": "12000.00",
				"advance_amount": "5000.00",
			}
		),
		REQUEST_ID,
	)
	_as(staff_user, travel.trips_create, json.dumps(_trip("Kochi", 220, -3)))  # a second, older one
	written["travel.options"] = _as(staff_user, travel.options)
	for key, (item, data) in QUOTES.items():
		written[f"travel.quote.{key}"] = _as(staff_user, travel.quote, item, json.dumps(data))
	written["trips.list"] = _as(staff_user, travel.trips_list)
	written["trips.get"] = _as(staff_user, travel.trips_get, trip["name"])
	written["approvals.travel.row"] = next(
		r for r in _as(hod_user, approvals.queue, "travel") if r["name"] == trip["name"]
	)

	# a claim from a travel-aware build: own vehicle with its odometer photos, an over-limit hotel with the
	# reason, and a non-travel line
	items = [
		{
			"expense_type": policy.CLAIM_TYPES["Own Vehicle"],
			"expense_date": nowdate(),
			"amount": "200.00",
			"description": "Campus visits",
			"vehicle": "Two-Wheeler",
			"km": 40,
		},
		{
			"expense_type": policy.CLAIM_TYPES["Hotel"],
			"expense_date": nowdate(),
			"amount": "5000.00",
			"description": "Hotel",
			"city": "Bengaluru",
			"distance_km": 330,
			"nights": 1,
			"exception_reason": "Conference hotel: no room within the limit",
		},
	]
	files = MultiDict(
		[
			(name, FileStorage(stream=BytesIO(_photo(colour)), filename="odometer.jpg", name=name))
			for name, colour in (("odometer_start_0", "white"), ("odometer_end_0", "black"))
		]
	)
	created = _as(staff_user, expense.create, json.dumps(items), "Bengaluru trip", "", files=files)
	written["expense.create.travel"] = created
	written["approvals.expense.travel_row"] = next(
		r for r in _as(hod_user, approvals.queue, "expense") if r["name"] == created["name"]
	)

	frappe.db.set_single_value(SETTINGS, policy.ENABLED_FIELD, 0)
	frappe.clear_document_cache(SETTINGS, SETTINGS)
	written["travel.options.off"] = _as(staff_user, travel.options)
	return written


def _trip(city, km, days_ago) -> dict:
	return {
		"from_city": "Thrissur",
		"to_city": city,
		"distance_km": km,
		"mode": "Bus",
		"travel_class": "Volvo",
		"trip_start": f"{add_days(nowdate(), days_ago)} 06:00:00",
		"trip_end": f"{add_days(nowdate(), days_ago + 1)} 22:00:00",
		"purpose": "Admission fair",
		"purpose_of_travel": PURPOSE,
		"estimated_cost": "3000.00",
	}


def _settings_state() -> dict:
	"""The travel switch and the size of every travel settings table."""
	state = {
		"enabled": frappe.db.get_single_value(SETTINGS, policy.ENABLED_FIELD),
		"hr_head": frappe.db.get_single_value(SETTINGS, "travel_hr_head"),
	}
	for field, child in policy.TABLES.items():
		state[field] = frappe.db.count(child, {"parent": SETTINGS, "parentfield": field})
	return state


def _check_nothing_left(before: dict) -> None:
	"""The rollback took everything and the settings are as they were: fail loudly otherwise."""
	left = {
		"User": frappe.db.count("User", {"name": ("like", f"%{DOMAIN}")}),
		"Employee": frappe.db.count("Employee", {"last_name": LAST_NAME}),
		"Department": frappe.db.count("Department", {"department_name": DEPARTMENT}),
		"Purpose of Travel": frappe.db.count("Purpose of Travel", {"name": PURPOSE}),
		"Travel Request": frappe.db.count("Travel Request", {"employee_name": ("like", f"%{LAST_NAME}")}),
		"Expense Claim": frappe.db.count("Expense Claim", {"employee_name": ("like", f"%{LAST_NAME}")}),
	}
	left = {k: v for k, v in left.items() if v}
	after = _settings_state()
	if left or after != before:
		frappe.throw(f"The travel fixtures left the site changed: records {left}, settings {before}->{after}")
