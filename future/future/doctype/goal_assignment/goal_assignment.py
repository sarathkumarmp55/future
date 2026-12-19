import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt, getdate

from future.hr.goals import flow, policy
from future.hr.performance.policy import require_enabled

SCOPE_FIELDS = ("employee", "department", "designation")
# the field each scope uses (Team uses none: the creator's direct reportees)
SCOPE_FIELD = {"Individual": "employee", "Department": "department", "Designation": "designation"}


class GoalAssignment(Document):
	def before_insert(self):
		self.created_by_user = frappe.session.user

	def validate(self):
		require_enabled(flow.FEATURE)
		used = SCOPE_FIELD.get(self.scope)
		for field in SCOPE_FIELDS:
			if field != used:
				self.set(field, None)
		if used and not self.get(used):
			frappe.throw(_("{0} is required.").format(_(self.meta.get_label(used))))
		if flt(self.target_value) <= 0:
			frappe.throw(_("Target Value must be more than zero."))
		if self.end_date and getdate(self.end_date) < getdate(self.start_date):
			frappe.throw(_("The deadline cannot be before the start date."))
		before = self.get_doc_before_save()
		if before:
			if any(before.get(f) != self.get(f) for f in ("scope", *SCOPE_FIELDS)):
				frappe.throw(_("Who the goal is assigned to cannot be changed. Make a new assignment."))
			if before.source != self.source:
				frappe.throw(_("The source cannot be changed. Make a new assignment."))
			if before.created_by_user != self.created_by_user:
				frappe.throw(_("Who made the assignment cannot be changed."))
			if not self.flags.via_goals_flow and not policy.can_manage(frappe.session.user, before):
				frappe.throw(_("You cannot manage this goal assignment."), frappe.PermissionError)
		elif not policy.can_create(frappe.session.user, self.scope, self.get(used) if used else None):
			frappe.throw(
				_("You cannot assign goals to this {0}.").format(_(self.scope)), frappe.PermissionError
			)
		policy.check_weight(self)

	def on_update(self):
		flow.on_assignment_update(self)

	@frappe.whitelist()
	def add_new_members(self):
		return flow.add_new_members(self.name)
