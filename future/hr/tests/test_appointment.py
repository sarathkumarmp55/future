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

		# the Print menu before the Employee button: no number yet
		draft = frappe.get_print("Employee", _employee().name, FORMAT)
		self.assertIn("Ref. No.: DRAFT", draft)
		self.assertIn('<p class="right">DRAFT</p>', draft)

	def test_prepare_fills_a_missing_date(self):
		emp = _employee()
		frappe.db.set_value("Employee", emp.name, "custom_appointment_ref", "EDF/HR/AL/IMPORTED/1")
		result = prepare(emp.name)
		self.assertEqual(result["ref"], "EDF/HR/AL/IMPORTED/1")
		self.assertEqual(getdate(result["date"]), getdate(today()))
		self.assertEqual(
			getdate(frappe.db.get_value("Employee", emp.name, "custom_appointment_date")), getdate(today())
		)

	def test_hr_user_can_prepare_and_download(self):
		emp = _employee()
		email = "appointment.hruser@example.com"
		if not frappe.db.exists("User", email):
			frappe.get_doc(
				{
					"doctype": "User",
					"email": email,
					"first_name": "Hr",
					"send_welcome_email": 0,
					"roles": [{"role": "HR User"}, {"role": "Employee"}],
				}
			).insert(ignore_permissions=True)
		frappe.set_user(email)
		self.assertTrue(prepare(emp.name)["ref"])
		self.assertTrue(self._download(emp.name).startswith(b"%PDF"))

	def test_download_letter_has_letterhead_and_font(self):
		emp = _employee()
		pdf = self._download(emp.name)
		self.assertEqual(frappe.local.response.type, "pdf")
		self.assertEqual(frappe.local.response.filename, "Appointment Letter - Appointment Tester.pdf")
		self.assertTrue(frappe.db.get_value("Employee", emp.name, "custom_appointment_ref"))

		from io import BytesIO

		from pypdf import PdfReader

		pages = PdfReader(BytesIO(pdf)).pages
		self.assertGreaterEqual(len(pages), 6)
		fonts = set()
		for page in pages:
			resources = page["/Resources"]
			# the letterhead is stamped under every page
			self.assertTrue(resources.get("/XObject"), "page without the letterhead")
			for font in (resources.get("/Font") or {}).values():
				fonts.add(str(font.get_object()["/BaseFont"]))
		html = frappe.get_print("Employee", emp.name, FORMAT)
		self.assertIn('@font-face { font-family: "Caladea"; font-weight: bold;', html)
		for weight, name in (("normal", "Regular"), ("bold", "Bold")):
			asset = frappe.utils.get_url(f"/assets/future/fonts/Caladea-{name}.ttf")
			self.assertIn(f'src: url("{asset}") format("truetype"), url("data:font/truetype;charset=utf-8;base64,', html)
		self.assertEqual(html.count("page-break-before: always"), 1)  # Annexure A only
		self.assertIn("@media print { .print-format { margin: 0 !important; padding: 0 !important;", html)
		self.assertEqual(html.count('url("data:font/truetype;charset=utf-8;base64,'), 2)
		self.assertIn(
			'.print-format .apl, .print-format .apl * { font-family: Caladea, Cambria, "Times New Roman", Times, serif !important; }',
			html,
		)
		if _renderer_loads_web_fonts():
			self.assertTrue(any("Caladea" in f for f in fonts), fonts)
			self.assertTrue(any("Caladea-Bold" in f for f in fonts), fonts)
		else:
			print("wkhtmltopdf here loads no web font (embedded fonts: %s): PDF font check skipped" % fonts)
		text = "".join(page.extract_text() for page in pages)
		self.assertIn("EMPLOYEE WARRANTIES", text)
		self.assertIn(f"Page 1 of {len(pages)}", " ".join(pages[0].extract_text().split()))

	def _download(self, employee):
		if not shutil.which("wkhtmltopdf"):
			self.skipTest("wkhtmltopdf not installed: PDF check skipped")
		from future.hr.appointment import download_letter

		frappe.local.response = frappe._dict()
		download_letter(employee)
		return frappe.local.response.filecontent


def _renderer_loads_web_fonts() -> bool:
	"""Whether this machine's wkhtmltopdf embeds an @font-face font at all (the macOS build embeds
	Helvetica for every font, system or web; Linux builds load them)."""
	from io import BytesIO

	from frappe.utils.pdf import get_pdf
	from pypdf import PdfReader

	from future.hr.appointment import FONTS, _data_uri

	html = (
		'<html><head><style>@font-face { font-family: "Probe"; src: url("%s") format("truetype"); }'
		" .print-format p { font-family: Probe; }</style></head>"
		'<body><div class="print-format"><p>probe</p></div></body></html>'
	) % _data_uri(FONTS["normal"], "font/ttf")
	page = PdfReader(BytesIO(get_pdf(html))).pages[0]
	fonts = (page["/Resources"].get("/Font") or {}).values()
	return any("Caladea" in str(f.get_object()["/BaseFont"]) for f in fonts)
