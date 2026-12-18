"""Receipt images for expense claims (Plan 4 PD1, PD2): what the server accepts and how it stores it.

A receipt is taken as raw bytes from the multipart request that creates the claim, and nothing
about it is trusted: not the part's file name, not its content type. It is accepted only when
- it is at most MAX_RECEIPT_BYTES long. By the time the endpoint runs, Werkzeug has already parsed
  the whole multipart body and spooled each part (the request-size limit is frappe's
  max_content_length, i.e. site config `max_file_size`, 25 MB by default); the endpoint reads each
  part only up to one byte past MAX_RECEIPT_BYTES, which bounds what is held in memory, not what
  was uploaded,
- its first bytes are a JPEG or PNG signature (`sniff`),
- Pillow decodes it: `verify()` on one open, then a full load on a fresh one (verify leaves the
  image unusable, and it does not decode the pixel data), within MAX_PIXELS,
and it is then re-encoded from its pixels alone (`normalise_receipt`): EXIF (GPS position, device,
time), ICC profiles, comments and text chunks are dropped, after the EXIF orientation has been
applied to the pixels. What is stored is that re-encoded image, under a name the server chooses; the
re-encoded image must still be at most MAX_RECEIPT_BYTES."""

import re
import threading
from contextlib import contextmanager
from io import BytesIO

import frappe
from frappe import _

# Pillow's LOAD_TRUNCATED_IMAGES is only toggled under _TRUNCATION_LOCK and restored (_complete_images_only).
from PIL import Image, ImageFile, ImageOps  # nosemgrep

MAX_RECEIPTS = 5
MAX_RECEIPT_BYTES = 1_572_864  # 1.5 MiB
MAX_ITEMS = 10
# A small file can still declare a huge canvas (a decompression bomb). A receipt photo from the
# app is at most 2048 px a side (PD2, about 4 MP); 16 MP leaves room for a common camera photo.
MAX_PIXELS = 16_000_000

JPEG_MAGIC = b"\xff\xd8\xff"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_TRUNCATION_LOCK = threading.Lock()
# sniffed content type -> (Pillow format, file extension)
FORMATS = {"image/jpeg": ("JPEG", "jpg"), "image/png": ("PNG", "png")}
# The File name expense.create gives a receipt (normalise_receipt): "receipt-1.jpg".
RECEIPT_NAME_RE = re.compile(r"receipt-[0-9]+\.(jpg|png)")
# Expense Claim Detail fields holding a travel line's odometer photos (kept as taken, not receipts).
ODOMETER_FIELDS = ("custom_odometer_start", "custom_odometer_end")
STRIP_EXIF_SETTING = "strip_exif_metadata_from_uploaded_images"
# An odometer photo above MAX_PIXELS (check_odometer_photo; receipts keep their own message).
ODOMETER_PIXELS_MESSAGE = "The photo's resolution is too high (max {0} MP). Use the normal camera mode."


def claim_receipts(claim: str, fields=("name",)) -> list:
	"""The receipts of Expense Claim `claim`, oldest first: Files hr_api's receipt flow stored
	(private, on this site's disk, named receipt-<n>.jpg / .png), not every attachment. A PDF or a
	link attached in the desk is not a receipt the app can show (and a link has no content to
	serve), so it is neither listed nor served. Nor is an odometer photo of a travel line, whatever
	its name (odometer_urls)."""
	fields = list(dict.fromkeys([*fields, "file_name", "file_url"]))
	odometer = odometer_urls(claim)
	return [
		f
		for f in frappe.get_all(
			"File",
			filters={
				"attached_to_doctype": "Expense Claim",
				"attached_to_name": claim,
				"is_folder": 0,
				"is_private": 1,
				"file_name": ("like", "receipt-%"),
				"file_url": ("like", "/private/files/%"),
			},
			fields=fields,
			order_by="creation asc, file_name asc",
		)
		if RECEIPT_NAME_RE.fullmatch(f.file_name or "") and f.file_url not in odometer
	]


def odometer_urls(claim: str) -> set[str]:
	"""The odometer photos the claim's lines point at (travel policy, Expense Claim Detail
	custom_odometer_start / _end); empty before those fields exist."""
	meta = frappe.get_meta("Expense Claim Detail")
	fields = [f for f in ODOMETER_FIELDS if meta.has_field(f)]
	if not fields:
		return set()
	rows = frappe.get_all(
		"Expense Claim Detail",
		filters={"parent": claim, "parenttype": "Expense Claim", "parentfield": "expenses"},
		fields=fields,
	)
	return {row.get(f) for row in rows for f in fields if row.get(f)}


def check_odometer_photo(raw: bytes, row: int, which: str) -> tuple[str, bytes]:
	"""An odometer photo of travel line `row` (1-based), `which` "start" or "end", checked like a
	receipt (JPEG/PNG signature, decodes within MAX_PIXELS) but stored as taken: the travel policy
	wants it geotagged, so its EXIF (GPS position, time) is kept and it is never re-encoded. Its size
	limit is its own (TR-43: Future HR Settings travel_odometer_max_mb, 8 MB unless HR sets it), as an
	original camera photo is larger than a receipt. It is not a receipt: not counted in MAX_RECEIPTS,
	not listed by claim_receipts. -> (f"odometer-{row}-{which}.jpg" or ".png", raw)."""
	from future.hr.travel.policy import odometer_max_bytes

	label = _("Odometer photo ({0}) on line {1}").format(_(which), row)
	limit = odometer_max_bytes()
	if len(raw) > limit:
		frappe.throw(_("{0} is larger than {1} MB.").format(label, f"{limit / 1_048_576:g}"))
	content_type = sniff(raw)
	if not content_type:
		frappe.throw(_("{0} is not a JPG or PNG image.").format(label))
	pillow_format, extension = FORMATS[content_type]
	try:
		with Image.open(BytesIO(raw), formats=[pillow_format]) as probe:
			if probe.width * probe.height > MAX_PIXELS:
				# a phone's 48/50 MP full-resolution mode: a real photo, too many pixels (TR-44)
				frappe.throw(f"{label}: " + _(ODOMETER_PIXELS_MESSAGE).format(f"{MAX_PIXELS / 1_000_000:g}"))
			probe.verify()
		with Image.open(BytesIO(raw), formats=[pillow_format]) as image, _complete_images_only():
			image.load()
	except frappe.ValidationError:
		raise
	except Exception:  # Pillow's errors on bad data
		frappe.throw(_("{0} is not a JPG or PNG image.").format(label))
	return f"odometer-{row}-{which}.{extension}", raw


