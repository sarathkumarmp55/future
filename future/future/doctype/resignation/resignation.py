import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import getdate, today

from future.hr.resignation import policy

FLOW_FIELDS = (
	"status",
	"notice_days",
	"notice_waived",
	"lwd",
	"policy_notice_days",
	"decided_by",
	"decided_at",
	"hr_remark",
	"sent_for_recommendation",
	# set only by exit.issue_document, once relieved
	"relieving_letter_issued",
	"experience_certificate_issued",
)
# who resigned and when: open to edit while Submitted, fixed once HR has picked it up
LOCKED_AFTER_SUBMITTED = ("employee", "resignation_date")


class Resignation(Document):
	def onload(self):
		# the statement is paid by HRMS without an event: show its live state (display only, not saved)
		from future.hr.resignation.exit import fnf_status_of

		self.fnf_status = fnf_status_of(self) or self.fnf_status

	def validate(self):
		self.validate_dates()
		if not self.is_new():
			self.validate_flow_fields()
		self._skip_reasons = []
		if self.is_new():
			self.validate_no_open_resignation()
			self.set_recommenders()

	def after_insert(self):
		for reason in self._skip_reasons:
			self.add_comment("Info", reason)

	def validate_flow_fields(self):
		"""The decision fields change only through future.hr.resignation.flow."""
		if self.flags.from_flow:
			return
		before = self.get_doc_before_save()
		if not before:
			return
		for field in FLOW_FIELDS:
			if self._flow_field_changed(field, before):
				frappe.throw(_("Use the form actions to change this resignation."))
		if before.status != "Submitted":
			for field in LOCKED_AFTER_SUBMITTED:
				if self._flow_field_changed(field, before):
					frappe.throw(
						_("{0} cannot be changed once the review has started.").format(
							_(self.meta.get_label(field))
						)
					)
		rows = lambda doc: [(r.question, r.answer) for r in doc.clarifications]
		if rows(self) != rows(before):
			frappe.throw(_("Use the form actions to change this resignation."))

	def _flow_field_changed(self, field, before) -> bool:
		"""Empty is explicit: getdate(None) is today, so has_value_changed alone would miss a cleared date."""
		now, was = self.get(field), before.get(field)
		if (now in (None, "")) != (was in (None, "")):
			return True
		return self.has_value_changed(field)

	def validate_dates(self):
		if getdate(self.resignation_date) > getdate(today()):
			frappe.throw(_("Resignation Date cannot be in the future."))
		if getdate(self.proposed_lwd) < getdate(self.resignation_date):
			frappe.throw(_("Proposed Last Working Day cannot be before the Resignation Date."))
		if self.lwd and getdate(self.lwd) < getdate(self.resignation_date):
			frappe.throw(_("Last Working Day cannot be before the Resignation Date."))

	def validate_no_open_resignation(self):
		existing = policy.open_resignation(self.employee)
		if existing:
			frappe.throw(_("An open resignation already exists: {0}").format(existing))

	def set_recommenders(self):
		"""On insert only: who recommends, and Skipped for a step that has nobody."""
		self.rm_user, self.hod_user, self._skip_reasons = policy.recommenders(self.employee)
		self.rm_recommendation = "Pending" if self.rm_user else "Skipped"
		self.hod_recommendation = "Pending" if self.hod_user else "Skipped"
