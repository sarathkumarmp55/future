import shutil

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import getdate, today

from future.hr.appointment import ctc_in_words, prepare

FORMAT = "Appointment Letter"
DESIGNATION = "ZZ Appointment Test Role"
PLAIN_DESIGNATION = "ZZ Appointment Plain Role"


def _company():
	return frappe.db.get_value("Company", {}, "name", order_by="creation asc")


def _designation(name, description=None):
	if not frappe.db.exists("Designation", name):
		frappe.get_doc({"doctype": "Designation", "designation_name": name}).insert(ignore_permissions=True)
	frappe.db.set_value("Designation", name, "description", description)
	return name


def _employee(**values):
	doc = frappe.get_doc(
		{
			"doctype": "Employee",
			"first_name": "Appointment",
			"last_name": "Tester",
			"gender": "Female",
			"date_of_birth": "1995-05-05",
			"date_of_joining": "2026-01-05",
			"company": _company(),
			"status": "Active",
			"custom_payroll_group": "Staff",
			"designation": _designation(PLAIN_DESIGNATION),
			"ctc": 360000,
			**values,
		}
	)
	return doc.insert(ignore_permissions=True)


class TestAppointmentLetter(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		from future.hr.appointment import ensure_setup

		ensure_setup()

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_ctc_in_words(self):
		self.assertEqual(ctc_in_words(360000), "Rupees Three Lakh Sixty Thousand Only")
		self.assertEqual(
			ctc_in_words(12345678.5),
			"Rupees One Crore Twenty Three Lakh Forty Five Thousand Six Hundred Seventy Eight"
			" and Fifty Paise Only",
		)
		self.assertEqual(ctc_in_words(100000), "Rupees One Lakh Only")
		self.assertEqual(ctc_in_words(1015), "Rupees One Thousand Fifteen Only")

	def test_prepare_refuses_missing_fields(self):
		for field, label in (("ctc", "CTC"), ("designation", "Designation")):
			emp = _employee(**{field: None})
			with self.assertRaises(frappe.ValidationError) as caught:
				prepare(emp.name)
			self.assertIn(label, str(caught.exception))
			self.assertFalse(frappe.db.get_value("Employee", emp.name, "custom_appointment_ref"))
		emp = _employee()
		frappe.db.set_value("Employee", emp.name, "date_of_joining", None)
		with self.assertRaises(frappe.ValidationError) as caught:
			prepare(emp.name)
		self.assertIn("Date of Joining", str(caught.exception))

	def test_prepare_is_idempotent(self):
		emp = _employee()
		first = prepare(emp.name)
		self.assertTrue(first["ref"].startswith(f"EDF/HR/AL/{getdate().year}/"), first["ref"])
		self.assertEqual(getdate(first["date"]), getdate(today()))
		frappe.db.set_value("Employee", emp.name, "custom_appointment_date", "2026-01-01")
		second = prepare(emp.name)
		self.assertEqual(second["ref"], first["ref"])
		self.assertEqual(getdate(second["date"]), getdate("2026-01-01"))
		other = prepare(_employee().name)
		self.assertNotEqual(other["ref"], first["ref"])

	def test_prepare_hr_only(self):
		emp = _employee()
		email = "appointment.noperm@example.com"
		if not frappe.db.exists("User", email):
			frappe.get_doc(
				{
					"doctype": "User",
					"email": email,
					"first_name": "No",
					"send_welcome_email": 0,
					"roles": [{"role": "Employee"}],
				}
			).insert(ignore_permissions=True)
		frappe.set_user(email)
		with self.assertRaises(frappe.PermissionError):
			prepare(emp.name)
		frappe.set_user("Administrator")
		self.assertFalse(frappe.db.get_value("Employee", emp.name, "custom_appointment_ref"))

	def test_render_escapes_and_breaks_address(self):
		emp = _employee(current_address="12 <b>Main</b> Road\nEranhipalam\r\nKozhikode – 673006")
		prepare(emp.name)
		html = frappe.get_print("Employee", emp.name, FORMAT)
		self.assertIn("12 &lt;b&gt;Main&lt;/b&gt; Road<br>Eranhipalam<br>Kozhikode – 673006", html)
		self.assertNotIn("<b>Main</b>", html)
		self.assertIn("Dear Ms. Appointment Tester,", html)

		fallback = _employee(current_address=None, permanent_address="House 7\nCalicut", gender="Male")
		html = frappe.get_print("Employee", fallback.name, FORMAT)
		self.assertIn("House 7<br>Calicut", html)
		self.assertIn("Dear Mr. Appointment Tester,", html)

	def test_print_format_renders_with_letterhead(self):
		_designation(DESIGNATION, "Lead the <script>team</script>\nOwn the targets")
		emp = _employee(designation=DESIGNATION)
		ref = prepare(emp.name)["ref"]
		html = frappe.get_print("Employee", emp.name, FORMAT)
		for text in (
			ref,
			"Appointment Tester",
			"APPOINTMENT LETTER-CUM-EMPLOYMENT AGREEMENT",
			"Subject: Appointment for post of ZZ Appointment Test Role",
			"₹3,60,000 (Rupees Three Lakh Sixty Thousand Only)",
			"with effect from 05/01/2026.",
			"for a period of Six (6) months",
			"21. EMPLOYEE WARRANTIES",
			"Your employment with the Company shall not violate any previous contractual obligations.",
			"Any misrepresentation may result in disciplinary action, including termination.",
			"ACCEPTANCE &amp; DECLARATION",
			"letterhead_a4.png",
			'id="annexure-a"',
			"Lead the &lt;script&gt;team&lt;/script&gt;",
		):
			self.assertIn(text, html)
		self.assertNotIn("<script>team", html)

		plain = _employee()
		prepare(plain.name)
		plain_html = frappe.get_print("Employee", plain.name, FORMAT)
		self.assertNotIn('id="annexure-a"', plain_html)
		# section 4 names Annexure A whether or not it is printed
		self.assertIn("Annexure A – Job Description &amp; Responsibilities", plain_html)

		self._check_pdf(emp.name, html)

	def _check_pdf(self, employee, html):
		from io import BytesIO
		from unittest.mock import patch

		from pypdf import PdfReader, PdfWriter

		from future.hr.appointment import letter_pdf

		# 1. Frappe's PDF of this format goes through letter_pdf, which stamps every page.
		blank = PdfWriter()
		for _i in range(3):
			blank.add_blank_page(595.28, 841.89)
		buf = BytesIO()
		blank.write(buf)
		with patch("frappe.utils.pdf.get_pdf", return_value=buf.getvalue()) as wkhtmltopdf:
			pdf = frappe.get_print("Employee", employee, FORMAT, as_pdf=True)
		wkhtmltopdf.assert_called_once()
		self._assert_stamped(PdfReader(BytesIO(pdf)).pages, 3)

		# 2. The real wkhtmltopdf render. The page links the site's CSS by URL; a test site is not
		# served, so the CSS is inlined from sites/assets (on a served site Frappe fetches it).
		if not shutil.which("wkhtmltopdf"):
			self.skipTest("wkhtmltopdf not installed: PDF render check skipped")
		pages = PdfReader(BytesIO(letter_pdf(FORMAT, _offline(html), {}, None))).pages
		self._assert_stamped(pages, 9)
		text = "".join(page.extract_text() for page in pages)
		self.assertIn("EMPLOYEE WARRANTIES", text)
		self.assertIn(f"Page 1 of {len(pages)}", " ".join(pages[0].extract_text().split()))

	def _assert_stamped(self, pages, at_least):
		self.assertGreaterEqual(len(pages), at_least)
		for page in pages:
			self.assertTrue(page["/Resources"].get("/XObject"), "page without the letterhead")


def _offline(html):
	"""The print page with its stylesheets inlined and scripts dropped (no web server needed)."""
	import os
	import re

	def inline(match):
		path = os.path.join(frappe.local.sites_path, "assets", match.group(1).split("?")[0])
		with open(path) as f:
			return f"<style>{f.read()}</style>"

	html = re.sub(r'<link[^>]+href="[^"]*/assets/([^"]+\.css)"[^>]*>', inline, html)
	return re.sub(r'<script[^>]+src="[^"]*"[^>]*></script>', "", html)
