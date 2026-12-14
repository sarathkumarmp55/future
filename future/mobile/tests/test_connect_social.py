from io import BytesIO
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from PIL import Image
from werkzeug.datastructures import FileStorage, MultiDict

from future.mobile.connect import social
from future.mobile.connect.context import clear_settings_cache
from future.mobile.tests import seed

HRM_USER = "social-hrm@alnoor.test"
SETTINGS = "Future Connect Settings"


def _png(size=(8, 8)) -> bytes:
	out = BytesIO()
	Image.new("RGB", size, (200, 30, 30)).save(out, format="PNG")
	return out.getvalue()


class TestConnectSocial(seed.RestoreConnectSettings, IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = seed.run()

	def setUp(self):
		frappe.set_user("Administrator")
		self.saved = {
			k: frappe.db.get_single_value(SETTINGS, k) for k in ("post_moderation", "post_image_max_mb")
		}
		frappe.db.set_single_value(SETTINGS, {"post_moderation": 1, "post_image_max_mb": 5})
		clear_settings_cache()
		self._clean()
		if not frappe.db.exists("User", HRM_USER):
			frappe.get_doc(
				{
					"doctype": "User",
					"email": HRM_USER,
					"first_name": "Social",
					"send_welcome_email": 0,
					"roles": [{"role": "HR Manager"}],
				}
			).insert(ignore_permissions=True)

	def tearDown(self):
		frappe.set_user("Administrator")
		self._clean()
		frappe.db.set_single_value(SETTINGS, self.saved)
		clear_settings_cache()

	def _clean(self):
		for dt in ("Social Post Like", "Social Post Comment", "Social Post Report", "Social Post"):
			frappe.db.delete(dt)
		frappe.db.delete("File", {"attached_to_doctype": "Social Post"})
		frappe.db.delete("PWA Notification", {"reference_document_type": "Social Post"})

	def _post(self, content="Hello team", user=seed.EMPLOYEE_USER, approve=True, raw=None):
		frappe.set_user(user)
		post = social.create_post(content, raw)
		frappe.set_user("Administrator")
		if approve:
			frappe.get_doc("Social Post", post["name"]).approve()
		return post["name"]

	def test_post_pending_until_hr_approves(self):
		frappe.set_user(seed.EMPLOYEE_USER)
		post = social.create_post("Hi all")
		frappe.set_user("Administrator")
		self.assertEqual(post["status"], "Pending")
		self.assertTrue(
			frappe.db.exists("PWA Notification", {"to_user": HRM_USER, "reference_document_name": post["name"]})
		)
		doc = frappe.get_doc("Social Post", post["name"])
		doc.approve()
		doc.reload()
		self.assertEqual((doc.status, doc.approved_by), ("Approved", "Administrator"))
		self.assertTrue(
			frappe.db.exists(
				"PWA Notification", {"to_user": seed.EMPLOYEE_USER, "reference_document_name": post["name"]}
			)
		)

	def test_moderation_off_publishes_at_once(self):
		frappe.db.set_single_value(SETTINGS, "post_moderation", 0)
		clear_settings_cache()
		frappe.set_user(seed.EMPLOYEE_USER)
		self.assertEqual(social.create_post("Live")["status"], "Approved")

	def test_reject_needs_reason_and_notifies(self):
		name = self._post(approve=False)
		doc = frappe.get_doc("Social Post", name)
		with self.assertRaises(frappe.ValidationError):
			doc.reject("  ")
		doc.reload()
		doc.reject("Off topic")
		self.assertEqual(frappe.db.get_value("Social Post", name, "status"), "Rejected")
		self.assertTrue(
			frappe.db.exists("PWA Notification", {"to_user": seed.EMPLOYEE_USER, "message": ("like", "%rejected%")})
		)

	def test_feed_only_approved(self):
		pending = self._post("Pending one", approve=False)
		approved = self._post("Approved one")
		frappe.set_user(seed.MANAGER_USER)
		names = [p["name"] for p in social.feed()]
		self.assertIn(approved, names)
		self.assertNotIn(pending, names)
		self.assertEqual([p["name"] for p in social.slider()], [approved])
		self.assertEqual(social.feed(kind="birthday"), [])
		self.assertEqual(social.feed(kind="events"), [])
		with self.assertRaises(frappe.PermissionError):
			social.image(pending)

	def test_create_idempotent_per_request_id(self):
		rid = "a" * 32
		frappe.set_user(seed.EMPLOYEE_USER)
		first = social.create_post("Once", None, rid)
		second = social.create_post("Once", None, rid)
		self.assertFalse(first["duplicate"])
		self.assertTrue(second["duplicate"])
		self.assertEqual(second["name"], first["name"])
		self.assertEqual(frappe.db.count("Social Post", {"content": "Once"}), 1)
		# without a request id every call posts
		social.create_post("Twice")
		social.create_post("Twice")
		self.assertEqual(frappe.db.count("Social Post", {"content": "Twice"}), 2)

	def test_same_request_id_other_user_gets_own_post(self):
		rid = "b" * 32
		frappe.set_user(seed.EMPLOYEE_USER)
		mine = social.create_post("Mine", None, rid)
		frappe.set_user(seed.MANAGER_USER)
		theirs = social.create_post("Theirs", None, rid)
		self.assertNotEqual(theirs["name"], mine["name"])
		self.assertFalse(theirs["duplicate"])
		self.assertEqual(frappe.db.count("Social Post", {"request_id": rid}), 2)

	def test_bad_request_id_refused(self):
		frappe.set_user(seed.EMPLOYEE_USER)
		with self.assertRaises(frappe.ValidationError):
			social.create_post("x", None, "not-a-valid-id")

	def test_own_pending_post_in_feed_only_for_author(self):
		pending = self._post("Waiting", approve=False)
		approved = self._post("Live")
		frappe.set_user(seed.EMPLOYEE_USER)
		feed = social.feed()
		by_name = {p["name"]: p for p in feed}
		self.assertEqual((by_name[pending]["status"], by_name[pending]["mine"]), ("Pending", True))
		self.assertEqual([p["name"] for p in feed], [approved, pending])  # newest first
		self.assertEqual([p["name"] for p in social.feed(start=1, page_length=1)], [pending])
		self.assertEqual([p["name"] for p in social.slider()], [approved])  # slider stays approved-only
		frappe.set_user(seed.MANAGER_USER)
		self.assertEqual([p["name"] for p in social.feed()], [approved])
		with self.assertRaises(frappe.DoesNotExistError):
			social.like(pending)

	def test_own_pending_event_in_events_feed(self):
		name = self._post("Offsite", approve=False)
		frappe.db.set_value("Social Post", name, "post_type", "Event")
		frappe.set_user(seed.EMPLOYEE_USER)
		self.assertEqual([p["name"] for p in social.feed(kind="events")], [name])
		frappe.set_user(seed.MANAGER_USER)
		self.assertEqual(social.feed(kind="events"), [])

	def test_pending_image_owner_only(self):
		name = self._post(raw=_png(), approve=False)
		frappe.set_user(seed.EMPLOYEE_USER)
		social.image(name)
		self.assertEqual(frappe.local.response.content_type, "image/png")
		frappe.set_user(seed.MANAGER_USER)
		with self.assertRaises(frappe.PermissionError):
			social.image(name)

	def test_events_kind(self):
		name = self._post("Offsite")
		frappe.db.set_value("Social Post", name, "post_type", "Event")
		frappe.set_user(seed.MANAGER_USER)
		self.assertEqual([p["name"] for p in social.feed(kind="events")], [name])

	def test_like_toggles_count(self):
		name = self._post()
		frappe.set_user(seed.MANAGER_USER)
		self.assertEqual(social.like(name), {"liked": True, "like_count": 1})
		self.assertTrue(social.feed()[0]["liked"])
		self.assertEqual(social.like(name), {"liked": False, "like_count": 0})
		self.assertEqual(frappe.db.get_value("Social Post", name, "like_count"), 0)

	def test_reactions_need_approved_post(self):
		name = self._post(approve=False)
		frappe.set_user(seed.MANAGER_USER)
		for call in (lambda: social.like(name), lambda: social.comment(name, "x"), lambda: social.report(name, "x")):
			with self.assertRaises(frappe.DoesNotExistError):
				call()

	def test_comment_limits_and_count(self):
		name = self._post()
		frappe.set_user(seed.MANAGER_USER)
		with self.assertRaises(frappe.ValidationError):
			social.comment(name, "x" * 1001)
		social.comment(name, "x" * 1000)
		self.assertEqual(frappe.db.get_value("Social Post", name, "comment_count"), 1)
		with self.assertRaises(frappe.ValidationError):
			social.create_post("y" * 2001)

	def test_comment_delete_rights(self):
		name = self._post()
		frappe.set_user(seed.MANAGER_USER)
		c = social.comment(name, "nice")["name"]
		frappe.set_user(seed.HR_USER)  # neither author nor post owner nor HR Manager
		with self.assertRaises(frappe.PermissionError):
			social.delete_comment(c)
		frappe.set_user(seed.EMPLOYEE_USER)  # the post's owner
		self.assertEqual(social.delete_comment(c), {"comment_count": 0})
		self.assertEqual(frappe.db.get_value("Social Post Comment", c, "deleted"), 1)
		self.assertEqual(social.comments(name), [])
		frappe.set_user(seed.MANAGER_USER)  # the author deletes theirs
		c2 = social.comment(name, "again")["name"]
		self.assertEqual(social.delete_comment(c2), {"comment_count": 0})

	def test_report_once(self):
		name = self._post()
		frappe.set_user(seed.MANAGER_USER)
		social.report(name, "spam")
		social.report(name, "spam again")
		self.assertEqual(frappe.db.count("Social Post Report", {"post": name}), 1)

	def test_image_stored_private_and_served_by_status(self):
		name = self._post(raw=_png(), approve=False)
		f = frappe.get_all("File", filters={"attached_to_doctype": "Social Post", "attached_to_name": name}, fields=["is_private", "file_url"])
		self.assertEqual(len(f), 1)
		self.assertEqual(f[0].is_private, 1)
		frappe.set_user(seed.MANAGER_USER)
		with self.assertRaises(frappe.PermissionError):
			social.image(name)  # still pending, not the author
		frappe.set_user(seed.EMPLOYEE_USER)
		social.image(name)  # the author
		self.assertEqual(frappe.local.response.content_type, "image/png")
		frappe.set_user("Administrator")
		frappe.get_doc("Social Post", name).approve()
		frappe.set_user(seed.MANAGER_USER)
		social.image(name)

	def test_image_refused_to_non_employee(self):
		name = self._post(raw=_png())
		frappe.set_user(HRM_USER)  # a signed-in user without an Employee
		with self.assertRaises(frappe.PermissionError):
			social.image(name)

	def test_image_too_large_rejected(self):
		frappe.db.set_single_value(SETTINGS, "post_image_max_mb", 1)
		clear_settings_cache()
		before = (frappe.db.count("Social Post"), frappe.db.count("File"))
		frappe.set_user(seed.EMPLOYEE_USER)
		with self.assertRaisesRegex(frappe.ValidationError, r"Image must be smaller than 1 MB\."):
			social.create_post("Big", b"\x89PNG\r\n\x1a\n" + b"0" * 1_048_576)
		self.assertEqual((frappe.db.count("Social Post"), frappe.db.count("File")), before)

	def test_non_image_rejected(self):
		before = (frappe.db.count("Social Post"), frappe.db.count("File"))
		frappe.set_user(seed.EMPLOYEE_USER)
		for raw in (b"%PDF-1.4 not an image", b"GIF89a....", b"\x89PNG\r\n\x1a\n truncated"):
			with self.assertRaisesRegex(frappe.ValidationError, "JPG or PNG"):
				social.create_post("Bad", raw)
		self.assertEqual((frappe.db.count("Social Post"), frappe.db.count("File")), before)

	def test_employees_cannot_write_directly(self):
		frappe.set_user(seed.EMPLOYEE_USER)
		for dt in ("Social Post", "Social Post Like", "Social Post Comment", "Social Post Report"):
			self.assertFalse(frappe.has_permission(dt, "create"))
			self.assertFalse(frappe.has_permission(dt, "write"))

	def _upload(self, raw, field="image"):
		storage = FileStorage(stream=BytesIO(raw), filename="x.png", name=field)
		request = frappe._dict(files=MultiDict([(field, storage)]), headers={})
		frappe.set_user(seed.EMPLOYEE_USER)
		with patch.object(frappe.local, "request", request, create=True):
			return social.create("Via upload")

	def _counts(self):
		return frappe.db.count("Social Post"), frappe.db.count("File")

	def test_multipart_good_upload(self):
		post = self._upload(_png())
		self.assertEqual(post["status"], "Pending")
		self.assertIn(post["name"], post["image_url"])
		self.assertEqual(frappe.db.count("File", {"attached_to_name": post["name"], "is_private": 1}), 1)

	def test_multipart_oversize_and_non_image_write_nothing(self):
		frappe.db.set_single_value(SETTINGS, "post_image_max_mb", 1)
		clear_settings_cache()
		before = self._counts()
		with self.assertRaisesRegex(frappe.ValidationError, r"Image must be smaller than 1 MB\."):
			self._upload(b"\x89PNG\r\n\x1a\n" + b"0" * 1_048_576)
		with self.assertRaisesRegex(frappe.ValidationError, "JPG or PNG"):
			self._upload(b"%PDF-1.4 nope")
		with self.assertRaisesRegex(frappe.ValidationError, "JPG or PNG"):
			self._upload(b"")  # present but empty
		self.assertEqual(self._counts(), before)

	def test_image_as_form_field_refused(self):
		request = frappe._dict(files=MultiDict(), headers={})
		frappe.set_user(seed.EMPLOYEE_USER)
		frappe.form_dict.image = "data:image/png;base64,AAAA"
		before = self._counts()
		try:
			with (
				patch.object(frappe.local, "request", request, create=True),
				self.assertRaisesRegex(frappe.ValidationError, "multipart file part named image"),
			):
				social.create("Oops")
		finally:
			frappe.form_dict.pop("image", None)
		self.assertEqual(self._counts(), before)
