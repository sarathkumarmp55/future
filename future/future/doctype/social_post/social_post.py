import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import now_datetime

from future.mobile.connect.social_notify import notify_author

MAX_POST_CHARS = 2000


class SocialPost(Document):
	def before_insert(self):
		if not self.user:
			self.user = (
				frappe.db.get_value("Employee", self.employee, "user_id") if self.employee else None
			) or frappe.session.user

	def validate(self):
		self.content = (self.content or "").strip()
		if len(self.content) > MAX_POST_CHARS:
			frappe.throw(_("A post can be at most {0} characters.").format(MAX_POST_CHARS))
		if self.status == "Rejected" and not (self.rejection_reason or "").strip():
			frappe.throw(_("Give a reason when rejecting a post."))
		before = None if self.is_new() else self.get_doc_before_save()
		if self.status in ("Approved", "Rejected") and (before and before.status != self.status):
			self.approved_by = frappe.session.user
			self.approved_on = now_datetime()
			self.flags.decided = True
		if self.status != "Rejected":
			self.rejection_reason = None

	def on_update(self):
		if self.flags.get("decided") and self.user:
			notify_author(self)

	@frappe.whitelist()
	def approve(self):
		_check_moderator()
		if self.status != "Pending":
			frappe.throw(_("Only a pending post can be approved."))
		self.status = "Approved"
		self.save()

	@frappe.whitelist()
	def reject(self, reason: str):
		_check_moderator()
		if self.status != "Pending":
			frappe.throw(_("Only a pending post can be rejected."))
		self.status = "Rejected"
		self.rejection_reason = reason
		self.save()


def _check_moderator():
	frappe.only_for(("HR Manager", "System Manager"))


def on_doctype_update():
	"""One request id per author (PD15): the same id from two users is two posts. NULL ids (no
	request id) never collide."""
	frappe.db.add_unique("Social Post", ["user", "request_id"], constraint_name="unique_user_request_id")
