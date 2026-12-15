from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from future.mobile.connect import community, more, social
from future.mobile.connect.context import clear_settings_cache
from future.mobile.tests import seed

SETTINGS = "Future Connect Settings"
SETTING_KEYS = (
	"instagram_url",
	"facebook_url",
	"linkedin_url",
	"youtube_url",
	"website_url",
	"hr_contact_name",
	"hr_contact_phone",
	"hr_contact_email",
	"it_contact_name",
	"it_contact_phone",
	"it_contact_email",
	"support_email",
)
EMP_FIELDS = (
	"date_of_birth",
	"date_of_joining",
	"status",
	"cell_number",
	"reports_to",
	"department",
	"image",
)
TODAY = "2026-12-13"


class TestConnectCommunity(seed.RestoreConnectSettings, IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = seed.run()

	def setUp(self):
		frappe.set_user("Administrator")
		self.fatma = frappe.db.get_value("Employee", {"user_id": seed.EMPLOYEE_USER}, "name")
		self.salim = frappe.db.get_value("Employee", {"user_id": seed.MANAGER_USER}, "name")
		self.saved_emp = {
			e: frappe.db.get_value("Employee", e, list(EMP_FIELDS), as_dict=True)
			for e in (self.fatma, self.salim)
		}
		self.saved = {k: frappe.db.get_single_value(SETTINGS, k) for k in SETTING_KEYS}
		# Celebrations read every Active employee on the site; other employees' real dates (seed HR,
		# leftovers from other suites, demo data) must not leak into the frozen day's lists.
		only_ours = {self.fatma, self.salim}
		active = community._active
		patcher = patch.object(community, "_active", lambda: [r for r in active() if r.name in only_ours])
		patcher.start()
		self.addCleanup(patcher.stop)
		self._quiet()
		frappe.db.delete("Institution Update")
		frappe.db.delete("Connect Course")
		frappe.db.delete("PWA Notification", {"reference_document_type": "Employee"})
		frappe.set_user(seed.EMPLOYEE_USER)

	def tearDown(self):
		frappe.set_user("Administrator")
		for name, vals in self.saved_emp.items():
			frappe.db.set_value("Employee", name, dict(vals), update_modified=False)
		frappe.db.set_single_value(SETTINGS, self.saved)
		clear_settings_cache()
		frappe.db.delete("Institution Update")
		frappe.db.delete("Connect Course")
		frappe.db.delete("PWA Notification", {"reference_document_type": "Employee"})

	def _quiet(self):
		"""Move every test employee's dates away from the frozen day."""
		for e in (self.fatma, self.salim):
			frappe.db.set_value(
				"Employee",
				e,
				{"date_of_birth": "1985-05-05", "date_of_joining": "2020-05-05", "status": "Active"},
				update_modified=False,
			)

	@staticmethod
	def _delete_file(name):
		frappe.set_user("Administrator")
		frappe.delete_doc("File", name, force=True, ignore_permissions=True)

	def _set(self, emp, **vals):
		frappe.db.set_value("Employee", emp, vals, update_modified=False)

	def _names(self, rows):
		return {r["employee"] for r in rows}

	def test_today_birthday_listed(self):
		self._set(self.fatma, date_of_birth="1992-12-13")
		self._set(self.salim, date_of_birth="1980-12-16")
		out = community.celebrations(TODAY)
		self.assertEqual(self._names(out["birthdays"]), {self.fatma})
		item = out["birthdays"][0]
		for key in ("employee", "employee_name", "designation", "department", "image"):
			self.assertIn(key, item)
		self.assertEqual(self._names(out["upcoming_birthdays"]), {self.salim})
		self.assertEqual(out["upcoming_birthdays"][0]["date"], "2026-12-16")

	def test_employee_image_is_site_relative(self):
		self._set(self.fatma, date_of_birth="1992-12-13", image="/files/fatma.png")
		self._set(self.salim, date_of_birth="1992-12-13", image="/private/files/salim.png")
		items = {r["employee"]: r["image"] for r in community.celebrations(TODAY)["birthdays"]}
		self.assertEqual(items[self.fatma], "/files/fatma.png")
		self.assertEqual(items[self.salim], f"{community.PHOTO_METHOD}?employee={self.salim}")

	def test_upcoming_window_excludes_today_and_day_eight(self):
		self._set(self.fatma, date_of_birth="1992-12-13")
		self._set(self.salim, date_of_birth="1980-12-21")
		out = community.celebrations(TODAY)
		self.assertEqual(out["upcoming_birthdays"], [])

	def test_leap_birthday_on_28_feb_in_non_leap_year(self):
		self._set(self.fatma, date_of_birth="1992-02-29")
		self.assertEqual(self._names(community.celebrations("2027-02-28")["birthdays"]), {self.fatma})
		self.assertEqual(community.celebrations("2027-03-01")["birthdays"], [])
		self.assertEqual(self._names(community.celebrations("2028-02-29")["birthdays"]), {self.fatma})
		self.assertEqual(community.celebrations("2028-02-28")["birthdays"], [])

	def test_anniversary_years(self):
		self._set(self.fatma, date_of_joining="2023-12-13")
		self._set(self.salim, date_of_joining="2026-12-13")  # joined today: no anniversary
		out = community.celebrations(TODAY)
		self.assertEqual(len(out["anniversaries"]), 1)
		self.assertEqual(out["anniversaries"][0]["employee"], self.fatma)
		self.assertEqual(out["anniversaries"][0]["years"], 3)

	def test_left_employee_not_celebrated(self):
		self._set(self.salim, date_of_birth="1992-12-13", date_of_joining="2024-12-13", status="Left")
		out = community.celebrations(TODAY)
		self.assertEqual(out["birthdays"], [])
		self.assertEqual(out["anniversaries"], [])

	def test_new_joiner_window(self):
		self._set(self.fatma, date_of_joining="2026-11-13")  # 30 days ago
		self._set(self.salim, date_of_joining="2026-11-12")  # 31 days ago
		out = community.celebrations(TODAY)
		self.assertEqual(self._names(out["new_joiners"]), {self.fatma})

	def test_default_date_is_today(self):
		self._set(self.fatma, date_of_birth="1992-12-13")
		with patch("future.mobile.connect.community.nowdate", return_value=TODAY):
			self.assertEqual(self._names(community.celebrations()["birthdays"]), {self.fatma})

	def test_feed_birthday_and_anniversary_kinds(self):
		self._set(self.fatma, date_of_birth="1992-12-13", date_of_joining="2024-12-13")
		frappe.set_user(seed.EMPLOYEE_USER)
		with patch("future.mobile.connect.community.nowdate", return_value=TODAY):
			births = social.feed(kind="birthday")
			annis = social.feed(kind="anniversary")
		self.assertEqual([b["kind"] for b in births], ["birthday"])
		self.assertEqual(births[0]["employee"], self.fatma)
		self.assertEqual([a["kind"] for a in annis], ["anniversary"])
		self.assertEqual(annis[0]["years"], 2)

	def test_wish_notifies_that_employee_only(self):
		frappe.set_user(seed.MANAGER_USER)
		community.wish(self.fatma, "Happy birthday")
		rows = frappe.get_all(
			"PWA Notification",
			filters={"reference_document_type": "Employee"},
			fields=["to_user", "from_user", "message", "reference_document_name"],
		)
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0].to_user, seed.EMPLOYEE_USER)
		self.assertEqual(rows[0].from_user, seed.MANAGER_USER)
		self.assertIn("Happy birthday", rows[0].message)

	def test_wish_refuses_self_and_userless(self):
		frappe.set_user(seed.EMPLOYEE_USER)
		with self.assertRaises(frappe.ValidationError):
			community.wish(self.fatma)
		frappe.db.set_value("Employee", self.salim, "user_id", None, update_modified=False)
		try:
			with self.assertRaises(frappe.ValidationError):
				community.wish(self.salim)
		finally:
			frappe.db.set_value("Employee", self.salim, "user_id", seed.MANAGER_USER, update_modified=False)

	def test_unpublished_update_hidden(self):
		frappe.set_user("Administrator")
		frappe.get_doc({"doctype": "Institution Update", "title": "Draft", "update_type": "Blog"}).insert()
		pub = frappe.get_doc(
			{"doctype": "Institution Update", "title": "Live", "update_type": "Event", "published": 1}
		).insert()
		self.assertTrue(pub.published_on)
		frappe.set_user(seed.EMPLOYEE_USER)
		rows = community.updates()
		self.assertEqual([r["title"] for r in rows], ["Live"])
		self.assertEqual(community.updates(update_type="Blog"), [])
		with self.assertRaises(frappe.PermissionError):
			frappe.get_doc({"doctype": "Institution Update", "title": "x"}).insert()

	def test_updates_sorted_and_capped(self):
		frappe.set_user("Administrator")
		for i, when in enumerate(("2026-01-01 10:00:00", "2026-03-01 10:00:00")):
			doc = frappe.get_doc({"doctype": "Institution Update", "title": f"U{i}", "published": 1}).insert()
			frappe.db.set_value("Institution Update", doc.name, "published_on", when)
		frappe.set_user(seed.EMPLOYEE_USER)
		self.assertEqual([r["title"] for r in community.updates()], ["U1", "U0"])
		self.assertEqual(len(community.updates(page_length=1)), 1)
		self.assertEqual(len(community.updates(page_length=100000)), 2)

	def test_more_info_contacts_from_settings(self):
		frappe.db.set_single_value(
			SETTINGS,
			{
				"instagram_url": "https://instagram.com/edf",
				"hr_contact_name": "Huda",
				"hr_contact_phone": "111",
				"hr_contact_email": "hr@x.test",
				"it_contact_name": "Ivan",
				"it_contact_phone": "222",
				"it_contact_email": "it@x.test",
				"support_email": "help@x.test",
			},
		)
		clear_settings_cache()
		self._set(self.salim, cell_number="999")
		frappe.set_user("Administrator")
		frappe.db.set_value("Employee", self.fatma, "reports_to", self.salim, update_modified=False)
		frappe.get_doc({"doctype": "Connect Course", "title": "C1", "published": 1, "fees": 100}).insert()
		frappe.get_doc({"doctype": "Connect Course", "title": "C2"}).insert()
		frappe.set_user(seed.EMPLOYEE_USER)
		info = more.info()
		self.assertEqual(info["social_links"]["instagram"], "https://instagram.com/edf")
		self.assertEqual(info["help"]["hr"], {"name": "Huda", "phone": "111", "email": "hr@x.test"})
		self.assertEqual(info["help"]["it"]["name"], "Ivan")
		self.assertEqual(info["help"]["support_email"], "help@x.test")
		self.assertEqual(info["help"]["reporting_manager"]["phone"], "999")
		self.assertEqual([c["title"] for c in info["courses"]], ["C1"])

	def test_more_info_missing_values_are_null(self):
		frappe.db.set_value(
			"Employee", self.fatma, {"reports_to": None, "department": None}, update_modified=False
		)
		frappe.set_user(seed.EMPLOYEE_USER)
		info = more.info()
		self.assertIsNone(info["help"]["hod"])
		self.assertIsNone(info["help"]["reporting_manager"])

	def test_hod_from_department_approver(self):
		dept = frappe.db.get_value("Employee", self.fatma, "department")
		if not dept:
			self.skipTest("seed employee has no department")
		frappe.set_user("Administrator")
		doc = frappe.get_doc("Department", dept)
		before = [r.as_dict() for r in doc.leave_approvers]
		doc.set("leave_approvers", [{"approver": seed.MANAGER_USER}])
		doc.save(ignore_permissions=True)
		try:
			self._set(self.salim, cell_number="777")
			frappe.set_user(seed.EMPLOYEE_USER)
			hod = more.info()["help"]["hod"]
			self.assertEqual(hod["phone"], "777")
			self.assertTrue(hod["name"])
		finally:
			frappe.set_user("Administrator")
			doc.reload()
			doc.set("leave_approvers", [{"approver": r["approver"]} for r in before])
			doc.save(ignore_permissions=True)

	def _with_department_hod(self, hod, approvers):
		"""Fatma's department with custom_hod and leave approvers set; returns a restore callable."""
		dept = frappe.db.get_value("Employee", self.fatma, "department")
		if not dept:
			self.skipTest("seed employee has no department")
		frappe.set_user("Administrator")
		doc = frappe.get_doc("Department", dept)
		before_hod = doc.get("custom_hod")
		before = [r.approver for r in doc.leave_approvers]
		doc.custom_hod = hod
		doc.set("leave_approvers", [{"approver": a} for a in approvers])
		doc.save(ignore_permissions=True)

		def restore():
			frappe.set_user("Administrator")
			doc.reload()
			doc.custom_hod = before_hod
			doc.set("leave_approvers", [{"approver": a} for a in before])
			doc.save(ignore_permissions=True)

		return restore

	def test_hod_from_custom_hod_when_filled(self):
		restore = self._with_department_hod(self.salim, [seed.EMPLOYEE_USER])
		try:
			self._set(self.salim, cell_number="777")
			frappe.set_user(seed.EMPLOYEE_USER)
			hod = more.info()["help"]["hod"]
			self.assertEqual(hod["phone"], "777")
		finally:
			restore()

	def test_hod_empty_custom_hod_falls_back_to_leave_approver(self):
		restore = self._with_department_hod(None, [seed.MANAGER_USER])
		try:
			self._set(self.salim, cell_number="888")
			frappe.set_user(seed.EMPLOYEE_USER)
			hod = more.info()["help"]["hod"]
			self.assertIsNotNone(hod)
			self.assertEqual(hod["phone"], "888")
		finally:
			restore()

	def test_wish_once_per_day(self):
		frappe.set_user(seed.MANAGER_USER)
		community.wish(self.fatma, "One")
		community.wish(self.fatma, "Two")
		self.assertEqual(frappe.db.count("PWA Notification", {"reference_document_type": "Employee"}), 1)

	def test_private_cover_null_public_url(self):
		frappe.set_user("Administrator")
		frappe.get_doc(
			{
				"doctype": "Institution Update",
				"title": "Priv",
				"published": 1,
				"cover_image": "/private/files/a.png",
			}
		).insert()
		frappe.get_doc(
			{"doctype": "Institution Update", "title": "Pub", "published": 1, "cover_image": "/files/b.png"}
		).insert()
		frappe.get_doc(
			{"doctype": "Connect Course", "title": "P", "published": 1, "brochure": "/private/files/c.pdf"}
		).insert()
		frappe.get_doc(
			{"doctype": "Connect Course", "title": "Q", "published": 1, "brochure": "/files/d.pdf"}
		).insert()
		frappe.set_user(seed.EMPLOYEE_USER)
		covers = {r["title"]: r["cover_image"] for r in community.updates()}
		self.assertIsNone(covers["Priv"])
		self.assertEqual(covers["Pub"], "/files/b.png")  # site-relative, not an absolute get_url
		brochures = {c["title"]: c["brochure"] for c in more.info()["courses"]}
		self.assertIsNone(brochures["P"])
		self.assertTrue(brochures["Q"].endswith("/files/d.pdf"))

	def test_photo_requires_file_attached_to_that_employee(self):
		from io import BytesIO

		from PIL import Image

		out = BytesIO()
		Image.new("RGB", (4, 4)).save(out, format="PNG")
		frappe.set_user("Administrator")
		f = frappe.get_doc(
			{
				"doctype": "File",
				"file_name": "ph.png",
				"content": out.getvalue(),
				"is_private": 1,
				"attached_to_doctype": "Employee",
				"attached_to_name": self.salim,
			}
		).insert()
		self.addCleanup(self._delete_file, f.name)
		# fatma's image points at salim's file: refused; salim's own works
		self._set(self.fatma, image=f.file_url)
		self._set(self.salim, image=f.file_url)
		frappe.set_user(seed.EMPLOYEE_USER)
		with self.assertRaises(frappe.PermissionError):
			community.photo(self.fatma)
		community.photo(self.salim)
		self.assertEqual(frappe.local.response.type, "download")
