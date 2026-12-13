import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import now_datetime

from future.mobile.custom_fields import ensure_custom_fields
from future.mobile.geofence import active_shift_location, distance_m
from future.mobile.tests.seed import run

LAT, LON = 23.5880, 58.3829


class TestGeofence(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = run()

	def test_active_shift_location_for_assigned_employee(self):
		loc = active_shift_location(self.seed["employee"], now_datetime())
		self.assertEqual(loc["name"], "Head Office")
		self.assertAlmostEqual(loc["latitude"], LAT, places=4)
		self.assertAlmostEqual(loc["longitude"], LON, places=4)
		self.assertEqual(loc["radius"], 100)

	def test_no_assignment_returns_none(self):
		self.assertIsNone(active_shift_location(self.seed["manager"], now_datetime()))

	def test_before_assignment_start_returns_none(self):
		from frappe.utils import add_years

		self.assertIsNone(active_shift_location(self.seed["employee"], add_years(now_datetime(), -5)))

	def test_distance_zero(self):
		self.assertEqual(distance_m(LAT, LON, LAT, LON), 0)

	def test_distance_about_340m(self):
		self.assertTrue(330 <= distance_m(LAT, LON, LAT + 0.00306, LON) <= 350)

	def test_ensure_custom_fields_is_idempotent(self):
		ensure_custom_fields()
		ensure_custom_fields()
		for fn, ft in (("hr_api_is_mocked", "Check"), ("hr_api_accuracy", "Float")):
			rows = frappe.get_all(
				"Custom Field",
				filters={"dt": "Employee Checkin", "fieldname": fn},
				fields=["fieldtype", "read_only", "insert_after"],
			)
			self.assertEqual(len(rows), 1)
			self.assertEqual(rows[0].fieldtype, ft)
			self.assertEqual(rows[0].read_only, 1)
