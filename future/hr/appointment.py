"""Appointment Letter: the client's "Appointment Letter - Final" printed from an Employee on the
Edfuture letterhead (Print Format "Appointment Letter").

- `prepare` gives the letter its Ref. No. and date on the first print (Employee form button) and
  keeps them on reprints.
- `letter_context` fills the template from the Employee (Jinja method, see hooks.jinja).
- `download_letter` (Employee button) returns the PDF: wkhtmltopdf, then the full-page letterhead
  stamped under every page (wkhtmltopdf cannot repeat a page background itself). The Print menu
  of the format is a preview without the letterhead pages.
"""

import functools
import os
import re
from io import BytesIO

import frappe
from frappe import _
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields
from frappe.utils import cint, escape_html, flt, fmt_money, formatdate, today

PRINT_FORMAT = "Appointment Letter"
SETTINGS = "Future HR Settings"
HR_ROLES = ("HR Manager", "HR User", "System Manager")
SETTINGS_FIELDS = (
	"appointment_signatory_name",
	"appointment_signatory_title",
	"appointment_probation_months",
	"appointment_ref_series",
)
DEFAULT_SERIES = "EDF/HR/AL/.YYYY./.####"
LETTERHEAD = ("future", "public", "images", "letterhead_a4.png")
SEAL = ("future", "public", "images", "edfuture_seal.png")
# Caladea (SIL OFL), metric-compatible with the docx's Cambria
FONTS = {
	"normal": ("future", "public", "fonts", "Caladea-Regular.ttf"),
	"bold": ("future", "public", "fonts", "Caladea-Bold.ttf"),
}
DRAFT = "DRAFT"
BLANK = "________________"

CUSTOM_FIELDS = {
	"Employee": [
		{
			"fieldname": "custom_appointment_section",
			"label": "Appointment Letter",
			"fieldtype": "Section Break",
			"collapsible": 1,
			"insert_after": "custom_work_location",
		},
		{
			"fieldname": "custom_appointment_ref",
			"label": "Appointment Letter Ref. No.",
			"fieldtype": "Data",
			"read_only": 1,
			"no_copy": 1,
			"reqd": 0,
			"insert_after": "custom_appointment_section",
		},
		{
			"fieldname": "custom_appointment_date",
			"label": "Appointment Letter Date",
			"fieldtype": "Date",
			"read_only": 1,
			"no_copy": 1,
			"reqd": 0,
			"insert_after": "custom_appointment_ref",
		},
	]
}

# the Employee fields the letter cannot do without, with the label prepare() names
REQUIRED = (("ctc", "CTC"), ("date_of_joining", "Date of Joining"), ("designation", "Designation"))


def ensure_setup():
	"""after_migrate: the Employee fields, and the settings' defaults while never saved."""
	from future.setup.install import ensure_single_defaults

	create_custom_fields(CUSTOM_FIELDS, update=True)
	ensure_single_defaults(SETTINGS, SETTINGS_FIELDS)


@frappe.whitelist(methods=["POST"])
def prepare(employee: str) -> dict:
	"""Ref. No. and date of the employee's letter: assigned on the first call, kept after."""
	frappe.only_for(HR_ROLES)
	doc = frappe.get_doc("Employee", employee)
	doc.check_permission("write")
	missing = [_(label) for field, label in REQUIRED if not doc.get(field)]
	if missing:
		frappe.throw(
			_("Fill {0} on the Employee before printing the Appointment Letter.").format(", ".join(missing)),
			title=_("Appointment Letter"),
		)
	# lock the row: two clicks at once must not take two numbers
	ref, date = frappe.db.get_value(
		"Employee", employee, ["custom_appointment_ref", "custom_appointment_date"], for_update=True
	)
	if not ref:
		from frappe.model.naming import make_autoname

		series = frappe.db.get_single_value(SETTINGS, "appointment_ref_series") or DEFAULT_SERIES
		ref, date = make_autoname(series, "Employee"), today()
		frappe.db.set_value(
			"Employee",
			employee,
			{"custom_appointment_ref": ref, "custom_appointment_date": date},
			update_modified=False,
		)
	elif not date:
		date = today()
		frappe.db.set_value("Employee", employee, "custom_appointment_date", date, update_modified=False)
	return {"ref": ref, "date": str(date)}


