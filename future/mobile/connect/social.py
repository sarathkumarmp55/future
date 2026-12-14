"""The social wall: moderated posts, likes, comments and reports for Future Connect.

Employees have no desk or REST write on the Social DocTypes; every write goes through these
endpoints. Posts are Pending until HR approves them (when `post_moderation` is on), and only
Approved posts are listed, liked, commented, reported or have their image served.

Images arrive as the multipart part `image` of `create` (the pattern of expense receipts), are
sniffed (JPEG/PNG by content, never by name), size-checked against `post_image_max_mb`, decoded and
re-encoded by Pillow (EXIF stripped), and stored as a private File of the post. Nothing is written
when the image is refused. Employees see it only through `image`, which checks the post's status.
"""

import builtins
from io import BytesIO

import frappe
from frappe import _
from frappe.query_builder import Order
from frappe.utils import cint

from future.mobile.connect.context import connect_api, current_employee, get_settings
from future.mobile.connect.social_notify import notify_moderators
from future.mobile.utils.request_input import REQUEST_ID_RE, create_once, invalid
from future.mobile.utils.receipts import (
	FORMATS,
	MAX_PIXELS,
	Image,
	ImageOps,
	_complete_images_only,
	_encode,
	sniff,
)

POST = "Social Post"
MAX_POST_CHARS = 2000
MAX_COMMENT_CHARS = 1000
MAX_REPORT_CHARS = 1000
SLIDER_SIZE = 10
MAX_PAGE = 50
HR_ROLES = frozenset({"HR Manager", "System Manager"})
DUPLICATE_SAVEPOINT = "connect_social_create"
IMAGE_METHOD = "/api/method/future.mobile.connect.social.image"

# --- feed kinds. Task 9 (celebrations) fills the empty providers: each is called as
# provider(start, page_length) -> list of post-shaped dicts and `feed` returns them as they are.


def _post_kind(post_type: str | None, own_pending: bool = True):
	def provider(start: int, page_length: int) -> list[dict]:
		# Approved posts, plus the caller's own Pending ones (nobody else's).
		table = frappe.qb.DocType(POST)
		query = (
			frappe.qb.from_(table)
			.select(*[table[f] for f in _POST_FIELDS])
			.where(
				(table.status == "Approved")
				| ((table.status == "Pending") & (table.user == frappe.session.user))
				if own_pending
				else table.status == "Approved"
			)
			.orderby(table.creation, order=Order.desc)
			.orderby(table.name, order=Order.desc)
			.limit(page_length)
			.offset(start)
		)
		if post_type:
			query = query.where(table.post_type == post_type)
		rows = query.run(as_dict=True)
		return _shape(rows)

	return provider


def _community():
	# imported late: community imports this module's helpers
	from future.mobile.connect import community

	return community


FEED_KINDS = {
	"all": _post_kind(None),
	"events": _post_kind("Event"),
	"birthday": lambda start, page_length: _community().birthday_feed(start, page_length),
	"anniversary": lambda start, page_length: _community().anniversary_feed(start, page_length),
}

_POST_FIELDS = [
	"name",
	"employee",
	"employee_name",
	"user",
	"post_type",
	"status",
	"content",
	"image",
	"like_count",
	"comment_count",
	"creation",
]


def is_hr(user: str | None = None) -> bool:
	user = user or frappe.session.user
	return user == "Administrator" or bool(HR_ROLES & set(frappe.get_roles(user)))


