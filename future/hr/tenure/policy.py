"""Probation, trainee and contract milestones. Every number comes from Future HR Settings."""

import frappe
from frappe.utils import add_months, cint, getdate, today

from future.hr.consultant.policy import is_consultant

SETTINGS = "Future HR Settings"
# the settings fields of this feature that do not start with tenure_
NONZERO = ("probation_months", "tenure_review_lead_days", "contract_review_lead_days")
OWNED = ("probation_months", "trainee_default_months", "contract_review_lead_days")
_DEFAULT_PROBATION_TYPES = ("Employee", "Faculty")
_DEFAULT_TRAINEE_TYPES = ("Trainee",)
TERMINAL = {
	"Probation": ("Confirm", "Not confirmed"),
	"Trainee": ("Complete training", "Not continued"),
	"Contract": ("Do not renew",),
}
EXTEND = {"Probation": "Extend probation", "Trainee": "Extend training", "Contract": "Renew"}
# a review in one of these is finished with: it neither blocks nor counts
CLOSED = ("Cancelled", "Closed")


def _owned(df) -> bool:
	return df.fieldname.startswith("tenure_") or df.fieldname in OWNED


def settings() -> frappe._dict:
	"""The tenure settings (not cached, so a saved change applies at once).

	A site whose settings were saved before these fields existed has no stored value for them
	(Frappe applies defaults only when a Single has no rows at all), so a missing value falls back
	to the field's default from the doctype."""
	conf = frappe._dict(frappe.get_single(SETTINGS).as_dict())
	stored = frappe.db.get_singles_dict(SETTINGS)
	for df in frappe.get_meta(SETTINGS).fields:
		if not _owned(df):
			continue
		# a Desk save stores 0 for an Int never filled in, and 0 means nothing for these three
		unset = stored.get(df.fieldname) in (None, "") or (
			df.fieldname in NONZERO and not cint(conf.get(df.fieldname))
		)
		if unset and df.default:
			conf[df.fieldname] = cint(df.default) if df.fieldtype in ("Int", "Check") else df.default
	conf.probation_types = [r.employment_type for r in conf.probation_employment_types or []]
	conf.trainee_types = [r.employment_type for r in conf.trainee_employment_types or []]
	return conf


def seed_default_types() -> None:
	"""after_migrate: store the default of every tenure setting with no stored value, and fill an empty
	type table with the default rows (those that exist as Employment Types). A table that already has
	rows is left alone. Written directly: saving the Single would store every unset number as 0."""
	stored = frappe.db.get_singles_dict(SETTINGS)
	for df in frappe.get_meta(SETTINGS).fields:
		if _owned(df) and df.default and stored.get(df.fieldname) in (None, ""):
			frappe.db.set_single_value(SETTINGS, df.fieldname, df.default)
	for table, defaults in (
		("probation_employment_types", _DEFAULT_PROBATION_TYPES),
		("trainee_employment_types", _DEFAULT_TRAINEE_TYPES),
	):
		filters = {"parent": SETTINGS, "parenttype": SETTINGS, "parentfield": table}
		if frappe.db.exists("Tenure Employment Type", filters):
			continue
		names = [name for name in defaults if frappe.db.exists("Employment Type", name)]
		for idx, name in enumerate(names, 1):
			frappe.get_doc(
				{"doctype": "Tenure Employment Type", "employment_type": name, "idx": idx, **filters}
			).db_insert()
	frappe.clear_document_cache(SETTINGS, SETTINGS)


def lead_days(review_type: str) -> int:
	conf = settings()
	return cint(conf.contract_review_lead_days if review_type == "Contract" else conf.tenure_review_lead_days)


def open_review(employee: str, review_type: str) -> str | None:
	"""Name of the employee's review of this type that is not Cancelled or Closed."""
	return frappe.db.get_value(
		"Tenure Review",
		{"employee": employee, "review_type": review_type, "status": ("not in", CLOSED)},
		"name",
	)


def _closed(employee: str, review_type: str, decisions) -> list[frappe._dict]:
	return frappe.get_all(
		"Tenure Review",
		filters={
			"employee": employee,
			"review_type": review_type,
			"status": "Closed",
			"decision": ("in", decisions),
		},
		fields=["name", "decision", "new_date", "milestone_date"],
		order_by="milestone_date desc, creation desc",
	)


def _extended_date(employee: str, review_type: str):
	rows = [r for r in _closed(employee, review_type, (EXTEND[review_type],)) if r.new_date]
	return getdate(rows[0].new_date) if rows else None


def milestones(employee: str) -> list[frappe._dict]:
	"""The milestones currently due for an employee: [{review_type, milestone_date}], one per type."""
	emp = frappe.db.get_value(
		"Employee",
		employee,
		[
			"date_of_joining",
			"employment_type",
			"final_confirmation_date",
			"contract_end_date",
			"custom_trainee_period_months",
		],
		as_dict=True,
	)
	if not emp:
		return []
	conf = settings()
	found = []

	def add(review_type, date):
		# a terminal decision closes exactly the milestone it covered, not an earlier or later one
		if date and not any(
			getdate(r.milestone_date) == getdate(date)
			for r in _closed(employee, review_type, TERMINAL[review_type])
		):
			found.append(frappe._dict(review_type=review_type, milestone_date=getdate(date)))

	doj = emp.date_of_joining and getdate(emp.date_of_joining)
	# a consultant has a contract, not a probation or training period
	consultant = is_consultant(employee)
	if doj and not consultant and emp.employment_type in conf.probation_types:
		date = _extended_date(employee, "Probation") or add_months(doj, cint(conf.probation_months))
		confirmed = emp.final_confirmation_date and (
			getdate(emp.final_confirmation_date) <= max(getdate(today()), getdate(date))
		)
		# confirmed already, or confirmed for a date on or before the day probation would end (HR can
		# decide early, e.g. complete training into a probation type)
		if not confirmed:
			add("Probation", date)
	if doj and not consultant and emp.employment_type in conf.trainee_types:
		months = cint(emp.custom_trainee_period_months) or cint(conf.trainee_default_months)
		add("Trainee", _extended_date(employee, "Trainee") or add_months(doj, months))
	if emp.contract_end_date:
		date = getdate(emp.contract_end_date)
		renewed = _extended_date(employee, "Contract")
		add("Contract", renewed if renewed and renewed > date else date)
	return found