# ---------------------------------------------------------------- template context

_ONES = (
	"",
	"One",
	"Two",
	"Three",
	"Four",
	"Five",
	"Six",
	"Seven",
	"Eight",
	"Nine",
	"Ten",
	"Eleven",
	"Twelve",
	"Thirteen",
	"Fourteen",
	"Fifteen",
	"Sixteen",
	"Seventeen",
	"Eighteen",
	"Nineteen",
)
_TENS = ("", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety")


def _below_thousand(n: int) -> list[str]:
	words = []
	if n >= 100:
		words += [_ONES[n // 100], "Hundred"]
		n %= 100
	if n >= 20:
		words.append(_TENS[n // 10])
		n %= 10
	if n:
		words.append(_ONES[n])
	return words


def number_in_words(n: int) -> str:
	"""Indian system, Title Case: 12345678 -> One Crore Twenty Three Lakh Forty Five Thousand ..."""
	if n == 0:
		return "Zero"
	words = []
	crore, n = divmod(n, 10_000_000)
	if crore:
		words += [number_in_words(crore), "Crore"]
	for unit, label in ((100_000, "Lakh"), (1000, "Thousand")):
		part, n = divmod(n, unit)
		if part:
			words += [*_below_thousand(part), label]
	words += _below_thousand(n)
	return " ".join(words)


def ctc_in_words(amount) -> str:
	rupees, paise = divmod(round(flt(amount) * 100), 100)
	text = "Rupees " + number_in_words(int(rupees))
	if paise:
		text += f" and {number_in_words(int(paise))} Paise"
	return text + " Only"


def _lines(text: str | None) -> str:
	"""Escaped, one <br> per line; blank lines dropped."""
	lines = [escape_html(line.strip()) for line in (text or "").replace("\r", "").split("\n")]
	return "<br>".join(line for line in lines if line)


def _salutation(doc) -> str:
	salutation = (doc.salutation or "").strip()
	if not salutation:
		salutation = {"Male": "Mr", "Female": "Ms"}.get(doc.gender, "Mr./Ms")
	if salutation in ("Mr", "Ms", "Mrs", "Dr", "Mr./Ms"):
		salutation += "."
	return escape_html(salutation)


@functools.cache
def _data_uri(parts: tuple, mime: str = "image/png") -> str:
	import base64

	with open(frappe.get_app_path(*parts), "rb") as f:
		return f"data:{mime};base64," + base64.b64encode(f.read()).decode()


def letter_context(doc) -> dict:
	"""Every value the template prints, already escaped (Jinja method)."""
	settings = frappe.get_cached_doc(SETTINGS)
	ctc = flt(doc.ctc)
	department = doc.department and (
		frappe.db.get_value("Department", doc.department, "department_name") or doc.department
	)
	reports_to = doc.reports_to and frappe.db.get_value("Employee", doc.reports_to, "employee_name")
	description = doc.designation and frappe.db.get_value("Designation", doc.designation, "description")
	months = cint(settings.appointment_probation_months) or 6
	esc = lambda value: escape_html(value) if value else BLANK  # noqa: E731

	return frappe._dict(
		# before prepare() (the Print menu): a draft, no number
		ref=escape_html(doc.custom_appointment_ref) if doc.custom_appointment_ref else DRAFT,
		date=formatdate(doc.custom_appointment_date, "dd/mm/yyyy")
		if doc.custom_appointment_ref and doc.custom_appointment_date
		else DRAFT,
		salutation=_salutation(doc),
		name=escape_html(doc.employee_name or ""),
		address=_lines(doc.current_address) or _lines(doc.permanent_address),
		designation=esc(doc.designation),
		department=esc(department),
		joining_date=formatdate(doc.date_of_joining, "dd/mm/yyyy") if doc.date_of_joining else BLANK,
		ctc=fmt_money(ctc, precision=0 if ctc == int(ctc) else 2, format="#,##,###.##") if ctc else BLANK,
		ctc_words=ctc_in_words(ctc) if ctc else BLANK,
		reports_to=esc(reports_to),
		place=esc(doc.get("custom_work_location") or doc.get("branch")),
		probation=f"{number_in_words(months)} ({months})",
		signatory_name=escape_html(settings.appointment_signatory_name or ""),
		signatory_title=escape_html(settings.appointment_signatory_title or ""),
		annexure=_lines(description),
		seal=_data_uri(SEAL),
		font_normal=_data_uri(FONTS["normal"], "font/truetype;charset=utf-8"),
		font_bold=_data_uri(FONTS["bold"], "font/truetype;charset=utf-8"),
		font_normal_url=frappe.utils.get_url("/assets/future/fonts/Caladea-Regular.ttf"),
		font_bold_url=frappe.utils.get_url("/assets/future/fonts/Caladea-Bold.ttf"),
		letterhead="/assets/future/images/letterhead_a4.png",
	)


# ---------------------------------------------------------------- PDF


@functools.cache
def _letterhead_pdf(mtime: float) -> bytes:
	"""The letterhead image as a one-page PDF (cached per file version)."""
	from PIL import Image

	image = Image.open(frappe.get_app_path(*LETTERHEAD))
	if image.mode != "RGB":
		background = Image.new("RGB", image.size, "white")
		background.paste(image, mask=image.getchannel("A") if "A" in image.getbands() else None)
		image = background
	out = BytesIO()
	image.save(out, "PDF", resolution=image.width / (210 / 25.4), quality=92)
	return out.getvalue()


def stamp_letterhead(pdf: bytes) -> bytes:
	"""Put the full-page letterhead under every page of `pdf`."""
	from pypdf import PdfReader, PdfWriter, Transformation

	path = frappe.get_app_path(*LETTERHEAD)
	letterhead = PdfReader(BytesIO(_letterhead_pdf(os.path.getmtime(path)))).pages[0]
	lw, lh = float(letterhead.mediabox.width), float(letterhead.mediabox.height)
	writer = PdfWriter(clone_from=PdfReader(BytesIO(pdf)))
	for page in writer.pages:
		w, h = float(page.mediabox.width), float(page.mediabox.height)
		page.merge_transformed_page(
			letterhead,
			Transformation()
			.scale(w / lw, h / lh)
			.translate(float(page.mediabox.left), float(page.mediabox.bottom)),
			over=False,
		)
	out = BytesIO()
	writer.write(out)
	return out.getvalue()


def _inline_assets(html: str) -> str:
	"""The print page with the site's stylesheets inlined and its scripts dropped: wkhtmltopdf then
	needs no request to the site (a site that cannot reach its own URL still gets its PDF)."""

	def inline(match):
		path = os.path.join(frappe.local.sites_path, "assets", match.group(1).split("?")[0])
		if not os.path.exists(path):
			return match.group(0)
		with open(path) as f:
			return f"<style>{f.read()}</style>"

	html = re.sub(r'<link[^>]+href="[^"]*/assets/([^"]+\.css)[^"]*"[^>]*>', inline, html)
	return re.sub(r"<script[^>]+src=\"[^\"]*\"[^>]*></script>", "", html)


def letter_pdf(employee: str) -> bytes:
	"""The letter as a PDF: wkhtmltopdf, then the letterhead under every page."""
	from frappe.utils.pdf import get_pdf

	html = frappe.get_print("Employee", employee, PRINT_FORMAT, no_letterhead=1)
	html = _inline_assets(html)
	try:
		pdf = get_pdf(html)
	except OSError:
		# the site cannot fetch its own font URL (no route to itself): the data URI alone still renders
		pdf = get_pdf(re.sub(r'url\("[^"]*/assets/future/fonts/[^"]*"\) format\("truetype"\), ', "", html))
	return stamp_letterhead(pdf)


@frappe.whitelist(methods=["GET", "POST"])
def download_letter(employee: str) -> None:
	"""Employee > Appointment Letter: the PDF as a download (Ref. No. and date given on the first one).
	GET so the button can open it in a tab; prepare() keeps it to HR."""
	prepare(employee)
	name = frappe.db.get_value("Employee", employee, "employee_name") or employee
	frappe.local.response.filename = "Appointment Letter - {}.pdf".format(re.sub(r'[\\/:*?"<>|]', "", name))
	frappe.local.response.filecontent = letter_pdf(employee)
	frappe.local.response.type = "pdf"
