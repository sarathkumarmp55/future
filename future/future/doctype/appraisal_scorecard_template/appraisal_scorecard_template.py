import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt

from future.hr.performance.scoring import SECTIONS


class AppraisalScorecardTemplate(Document):
	def validate(self):
		self.validate_weights()
		self.validate_designations()

	def validate_weights(self):
		"""Both sections are present and each totals exactly 100 (the overall score weighs both)."""
		totals = {}
		for row in self.rows:
			if flt(row.weight) <= 0:
				frappe.throw(_("Row {0}: Weight must be more than 0.").format(row.idx))
			totals[row.section] = totals.get(row.section, 0) + flt(row.weight)
		for section in SECTIONS:
			if section not in totals:
				frappe.throw(_("Add the {0} indicators: a template needs both sections.").format(_(section)))
			if flt(totals[section], 2) != 100:
				frappe.throw(
					_("The {0} weights total {1}; they must total exactly 100.").format(
						_(section), flt(totals[section], 2)
					)
				)

	def validate_designations(self):
		"""A designation belongs to at most one enabled template."""
		seen = set()
		for row in self.designations:
			if row.designation in seen:
				frappe.throw(_("Designation {0} is listed twice.").format(row.designation))
			seen.add(row.designation)
		if not self.enabled or not seen:
			return
		clash = frappe.db.sql(
			"""select d.designation, t.name from `tabScorecard Template Designation` d
			join `tabAppraisal Scorecard Template` t on t.name = d.parent
			where d.parenttype = 'Appraisal Scorecard Template' and t.enabled = 1
			and t.name != %s and d.designation in %s limit 1""",
			(self.name or "", tuple(seen)),
			as_dict=True,
		)
		if clash:
			frappe.throw(
				_("Designation {0} is already in the enabled template {1}.").format(
					clash[0].designation, clash[0].name
				)
			)
