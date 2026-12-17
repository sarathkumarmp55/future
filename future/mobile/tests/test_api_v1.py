import json

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import get_url

import future.mobile
from future.mobile.api.v1 import bootstrap, profile, public
from future.mobile.auth import ensure_oauth_client
from future.mobile.exceptions import MobileSignInNotConfigured
from future.mobile.tests import seed
from future.mobile.tests.test_mobile_login import _werkzeug_request

COMPANY = "Al Noor Trading LLC"


class TestApiV1(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = seed.run()
		ensure_oauth_client()

	def setUp(self):
		self._old_default = frappe.db.get_default("company")
		frappe.db.set_default("company", COMPANY)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.set_default("company", self._old_default)

	def test_site_info_guest_has_exactly_nine_keys(self):
		frappe.set_user("Guest")
		info = public.site_info()
		self.assertEqual(
			set(info),
			{
				"company",
				"logo_url",
				"accent_light",
				"accent_dark",
				"hr_api_version",
				"min_app_version",
				"oauth_client_id",
				"social_logins",
				"time_zone",
			},
		)
		self.assertEqual(info["company"], COMPANY)
		self.assertEqual(info["hr_api_version"], future.mobile.__version__)
		self.assertTrue(info["oauth_client_id"])
		self.assertTrue(info["min_app_version"])

	def test_version_check_per_app(self):
		frappe.set_user("Guest")
		settings = "Future Connect Settings"
		old_ess = frappe.db.get_single_value(settings, "ess_min_app_version")
		old_latest = frappe.db.get_single_value(settings, "ess_latest_app_version")
		old_hr = frappe.db.get_single_value("HR App Settings", "min_app_version")
		self.addCleanup(frappe.db.set_single_value, settings, "ess_min_app_version", old_ess)
		self.addCleanup(frappe.db.set_single_value, settings, "ess_latest_app_version", old_latest)
		self.addCleanup(frappe.db.set_single_value, "HR App Settings", "min_app_version", old_hr)
		frappe.db.set_single_value("HR App Settings", "min_app_version", "1.0.4")
		frappe.db.set_single_value(settings, "ess_min_app_version", "1.0.0")
		frappe.db.set_single_value(settings, "ess_latest_app_version", "1.2.0")
		with _werkzeug_request(headers={"X-Future-App": "ess"}):
			ess = public.site_info()
		with _werkzeug_request(headers={"X-Future-App": "connect"}):
			connect = public.site_info()
		with _werkzeug_request():
			old_app = public.site_info()
		self.assertEqual(ess["min_app_version"], "1.0.0")
		self.assertEqual(connect["min_app_version"], "1.0.4")
		self.assertEqual(old_app["min_app_version"], "1.0.4")
		self.assertEqual(set(ess), set(connect))
		# Blank ESS value means no check (the app reads an empty string as none).
		frappe.db.set_single_value(settings, "ess_min_app_version", "")
		with _werkzeug_request(headers={"X-Future-App": "ess"}):
			self.assertEqual(public.site_info()["min_app_version"], "")

	def _social_key(self, provider_name: str, enabled: int, icon: str | None = None):
		"""Insert a Social Login Key; its validate() overwrites the icon of well-known providers,
		so the icon is written afterwards."""
		key = frappe.get_doc(
			{
				"doctype": "Social Login Key",
				"provider_name": provider_name,
				"social_login_provider": "Custom",
				"enable_social_login": enabled,
				"client_id": "test-client-id",
				"client_secret": "test-client-secret",
				"authorize_url": "https://idp.example/authorize",
				"access_token_url": "https://idp.example/token",
				"redirect_url": "/api/method/frappe.integrations.oauth2_logins.custom/" + provider_name,
			}
		).insert(ignore_permissions=True)
		if icon:
			frappe.db.set_value("Social Login Key", key.name, "icon", icon)
		return key

	def _clean_social_keys(self):
		"""Start from no Social Login Keys; a savepoint puts the site's own back after the test."""
		frappe.db.savepoint("social_keys")
		self.addCleanup(frappe.db.rollback, save_point="social_keys")
		for name in frappe.get_all("Social Login Key", pluck="name"):
			frappe.delete_doc("Social Login Key", name, force=True, ignore_permissions=True)

	def test_site_info_lists_only_enabled_social_logins(self):
		self._clean_social_keys()
		google = self._social_key("Google", 1, "/files/g.png")
		self._social_key("GitHub", 0)
		self.assertEqual(
			public.site_info()["social_logins"],
			[{"provider": google.name, "label": "Google", "icon_url": get_url("/files/g.png")}],
		)

	def test_site_info_social_logins_sorted_by_label_ignoring_case(self):
		self._clean_social_keys()
		self._social_key("zeta", 1)
		self._social_key("Alpha", 1)
		self._social_key("beta", 1)
		labels = [row["label"] for row in public.site_info()["social_logins"]]
		self.assertEqual(labels, ["Alpha", "beta", "zeta"])
		self.assertTrue(all(row["icon_url"] is None for row in public.site_info()["social_logins"]))

	def test_site_info_without_social_keys_has_empty_list(self):
		self._clean_social_keys()
		self.assertEqual(public.site_info()["social_logins"], [])

	def test_site_info_never_exposes_social_credentials(self):
		self._clean_social_keys()
		self._social_key("Google", 1)
		body = json.dumps(public.site_info())
		self.assertNotIn("client_id", body.replace("oauth_client_id", ""))
		self.assertNotIn("client_secret", body)
		self.assertNotIn("test-client-secret", body)
		self.assertNotIn("test-client-id", body)

	def test_site_info_time_zone_is_the_system_setting(self):
		old = frappe.db.get_single_value("System Settings", "time_zone")
		self.addCleanup(frappe.db.set_single_value, "System Settings", "time_zone", old)
		frappe.db.set_single_value("System Settings", "time_zone", "Asia/Muscat")
		self.assertEqual(public.site_info()["time_zone"], "Asia/Muscat")

	def test_site_info_logo_is_absolute(self):
		old = frappe.db.get_value("Company", COMPANY, "company_logo")
		frappe.db.set_value("Company", COMPANY, "company_logo", "/files/logo.png")
		try:
			self.assertTrue(public.site_info()["logo_url"].startswith("http"))
		finally:
			frappe.db.set_value("Company", COMPANY, "company_logo", old)

	def test_site_info_without_client_raises_not_configured(self):
		from unittest.mock import patch

		with patch("future.mobile.api.v1.public.get_oauth_client_id", return_value=None):
			with self.assertRaises(MobileSignInNotConfigured):
				public.site_info()

	def test_site_info_without_company_raises_not_configured(self):
		frappe.db.set_default("company", None)
		with self.assertRaises(MobileSignInNotConfigured):
			public.site_info()

	def test_bootstrap_fatma(self):
		frappe.set_user("fatma@alnoor.test")
		data = bootstrap.get()
		self.assertEqual(data["employee"]["name"], self.seed["employee"])
		self.assertEqual(data["employee"]["first_name"], "Fatma")
		self.assertEqual(data["user"]["email"], "fatma@alnoor.test")
		self.assertIs(data["is_approver"], False)
		self.assertIsInstance(data["unread_notifications"], int)
		self.assertIsInstance(data["settings"]["allow_checkin"], bool)
		self.assertIsInstance(data["settings"]["geolocation"], bool)

	def test_bootstrap_contact_and_manager(self):
		frappe.set_user("fatma@alnoor.test")
		employee = bootstrap.get()["employee"]
		self.assertEqual(employee["reports_to"]["employee_name"], "Salim Al-Harthy")
		self.assertEqual(set(employee["reports_to"]), {"name", "employee_name", "designation"})
		self.assertEqual(employee["reports_to"]["designation"], "Operations Manager")
		for key in ("cell_number", "company_email"):
			self.assertIn(key, employee)
		before = frappe.db.get_value("Employee", self.seed["employee"], "cell_number")
		self.addCleanup(frappe.db.set_value, "Employee", self.seed["employee"], "cell_number", before)
		frappe.db.set_value("Employee", self.seed["employee"], "cell_number", "+968 9123 4567")
		self.assertEqual(bootstrap.get()["employee"]["cell_number"], "+968 9123 4567")
		frappe.set_user("salim@alnoor.test")
		employee = bootstrap.get()["employee"]
		self.assertIn("reports_to", employee)
		self.assertIsNone(employee["reports_to"])

	def test_bootstrap_employee_has_work_location(self):
		frappe.set_user("fatma@alnoor.test")
		name = self.seed["employee"]
		before = frappe.db.get_value("Employee", name, "custom_work_location")
		self.addCleanup(frappe.db.set_value, "Employee", name, "custom_work_location", before)
		frappe.db.set_value("Employee", name, "custom_work_location", "Kochi")
		self.assertEqual(bootstrap.get()["employee"]["custom_work_location"], "Kochi")

	def test_profile_has_date_of_joining(self):
		from future.mobile.connect import home

		frappe.set_user("fatma@alnoor.test")
		joined = str(frappe.db.get_value("Employee", self.seed["employee"], "date_of_joining"))
		self.assertEqual(str(bootstrap.get()["employee"]["date_of_joining"]), joined)
		self.assertEqual(str(home.bootstrap()["employee"]["date_of_joining"]), joined)

	def test_bootstrap_employee_image_is_site_relative(self):
		frappe.set_user("Administrator")
		before = frappe.db.get_value("Employee", self.seed["employee"], "image")
		self.addCleanup(frappe.db.set_value, "Employee", self.seed["employee"], "image", before)
		frappe.db.set_value("Employee", self.seed["employee"], "image", "/files/fatma.png")
		frappe.set_user("fatma@alnoor.test")
		self.assertEqual(bootstrap.get()["employee"]["image"], "/files/fatma.png")
		frappe.set_user("Administrator")
		frappe.db.set_value("Employee", self.seed["employee"], "image", "/private/files/fatma.png")
		frappe.set_user("fatma@alnoor.test")
		image = bootstrap.get()["employee"]["image"]
		self.assertFalse(image.startswith(("http", "/private/")))
		self.assertIn(f"employee={self.seed['employee']}", image)

	def test_bootstrap_salim_is_approver(self):
		frappe.set_user("salim@alnoor.test")
		self.assertIs(bootstrap.get()["is_approver"], True)

	def test_bootstrap_administrator_has_no_employee(self):
		frappe.set_user("Administrator")
		data = bootstrap.get()
		self.assertIsNone(data["employee"])
		self.assertIs(data["is_approver"], False)

	def test_set_language_rejects_unsupported(self):
		frappe.set_user("fatma@alnoor.test")
		with self.assertRaises(frappe.ValidationError):
			profile.set_language("fr")

	def test_set_language_ar(self):
		frappe.set_user("fatma@alnoor.test")
		try:
			self.assertEqual(profile.set_language("ar"), {"language": "ar"})
			self.assertEqual(frappe.db.get_value("User", "fatma@alnoor.test", "language"), "ar")
		finally:
			frappe.db.set_value("User", "fatma@alnoor.test", "language", "en")
