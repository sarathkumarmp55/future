import frappe
from frappe.utils import today

from future.hr.performance.tests.utils import PerformanceTestCase
from future.mobile.connect import referrals


def _pdf(width: int = 72) -> bytes:
	from io import BytesIO

	from pypdf import PdfWriter

	writer = PdfWriter()
	writer.add_blank_page(width=width, height=72)
	out = BytesIO()
	writer.write(out)
	return out.getvalue()


class TestConnectReferrals(PerformanceTestCase):
	def setUp(self):
		super().setUp()
		self._org()
		self.files = []
		self.set_settings(referrals_enabled=1)

	def tearDown(self):
		frappe.set_user("Administrator")
		for name in frappe.get_all(
			"Employee Referral", {"referrer": ("in", self.employees or [""])}, pluck="name"
		):
			frappe.db.delete("PWA Notification", {"reference_document_name": name})
			frappe.delete_doc("Employee Referral", name, force=True, ignore_permissions=True)
		for name in self.files:
			frappe.delete_doc("File", name, force=True, ignore_permissions=True)
		super().tearDown()

	def cv(self, user=None, file_name="cv.pdf", private=1, content=None, size=None):
		self._pdfs = getattr(self, "_pdfs", 0) + 1
		content = content or _pdf(72 + self._pdfs)  # identical content would share one stored file
		frappe.set_user(user or self.emp_user)
		try:
			doc = frappe.get_doc(
				{
					"doctype": "File",
					"file_name": f"{frappe.generate_hash(length=6)}-{file_name}",
					"is_private": private,
					"content": content,
				}
			).insert(ignore_permissions=True)
		finally:
			frappe.set_user("Administrator")
		if size is not None:
			frappe.db.set_value("File", doc.name, "file_size", size)
		self.files.append(doc.name)
		return doc.file_url

	def values(self, **overrides):
		return {
			"candidate_name": "Anju Nair",
			"applied_designation": "Academic Counsellor",
			"preferred_location": "Kochi",
			"cv_url": self.cv(),
			**overrides,
		}

	def create(self, user=None, **overrides):
		values = self.values(**overrides)
		frappe.set_user(user or self.emp_user)
		try:
			return referrals.create(**values)
		finally:
			frappe.set_user("Administrator")

	def test_referral_requires_all_four(self):
		for key in ("candidate_name", "applied_designation", "preferred_location", "cv_url"):
			for blank in ("", "  ", None):
				with self.assertRaises(frappe.ValidationError, msg=f"{key}={blank!r}"):
					self.create(**{key: blank})
		self.assertFalse(frappe.db.exists("Employee Referral", {"referrer": self.emp}))

	def test_referral_cv_must_be_own_private_pdf_under_10mb(self):
		bad = {
			"someone else's": self.cv(user=self.other_user),
			"public": self.cv(private=0),
			"not a pdf": self.cv(file_name="cv.docx"),
			"too big": self.cv(size=10 * 1024 * 1024 + 1),
			"no such file": "/private/files/not-there.pdf",
		}
		for label, url in bad.items():
			with self.assertRaises(frappe.ValidationError, msg=label):
				self.create(cv_url=url)
		self.assertFalse(frappe.db.exists("Employee Referral", {"referrer": self.emp}))
		# exactly 10 MB is fine
		out = self.create(cv_url=self.cv(size=10 * 1024 * 1024))
		self.assertTrue(frappe.db.exists("Employee Referral", out["name"]))

	def test_referral_fills_referrer_and_notifies_hr(self):
		cv = self.cv()
		out = self.create(cv_url=cv)
		self.assertEqual(list(out), ["name"])
		doc = frappe.get_doc("Employee Referral", out["name"])
		self.assertEqual(doc.first_name, "Anju Nair")
		self.assertEqual(doc.referrer, self.emp)
		self.assertEqual(str(doc.date), today())
		self.assertEqual(doc.status, "Pending")
		self.assertEqual(doc.resume, cv)
		self.assertEqual(doc.custom_applied_designation, "Academic Counsellor")
		self.assertEqual(doc.custom_preferred_location, "Kochi")
		self.assertFalse(doc.email)
		self.assertFalse(doc.for_designation)
		self.assertTrue(
			frappe.db.exists(
				"PWA Notification",
				{
					"to_user": self.hr_user,
					"message": "New referral: Anju Nair for Academic Counsellor",
					"reference_document_type": "Employee Referral",
					"reference_document_name": out["name"],
				},
			)
		)
		# a second referral without an email is not a duplicate of the first
		second = self.create(candidate_name="Biju Menon")
		self.assertNotEqual(second["name"], out["name"])

	def test_employee_cannot_read_referral(self):
		name = self.create()["name"]
		doc = frappe.get_doc("Employee Referral", name)
		self.assertFalse(frappe.has_permission("Employee Referral", "read", doc, user=self.emp_user))
		self.assertFalse(frappe.has_permission("Employee Referral", "read", doc, user=self.other_user))
		self.assertTrue(frappe.has_permission("Employee Referral", "read", doc, user=self.hr_user))
		frappe.set_user(self.emp_user)
		try:
			self.assertEqual(frappe.get_list("Employee Referral", pluck="name"), [])
		finally:
			frappe.set_user("Administrator")
		self.assertFalse(hasattr(referrals, "list") or hasattr(referrals, "mine"))

	def test_disabled_403(self):
		self.set_settings(referrals_enabled=0)
		with self.assertRaises(frappe.PermissionError) as ctx:
			self.create()
		self.assertIn("Not enabled", str(ctx.exception))
		self.assertFalse(frappe.db.exists("Employee Referral", {"referrer": self.emp}))