def _shape(rows: list[dict]) -> list[dict]:
	"""Feed entries for post rows: author details, the image URL and whether the caller liked it."""
	if not rows:
		return []
	user = frappe.session.user
	liked = set(
		frappe.get_all(
			"Social Post Like",
			filters={"post": ("in", [r.name for r in rows]), "user": user},
			pluck="post",
			ignore_permissions=True,
		)
	)
	employees = {
		e.name: e
		for e in frappe.get_all(
			"Employee",
			filters={"name": ("in", list({r.employee for r in rows if r.employee}))},
			fields=["name", "designation", "image"],
			ignore_permissions=True,
		)
	}
	out = []
	for r in rows:
		emp = employees.get(r.employee) or frappe._dict()
		out.append(
			{
				"name": r.name,
				"kind": "post",
				"post_type": r.post_type,
				"status": r.status,
				"employee": r.employee,
				"employee_name": r.employee_name,
				"designation": emp.get("designation"),
				"employee_image": _community().image_url(r.employee, emp.get("image")) if r.employee else None,
				"content": r.content,
				"image_url": f"{IMAGE_METHOD}?post={r.name}" if r.image else None,
				"like_count": r.like_count or 0,
				"comment_count": r.comment_count or 0,
				"liked": r.name in liked,
				"mine": r.user == user,
				"creation": r.creation,
			}
		)
	return out


@connect_api(methods=["GET"])
def feed(start: int = 0, page_length: int = 20, kind: str = "all") -> builtins.list[dict]:
	"""Approved posts plus the caller's own Pending ones, newest first, for kind all / events
	(birthday and anniversary entries come from FEED_KINDS)."""
	provider = FEED_KINDS.get(kind)
	if not provider:
		frappe.throw(_("Unknown feed kind: {0}").format(kind))
	return provider(max(cint(start), 0), min(max(cint(page_length), 1), MAX_PAGE))


@connect_api(methods=["GET"])
def slider() -> builtins.list[dict]:
	"""The newest approved posts (SLIDER_SIZE) for the home slider."""
	return _post_kind(None, own_pending=False)(0, SLIDER_SIZE)


@connect_api(methods=["GET"])
def comments(post: str) -> builtins.list[dict]:
	"""The visible comments of an approved post, oldest first."""
	_approved_post(post)
	rows = frappe.get_all(
		"Social Post Comment",
		filters={"post": post, "deleted": 0},
		fields=["name", "user", "comment", "creation"],
		order_by="creation asc, name asc",
		ignore_permissions=True,
	)
	return [_comment(r) for r in rows]


def _comment(row) -> dict:
	row = frappe._dict(row)
	return {
		"name": row.name,
		"user": row.user,
		"user_name": frappe.db.get_value("User", row.user, "full_name"),
		"comment": row.comment,
		"creation": row.creation,
		"mine": row.user == frappe.session.user,
	}


# --- create


@connect_api(methods=["POST"])
def create(content: str, request_id: str = "") -> dict:
	"""A post by the session employee. The picture, if any, is the multipart FILE PART named
	`image` (not a form field). Pending when `post_moderation` is on (HR Managers are told),
	Approved otherwise. `request_id` (PD15, optional): a retry with a known id answers with the post
	it made (`duplicate: true`) and creates nothing."""
	parts = frappe.request.files.getlist("image") if frappe.request and frappe.request.files else []
	if not parts and frappe.form_dict.get("image"):
		frappe.throw(_("Send the picture as a multipart file part named image."))
	raw = parts[0].stream.read(_max_bytes() + 1) if parts else None
	# frappe's File.validate copies a `file_size` form field over the size it measured.
	frappe.form_dict.pop("file_size", None)
	frappe.form_dict.pop("image", None)
	return create_post(content, raw, request_id)


def create_post(content: str, raw_image: bytes | None = None, request_id: str = "") -> dict:
	employee = current_employee()
	request_id = (request_id or "").strip() if isinstance(request_id, str) else invalid()
	if request_id and not REQUEST_ID_RE.fullmatch(request_id):
		invalid()
	content = (content or "").strip()
	if not content:
		frappe.throw(_("Write something to post."))
	if len(content) > MAX_POST_CHARS:
		frappe.throw(_("A post can be at most {0} characters.").format(MAX_POST_CHARS))
	if request_id:
		existing = _existing(employee.name, request_id)
		if existing:
			return existing
	prepared = _prepare_image(raw_image) if raw_image is not None else None
	status = "Pending" if cint(get_settings().post_moderation) else "Approved"

	def build():
		doc = frappe.get_doc(
			{
				"doctype": POST,
				"employee": employee.name,
				"user": frappe.session.user,
				"post_type": "Post",
				"status": status,
				"content": content,
				"request_id": request_id or None,
			}
		)
		doc.flags.ignore_permissions = True
		return doc

	return create_once(
		employee.name,
		request_id,
		_existing,
		build,
		lambda doc: _after_insert(doc, prepared, status),
		DUPLICATE_SAVEPOINT,
	)


