import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, flt

from future.hr.performance import policy, scoring

NOT_STARTED = "Not Started"
TOTALS = (
	"self_quantitative",
	"self_qualitative",
	"self_overall",
	"appraiser_quantitative",
	"appraiser_qualitative",
	"appraiser_overall",
)
# changed only through the appraisal flow (doc.flags.from_flow)
FLOW_FIELDS = (
	"status",
	*TOTALS,
	"self_submitted_on",
	"appraiser_submitted_on",
	"completed_on",
	"sent_back_reason",
)
# the scorecard's rows as the flow owns them (linked_goal stays free)
ROW_FIELDS = (
	"section",
	"indicator",
	"weight",
	"self_rating",
	"self_score",
	"appraiser_rating",
	"appraiser_score",
)
# what the appraisal is about: fixed once it exists
LOCKED = ("employee", "appraisal_cycle")


class PerformanceAppraisal(Document):
	def validate(self):
		if self.is_new():
			if not self.flags.from_flow and (self.status or NOT_STARTED) != NOT_STARTED:
				frappe.throw(_("A new appraisal starts as {0}.").format(_(NOT_STARTED)))
		else:
			self.validate_flow_fields()
		self.validate_ratings()
		self.validate_unique()
		if self.is_new() or self.flags.from_flow:
			self.compute()

	def validate_flow_fields(self):
		before = self.get_doc_before_save()
		if not before:
			return
		for field in LOCKED:
			if self.get(field) != before.get(field):
				frappe.throw(_("{0} cannot be changed.").format(_(self.meta.get_label(field))))
		if self.flags.from_flow:
			return
		changed = [f for f in FLOW_FIELDS if _differs(self.get(f), before.get(f))]
		if changed or _rows(self) != _rows(before):
			frappe.throw(_("Use the appraisal actions to change the status, ratings or scores."))

	def validate_ratings(self):
		for row in self.rows:
			for field in ("self_rating", "appraiser_rating"):
				if row.get(field) and cint(row.get(field)) not in scoring.RATINGS:
					frappe.throw(_("Row {0}: a rating is from 1 to 5.").format(row.idx))

	def validate_unique(self):
		existing = frappe.db.get_value(
			"Performance Appraisal",
			{
				"employee": self.employee,
				"appraisal_cycle": self.appraisal_cycle,
				"name": ("!=", self.name or ""),
			},
			"name",
		)
		if existing:
			frappe.throw(
				_("{0} already has an appraisal for {1}: {2}").format(
					self.employee, self.appraisal_cycle, existing
				)
			)

	def compute(self):
		"""Row scores and totals, computed only on the server."""
		for row in self.rows:
			row.self_score = scoring.score(row.self_rating, row.weight)
			row.appraiser_score = scoring.score(row.appraiser_rating, row.weight)
		totals = scoring.totals(
			[row.as_dict() for row in self.rows], policy.settings().appraisal_quantitative_weight
		)
		self.update(totals)


def _differs(now, was) -> bool:
	if isinstance(now, (int, float)) or isinstance(was, (int, float)):
		return flt(now) != flt(was)
	return str(now or "") != str(was or "")


def _rows(doc) -> list[tuple]:
	return [
		tuple(flt(row.get(f)) if f not in ("section", "indicator") else row.get(f) for f in ROW_FIELDS)
		for row in doc.rows
	]


def on_doctype_update():
	frappe.db.add_unique("Performance Appraisal", ["employee", "appraisal_cycle"])
