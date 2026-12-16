import frappe
from frappe import _
from frappe.model.document import Document

# changed only through future.hr.tenure.flow (doc.flags.from_flow)
FLOW_FIELDS = (
	"status",
	"rm_user",
	"rm_recommendation",
	"rm_remark",
	"hod_user",
	"hod_recommendation",
	"hod_remark",
	"decision",
	"decision_date",
	"new_date",
	"new_employment_type",
	"hr_remark",
	"reminded_on",
	"cancel_reason",
)
# what the review is about: fixed once it exists
LOCKED = ("employee", "review_type", "milestone_date")


class TenureReview(Document):
	def validate(self):
		if not self.is_new():
			self.validate_flow_fields()
		self.validate_unique()

	def validate_flow_fields(self):
		"""The decision fields change only through future.hr.tenure.flow."""
		if self.flags.from_flow:
			return
		before = self.get_doc_before_save()
		if not before:
			return
		for field in FLOW_FIELDS:
			if self._flow_field_changed(field, before):
				frappe.throw(_("Use the form actions to change this review."))
		for field in LOCKED:
			if self._flow_field_changed(field, before):
				frappe.throw(_("{0} cannot be changed.").format(_(self.meta.get_label(field))))

	def _flow_field_changed(self, field, before) -> bool:
		"""Empty is explicit: getdate(None) is today, so has_value_changed alone would miss a cleared date."""
		now, was = self.get(field), before.get(field)
		if (now in (None, "")) != (was in (None, "")):
			return True
		return self.has_value_changed(field)

	def validate_unique(self):
		if self.status == "Cancelled":
			return
		existing = frappe.db.get_value(
			"Tenure Review",
			{
				"employee": self.employee,
				"review_type": self.review_type,
				"milestone_date": self.milestone_date,
				"status": ("!=", "Cancelled"),
				"name": ("!=", self.name or ""),
			},
			"name",
		)
		if existing:
			frappe.throw(_("A review already exists for this employee and milestone: {0}").format(existing))