def attach_odometer_photo(claim: str, file_name: str, content: bytes) -> str:
	"""Store an odometer photo (check_odometer_photo) as a private File of Expense Claim `claim`, as
	taken: System Settings' "strip EXIF metadata from uploaded images" is not applied to it, so its
	GPS position stays. On disk it gets a unique name (see api/v1/expense._attach); its `file_name` is
	then set back to `file_name`. -> the File's file_url, for the line's odometer field."""
	stem, extension = file_name.rsplit(".", 1)
	with _exif_kept():
		file = frappe.get_doc(
			{
				"doctype": "File",
				"file_name": f"{stem}-{frappe.generate_hash(length=16)}.{extension}",
				"attached_to_doctype": "Expense Claim",
				"attached_to_name": claim,
				"is_private": 1,
				"content": content,
			}
		)
		file.insert()
	if file.file_name != file_name:
		file.db_set("file_name", file_name, update_modified=False)
	return file.file_url


@contextmanager
def _exif_kept():
	"""System Settings as this request sees them, with strip_exif_metadata_from_uploaded_images off
	(frappe's File reads it through frappe.local.system_settings); restored afterwards."""
	from frappe.core.doctype.system_settings.system_settings import get_system_settings

	get_system_settings(STRIP_EXIF_SETTING)  # loads frappe.local.system_settings
	saved = getattr(frappe.local, "system_settings", None)
	if saved is not None:
		frappe.local.system_settings = frappe._dict(saved.as_dict(), **{STRIP_EXIF_SETTING: 0})
	try:
		yield
	finally:
		frappe.local.system_settings = saved


def sniff(raw: bytes) -> str | None:
	"""The image type the first bytes announce: "image/jpeg", "image/png", or None."""
	if raw.startswith(JPEG_MAGIC):
		return "image/jpeg"
	if raw.startswith(PNG_MAGIC):
		return "image/png"
	return None


def max_receipt_mb() -> str:
	"""MAX_RECEIPT_BYTES in MB as the messages show it ("1.5")."""
	return f"{MAX_RECEIPT_BYTES / 1_048_576:g}"


def normalise_receipt(raw: bytes, n: int) -> tuple[str, bytes]:
	"""Receipt number `n` (1-based, as the messages count) checked and re-encoded:
	(f"receipt-{n}.jpg" or ".png", the new bytes). ValidationError when it is too large or not a
	JPEG/PNG image that decodes."""
	if len(raw) > MAX_RECEIPT_BYTES:
		_too_large(n)
	content_type = sniff(raw)
	if not content_type:
		_not_an_image(n)
	pillow_format, extension = FORMATS[content_type]
	try:
		with Image.open(BytesIO(raw), formats=[pillow_format]) as probe:
			if probe.width * probe.height > MAX_PIXELS:
				_not_an_image(n)
			probe.verify()
		with Image.open(BytesIO(raw), formats=[pillow_format]) as image, _complete_images_only():
			image.load()
			image = ImageOps.exif_transpose(image)
	except frappe.ValidationError:
		raise
	except Exception:  # Pillow's errors on bad data: OSError, SyntaxError, ValueError, bombs ...
		_not_an_image(n)
	data = _encode(image, pillow_format)
	if len(data) > MAX_RECEIPT_BYTES:
		_too_large(n)  # re-encoding can grow an image (a low-quality JPEG saved at quality 85)
	return f"receipt-{n}.{extension}", data


@contextmanager
def _complete_images_only():
	"""frappe's File module sets Pillow's LOAD_TRUNCATED_IMAGES for the whole process, which makes a
	cut-off upload decode as a partly grey picture. A receipt must decode in full: the flag is off
	while one is loaded. The lock keeps threads of one worker (gthread) from restoring each other's
	value mid-load; frappe's own image handling only ever sees the flag off for that moment."""
	with _TRUNCATION_LOCK:
		saved = ImageFile.LOAD_TRUNCATED_IMAGES
		ImageFile.LOAD_TRUNCATED_IMAGES = False
		try:
			yield
		finally:
			ImageFile.LOAD_TRUNCATED_IMAGES = saved


def _encode(image: Image.Image, pillow_format: str) -> bytes:
	"""The pixels alone, in `pillow_format`: no EXIF, ICC profile or text chunks (PNG's encoder
	would otherwise copy some of them from `info`)."""
	image.info = {}
	out = BytesIO()
	if pillow_format == "JPEG":
		if image.mode not in ("RGB", "L"):
			image = image.convert("RGB")
		image.save(out, format="JPEG", quality=85)
	else:
		image.save(out, format="PNG", optimize=True)
	return out.getvalue()


def _too_large(n: int):
	frappe.throw(_("Receipt {0} is larger than {1} MB.").format(n, max_receipt_mb()))


def _not_an_image(n: int):
	frappe.throw(_("Receipt {0} is not a JPG or PNG image.").format(n))
