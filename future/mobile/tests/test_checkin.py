import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import get_datetime, now_datetime
from hrms.hr.doctype.employee_checkin.employee_checkin import CheckinRadiusExceededError

from future.mobile.api.v1 import checkin
from future.mobile.tests.seed import run

LAT, LON = 23.5880, 58.3829
FAR_LAT, FAR_LON = 23.6, 58.5
EMPLOYEE_USER = "fatma@alnoor.test"
DATETIME_RE = r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$"


def _second_connection():
	"""An independent DB connection (IntegrationTestCase.secondary_connection() leaves frappe.local.db
	pointing at the secondary after its first use, so it can't model two transactions here)."""
	from frappe.database import get_db

	conf = frappe.conf
	return get_db(
		socket=conf.db_socket,
		host=conf.db_host,
		port=conf.db_port,
		user=conf.db_name,
		password=conf.db_password,
		cur_db_name=conf.db_name,
	)


class TestCheckin(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = run()

	def setUp(self):
		frappe.set_user("Administrator")
		self._delete_checkins()
		self._settings = frappe.db.get_value(
			"HR Settings",
			"HR Settings",
			["allow_geolocation_tracking", "allow_employee_checkin_from_mobile_app"],
			as_dict=True,
		)
		frappe.db.set_single_value(
			"HR Settings",
			{"allow_geolocation_tracking": 1, "allow_employee_checkin_from_mobile_app": 1},
		)
		frappe.set_user(EMPLOYEE_USER)

	def tearDown(self):
		frappe.set_user("Administrator")
		self._delete_checkins()
		frappe.db.set_single_value("HR Settings", dict(self._settings))

	def _delete_checkins(self):
		frappe.db.delete("Employee Checkin", {"employee": self.seed["employee"]})

	def test_status_with_no_logs_is_in(self):
		data = checkin.status()
		self.assertEqual(data["next_action"], "IN")
		self.assertIsNone(data["last_log"])
		self.assertIs(data["allow_checkin"], True)
		self.assertIs(data["geolocation"], True)
		self.assertEqual(data["location"]["name"], "Head Office")
		self.assertEqual(data["location"]["radius"], 100)
		self.assertRegex(data["server_time"], DATETIME_RE)
		self.assertIn("shift", data)
		if data["shift"] is not None:
			self.assertEqual(set(data["shift"]), {"name", "start", "end"})

	def test_create_in_inside_geofence(self):
		res = checkin.create("IN", LAT, LON, accuracy=12.5, is_mocked=1)
		self.assertEqual(res["log_type"], "IN")
		self.assertRegex(res["time"], DATETIME_RE)
		row = frappe.db.get_value(
			"Employee Checkin",
			res["name"],
			["employee", "log_type", "time", "hr_api_is_mocked", "hr_api_accuracy", "latitude", "longitude"],
			as_dict=True,
		)
		self.assertEqual(row.employee, self.seed["employee"])
		self.assertEqual(row.log_type, "IN")
		self.assertLessEqual(abs((now_datetime() - get_datetime(row.time)).total_seconds()), 5)
		self.assertEqual(row.hr_api_is_mocked, 1)
		self.assertAlmostEqual(row.hr_api_accuracy, 12.5)
		self.assertAlmostEqual(row.latitude, LAT, places=4)
		status = checkin.status()
		self.assertEqual(status["next_action"], "OUT")
		self.assertEqual(status["last_log"]["log_type"], "IN")

	def test_repeated_in_is_rejected(self):
		checkin.create("IN", LAT, LON)
		with self.assertRaises(frappe.ValidationError) as ctx:
			checkin.create("IN", LAT, LON)
		self.assertIn("already checked in", str(ctx.exception))

	def test_out_when_checked_out_is_rejected(self):
		with self.assertRaises(frappe.ValidationError) as ctx:
			checkin.create("OUT", LAT, LON)
		self.assertIn("already checked out", str(ctx.exception))

	def test_out_makes_next_in(self):
		checkin.create("IN", LAT, LON)
		res = checkin.create("OUT", LAT, LON)
		self.assertEqual(res["log_type"], "OUT")
		self.assertEqual(checkin.status()["next_action"], "IN")

	def test_invalid_log_type(self):
		with self.assertRaises(frappe.ValidationError) as ctx:
			checkin.create("LUNCH", LAT, LON)
		self.assertIn("Invalid check-in type", str(ctx.exception))

	def test_far_point_raises_radius_exceeded(self):
		with self.assertRaises(CheckinRadiusExceededError):
			checkin.create("IN", FAR_LAT, FAR_LON)
		self.assertFalse(frappe.db.exists("Employee Checkin", {"employee": self.seed["employee"]}))

	def test_radius_message_is_translated_to_arabic(self):
		frappe.local.lang = "ar"
		frappe.local.lang_full_dict = None
		try:
			with self.assertRaises(CheckinRadiusExceededError) as ctx:
				checkin.create("IN", FAR_LAT, FAR_LON)
			self.assertEqual(str(ctx.exception), "يجب أن تكون ضمن مسافة 100 م من موقع ورديتك لتسجيل الحضور.")
		finally:
			frappe.local.lang = "en"
			frappe.local.lang_full_dict = None

	def test_concurrent_in_committed_after_snapshot_is_seen(self):
		"""Another connection commits an IN after this transaction's snapshot was taken
		(REPEATABLE READ); create() must still see it and refuse a second IN."""
		employee = self.seed["employee"]
		name = "hr-api-test-race-" + frappe.generate_hash(length=8)
		frappe.db.rollback()  # drop setUp's locks so the other connection can insert
		# No writes from here on: like a real request, this transaction has only read when
		# create() locks the employee (with a write, lock_employee keeps the old snapshot). The
		# seed committed the HR Settings this test needs.
		self.assertTrue(frappe.db.get_single_value("HR Settings", "allow_employee_checkin_from_mobile_app"))
		frappe.db.sql("select name from `tabEmployee Checkin` where employee=%s", employee)  # snapshot
		other = _second_connection()
		try:
			other.sql(
				"""insert into `tabEmployee Checkin`
				(name, employee, log_type, time, creation, modified, owner, modified_by, docstatus)
				values (%s, %s, 'IN', %s, %s, %s, 'Administrator', 'Administrator', 0)""",
				(name, employee, now_datetime(), now_datetime(), now_datetime()),
			)
			other.commit()
			with self.assertRaises(frappe.ValidationError) as ctx:
				checkin.create("IN", LAT, LON)
			self.assertIn("already checked in", str(ctx.exception))
		finally:
			frappe.db.rollback()  # release the locking read before the other connection deletes
			other.sql("delete from `tabEmployee Checkin` where name=%s", name)
			other.commit()
			other.close()

	def test_invalid_coordinates_are_rejected(self):
		for lat, lon in (
			(float("nan"), LON),
			(LAT, float("inf")),
			(90.5, LON),
			(-91, LON),
			(LAT, 180.5),
			(LAT, -181),
		):
			with self.subTest(lat=lat, lon=lon):
				with self.assertRaises(frappe.ValidationError) as ctx:
					checkin.create("IN", lat, lon)
				self.assertIn("Invalid location", str(ctx.exception))
		self.assertFalse(frappe.db.exists("Employee Checkin", {"employee": self.seed["employee"]}))

	def test_zero_zero_counts_as_missing_location(self):
		with self.assertRaises(frappe.ValidationError) as ctx:
			checkin.create("IN", 0, 0)
		self.assertIn("Location is required", str(ctx.exception))

	def test_geolocation_on_requires_coordinates(self):
		with self.assertRaises(frappe.ValidationError) as ctx:
			checkin.create("IN")
		self.assertIn("Location is required", str(ctx.exception))

	def test_allow_checkin_off_is_forbidden(self):
		frappe.db.set_single_value("HR Settings", "allow_employee_checkin_from_mobile_app", 0)
		self.assertIs(checkin.status()["allow_checkin"], False)
		with self.assertRaises(frappe.PermissionError):
			checkin.create("IN", LAT, LON)

	def test_administrator_without_employee_is_forbidden(self):
		frappe.set_user("Administrator")
		with self.assertRaises(frappe.PermissionError):
			checkin.status()
		with self.assertRaises(frappe.PermissionError):
			checkin.create("IN", LAT, LON)