def _existing(employee: str, request_id: str, for_update: bool = False) -> dict | None:
	"""The caller's post this request id already made, as `create` answers it; None if none."""
	name = frappe.db.get_value(
		POST,
		{"request_id": request_id, "user": frappe.session.user},
		"name",
		for_update=for_update,
	)
	if not name:
		return None
	row = frappe.get_all(POST, filters={"name": name}, fields=_POST_FIELDS, ignore_permissions=True)
	return {**_shape(row)[0], "duplicate": True}


def _after_insert(doc, prepared, status) -> dict:
	if prepared:
		file_name, data = prepared
		file = frappe.get_doc(
			{
				"doctype": "File",
				"file_name": f"post-{frappe.generate_hash(length=16)}-{file_name}",
				"attached_to_doctype": POST,
				"attached_to_name": doc.name,
				"attached_to_field": "image",
				"is_private": 1,
				"content": data,
			}
		)
		file.insert(ignore_permissions=True)
		doc.db_set("image", file.file_url, update_modified=False)
		doc.image = file.file_url
	if status == "Pending":
		notify_moderators(doc)
	row = frappe.get_all(POST, filters={"name": doc.name}, fields=_POST_FIELDS, ignore_permissions=True)
	return {**_shape(row)[0], "duplicate": False}


def _max_bytes() -> int:
	return max(cint(get_settings().post_image_max_mb), 1) * 1_048_576


def _prepare_image(raw: bytes) -> tuple[str, bytes]:
	"""(file name, re-encoded bytes) of a JPEG/PNG upload; ValidationError otherwise. Writes nothing."""
	max_mb = max(cint(get_settings().post_image_max_mb), 1)
	if len(raw) > max_mb * 1_048_576:
		frappe.throw(_("Image must be smaller than {0} MB.").format(max_mb))
	content_type = sniff(raw)
	if not content_type:
		_not_an_image()
	pillow_format, extension = FORMATS[content_type]
	try:
		with Image.open(BytesIO(raw), formats=[pillow_format]) as probe:
			if probe.width * probe.height > MAX_PIXELS:
				_not_an_image()
			probe.verify()
		with Image.open(BytesIO(raw), formats=[pillow_format]) as img, _complete_images_only():
			img.load()
			img = ImageOps.exif_transpose(img)
	except frappe.ValidationError:
		raise
	except Exception:
		_not_an_image()
	data = _encode(img, pillow_format)
	if len(data) > max_mb * 1_048_576:
		frappe.throw(_("Image must be smaller than {0} MB.").format(max_mb))
	return f"image.{extension}", data


def _not_an_image():
	frappe.throw(_("The image must be a JPG or PNG picture."))


# --- the image


@frappe.whitelist(methods=["GET"])
def image(post: str):
	"""The post's picture. Any signed-in employee may see an approved post's; before approval (or after
	rejection) only its author and HR. Everything else is a 403."""
	denied = _("You cannot view this image.")
	if not current_employee(throw=False):
		frappe.throw(denied, frappe.PermissionError)
	row = frappe.db.get_value(POST, post, ["status", "user", "image"], as_dict=True) if post else None
	if not row or not row.image or not (
		row.status == "Approved" or row.user == frappe.session.user or is_hr()
	):
		frappe.throw(denied, frappe.PermissionError)
	name = frappe.db.get_value(
		"File",
		{"attached_to_doctype": POST, "attached_to_name": post, "file_url": row.image, "is_private": 1},
	)
	if not name:
		frappe.throw(denied, frappe.PermissionError)
	doc = frappe.get_doc("File", name)
	try:
		# Read the disk file directly: File.get_content checks the viewer's read permission on the
		# post, which employees do not have (and must not: this endpoint is their only way in).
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


