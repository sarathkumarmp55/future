"""Celebrations, wishes and institution updates for Future Connect.

Dates are the site's (Asia/Kolkata): `nowdate()` / `getdate()`. Only active employees are celebrated.
A 29 February birthday or joining day is celebrated on 28 February in non-leap years. A joining day
is an anniversary only from the first year on.
"""

import builtins
import calendar
from datetime import date

import frappe
from frappe import _, bold
from frappe.utils import add_days, cint, getdate, nowdate

from future.mobile.connect.context import connect_api, current_employee
from future.mobile.connect.social import MAX_PAGE, sniff
from future.mobile.connect.social_notify import _notify

NEW_JOINER_DAYS = 30
UPCOMING_DAYS = 7
MAX_WISH_CHARS = 300
UPDATE_TYPES = ("Announcement", "Event", "Blog", "Photos", "Video", "Achievement")
PHOTO_METHOD = "/api/method/future.mobile.connect.community.photo"
_FIELDS = ["name", "employee_name", "designation", "department", "image", "date_of_birth", "date_of_joining"]


def _on_year(day: date, year: int) -> date:
	"""The day-of-year of [day] in [year]; 29 February becomes 28 February in a non-leap year."""
	if day.month == 2 and day.day == 29 and not calendar.isleap(year):
		return date(year, 2, 28)
	return date(year, day.month, day.day)


def image_url(employee: str, image: str | None) -> str | None:
	"""A site-relative path the app resolves against its own base URL (so origin drift cannot blank images): a public file's own path, or the photo endpoint for a private one
	(never a raw /private/files path, which needs a desk cookie)."""
	if not image:
		return None
	if image.startswith("/private/"):
		return f"{PHOTO_METHOD}?employee={employee}"
	return image


def _item(row, **extra) -> dict:
	return {
		"employee": row.name,
		"employee_name": row.employee_name,
		"designation": row.designation,
		"department": row.department,
		"image": image_url(row.name, row.image),
		**extra,
	}


def _active() -> list:
	return frappe.get_all("Employee", filters={"status": "Active"}, fields=_FIELDS, ignore_permissions=True)


def _compute(today: date) -> dict:
	birthdays, anniversaries, joiners, upcoming = [], [], [], []
	horizon = getdate(add_days(today, UPCOMING_DAYS))
	window_start = getdate(add_days(today, -NEW_JOINER_DAYS))
	for row in _active():
		if row.date_of_birth:
			dob = getdate(row.date_of_birth)
			if _on_year(dob, today.year) == today:
				birthdays.append(_item(row))
			else:
				# the next occurrence, which may fall in next year across the new year
				for year in (today.year, today.year + 1):
					nxt = _on_year(dob, year)
					if today < nxt <= horizon:
						upcoming.append(_item(row, date=str(nxt)))
						break
		if row.date_of_joining:
			joined = getdate(row.date_of_joining)
			years = today.year - joined.year
			if years >= 1 and _on_year(joined, today.year) == today:
				anniversaries.append(_item(row, years=years))
			if window_start <= joined <= today:
				joiners.append(_item(row, date_of_joining=str(joined)))
	by_name = lambda r: (r["employee_name"] or "", r["employee"])
	return {
		"birthdays": sorted(birthdays, key=by_name),
		"anniversaries": sorted(anniversaries, key=lambda r: (-r["years"], *by_name(r))),
		"new_joiners": sorted(joiners, key=lambda r: (r["date_of_joining"], *by_name(r)), reverse=False),
		"upcoming_birthdays": sorted(upcoming, key=lambda r: (r["date"], *by_name(r))),
	}


@connect_api(methods=["GET"])
def celebrations(date: str | None = None) -> dict:
	"""Today's birthdays and work anniversaries, people who joined in the last 30 days and the next
	7 days' birthdays (today excluded). [date] (YYYY-MM-DD) defaults to today."""
	return _compute(getdate(date or nowdate()))


def _feed(key: str, kind: str):
	def provider(start: int, page_length: int) -> builtins.list[dict]:
		rows = _compute(getdate(nowdate()))[key]
		return [{"kind": kind, **r} for r in rows[start : start + page_length]]

	return provider


birthday_feed = _feed("birthdays", "birthday")
anniversary_feed = _feed("anniversaries", "anniversary")


@connect_api(methods=["POST"])
def wish(employee: str, message: str = "") -> None:
	"""Send an in-app wish (and push, via the notifications mirror) to a colleague. One per sender
	and colleague per day: a repeat succeeds without sending another."""
	me = current_employee()
	if employee == me.name:
		frappe.throw(_("You cannot send a wish to yourself."))
	target = (
		frappe.db.get_value("Employee", employee, ["employee_name", "user_id", "status"], as_dict=True)
		if employee
		else None
	)
	if not target or target.status != "Active":
		frappe.throw(_("Employee not found."))
	if not target.user_id:
		frappe.throw(_("{0} has no user login yet, so a wish cannot be delivered.").format(target.employee_name))
	# one wish per sender and colleague per day: a repeat returns quietly without a second notification
	if frappe.db.exists(
		"PWA Notification",
		{
			"from_user": frappe.session.user,
			"to_user": target.user_id,
			"reference_document_type": "Employee",
			"reference_document_name": employee,
			"creation": (">=", f"{nowdate()} 00:00:00"),
		},
	):
		return
	message = (message or "").strip()[:MAX_WISH_CHARS]
	text = _("{0} sent you their wishes.").format(bold(me.employee_name))
	if message:
		text = f"{text} {message}"
	_notify(frappe.session.user, target.user_id, text, employee, doctype="Employee")


@frappe.whitelist(methods=["GET"])
def photo(employee: str):
	"""A colleague's private profile photo, for any signed-in employee."""
	denied = _("You cannot view this image.")
	row = (
		frappe.db.get_value("Employee", employee, ["image", "status"], as_dict=True) if employee else None
	)
	if not row or not row.image or row.status != "Active" or not current_employee(throw=False):
		frappe.throw(denied, frappe.PermissionError)
	# the file must be attached to this very employee, not merely share the URL
	name = frappe.db.get_value(
		"File",
		{
			"file_url": row.image,
			"is_private": 1,
			"attached_to_doctype": "Employee",
			"attached_to_name": employee,
		},
	)
	if not name:
		frappe.throw(denied, frappe.PermissionError)
	doc = frappe.get_doc("File", name)
	try:
		with open(doc.get_full_path(), "rb") as handle:
			content = handle.read()
	except Exception:
		content = None
	content_type = sniff(content) if content else None
	if not content_type:
		frappe.throw(denied, frappe.PermissionError)
	frappe.local.response.filename = doc.file_name
	frappe.local.response.filecontent = content
	frappe.local.response.type = "download"
	frappe.local.response.display_content_as = "inline"
	frappe.local.response.content_type = content_type


@connect_api(methods=["GET"])
def updates(start: int = 0, page_length: int = 20, update_type: str | None = None) -> builtins.list[dict]:
	"""Published institution updates, newest first."""
	filters = {"published": 1}
	if update_type:
		if update_type not in UPDATE_TYPES:
			frappe.throw(_("Unknown update type: {0}").format(update_type))
		filters["update_type"] = update_type
	rows = frappe.get_all(
		"Institution Update",
		filters=filters,
		fields=["name", "title", "update_type", "cover_image", "body", "video_url", "published_on"],
		order_by="published_on desc, name desc",
		limit_start=max(cint(start), 0),
		limit_page_length=min(max(cint(page_length), 1), MAX_PAGE),
		ignore_permissions=True,
	)
	for r in rows:
		cover = r.cover_image
		# a private cover has no URL the app can load: leave it out rather than leak a desk path
		r["cover_image"] = None if not cover or cover.startswith("/private/") else cover
	return rows