# --- reactions


def _approved_post(post: str) -> frappe._dict:
	row = frappe.db.get_value(POST, post, ["name", "user", "status"], as_dict=True) if post else None
	if not row or row.status != "Approved":
		frappe.throw(_("Post not found."), frappe.DoesNotExistError)
	return row


def _recount(post: str, counter: str, table: str, extra: str = "") -> int:
	"""Set the post's counter from the rows themselves in one statement (no read-modify-write)."""
	frappe.db.sql(
		f"""update `tabSocial Post` set `{counter}` =
			(select count(*) from `tab{table}` where post = %(post)s {extra})
			where name = %(post)s""",
		{"post": post},
	)
	return cint(frappe.db.get_value(POST, post, counter))


@connect_api(methods=["POST"])
def like(post: str) -> dict:
	"""Toggle the caller's like on an approved post -> {liked, like_count}."""
	_approved_post(post)
	user = frappe.session.user
	like_name = f"{post}-{user}"
	if frappe.db.exists("Social Post Like", like_name):
		try:
			frappe.delete_doc("Social Post Like", like_name, ignore_permissions=True, force=True)
		except frappe.DoesNotExistError:
			pass  # a double unlike: already gone
		liked = False
	else:
		try:
			frappe.get_doc({"doctype": "Social Post Like", "post": post, "user": user}).insert(
				ignore_permissions=True
			)
		except frappe.DuplicateEntryError:
			pass  # a double tap: the like already exists
		liked = True
	return {"liked": liked, "like_count": _recount(post, "like_count", "Social Post Like")}


@connect_api(methods=["POST"])
def comment(post: str, comment: str) -> dict:
	"""Add a comment (at most 1000 characters) to an approved post."""
	_approved_post(post)
	text = (comment or "").strip()
	if not text:
		frappe.throw(_("Write a comment first."))
	if len(text) > MAX_COMMENT_CHARS:
		frappe.throw(_("A comment can be at most {0} characters.").format(MAX_COMMENT_CHARS))
	doc = frappe.get_doc(
		{"doctype": "Social Post Comment", "post": post, "user": frappe.session.user, "comment": text}
	).insert(ignore_permissions=True)
	_recount(post, "comment_count", "Social Post Comment", "and deleted = 0")
	return _comment(doc.as_dict())


@connect_api(methods=["POST"])
def delete_comment(name: str) -> dict:
	"""Soft-delete a comment: its author, the post's owner or an HR Manager."""
	row = frappe.db.get_value(
		"Social Post Comment", name, ["post", "user", "deleted"], as_dict=True
	) if name else None
	if not row:
		frappe.throw(_("Comment not found."), frappe.DoesNotExistError)
	owner = frappe.db.get_value(POST, row.post, "user")
	user = frappe.session.user
	if user not in (row.user, owner) and not is_hr(user):
		frappe.throw(_("You cannot delete this comment."), frappe.PermissionError)
	if not row.deleted:
		frappe.db.set_value("Social Post Comment", name, "deleted", 1)
	return {"comment_count": _recount(row.post, "comment_count", "Social Post Comment", "and deleted = 0")}


@connect_api(methods=["POST"])
def report(post: str, reason: str) -> dict:
	"""Report an approved post to HR (once per user and post)."""
	_approved_post(post)
	reason = (reason or "").strip()
	if not reason:
		frappe.throw(_("Say why you are reporting this post."))
	if len(reason) > MAX_REPORT_CHARS:
		frappe.throw(_("A reason can be at most {0} characters.").format(MAX_REPORT_CHARS))
	user = frappe.session.user
	if not frappe.db.exists("Social Post Report", {"post": post, "user": user}):
		frappe.get_doc(
			{"doctype": "Social Post Report", "post": post, "user": user, "reason": reason}
		).insert(ignore_permissions=True)
	return {"reported": True}
