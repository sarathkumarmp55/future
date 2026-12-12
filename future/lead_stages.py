"""Lead stages and the clickable tiles shown on the Lead list and Lead Dashboard.

One definition for both places, so a tile's number always equals the rows the
list shows when that tile is clicked. Counts go through frappe.get_list, so
lead privacy (future.permissions.visibility) applies automatically.
"""

import frappe
from frappe.utils import add_to_date, cint, now_datetime

# Lead.status values per stage. "New" is every status not listed here.
STAGES = {
	"Contacted": ("Contacted", "Did Not Pick", "Set Reminder", "Schedule Callback", "Follow-up"),
	"Interested": (
		"Interested",
		"Demo Scheduled",
		"Negotiation",
		"Opportunity",
		"Qualified",
		"Manager Approval",
		"Discount Approval Pending",
		"Discount Approved",
		"Payment Approval Pending",
	),
	"Won": ("Payment Done", "Won", "Converted Student"),
	"Lost": ("Disqualified", "Invalid", "Close Lead", "Lost"),
}


# Every Lead.status the app sets (lead.js call outcomes, hand-overs, admissions). Kept in the
# Status field's options after each migrate; options added in Customize Form are kept as well.
LEAD_STATUSES = (
	"Lead", "New", "Contacted", "Interested", "Demo Scheduled", "Negotiation", "Follow-up",
	"Payment Done", "Opportunity", "Qualified", "Manager Approval", "Set Reminder",
	"Schedule Callback", "Disqualified", "Did Not Pick", "Reassign", "Invalid", "Won",
	"Close Lead", "Lost", "Converted Student", "Payment Approval Pending",
	"Discount Approval Pending", "Discount Approved",
)


def ensure_status_options():
	"""Lead.status must offer every status the app sets, or saving such a lead fails with
	'Status cannot be "Did Not Pick"'. Missing ones are appended; nothing is removed."""
	from frappe.custom.doctype.property_setter.property_setter import (
		make_property_setter,
	)

	current = all_statuses()
	missing = [s for s in LEAD_STATUSES if s not in current]
	used = frappe.db.sql_list("select distinct status from tabLead where ifnull(status, '') != ''")
	missing += [s for s in used if s not in current and s not in missing]
	if not missing:
		return
	make_property_setter(
		"Lead", "status", "options", "\n".join(current + missing), "Small Text",
		validate_fields_for_doctype=False, is_system_generated=True,
	)
	frappe.clear_cache(doctype="Lead")


def all_statuses():
	options = frappe.get_meta("Lead").get_field("status").options or ""
	return [s for s in options.split("\n") if s.strip()]


def stage_statuses(stage):
	if stage == "New":
		taken = {s for group in STAGES.values() for s in group}
		return [s for s in all_statuses() if s not in taken]
	return list(STAGES[stage])


def stage_of(status):
	for stage, statuses in STAGES.items():
		if status in statuses:
			return stage
	return "New"


def late_filters():
	"""List filters for leads past the first-call limit (see Lead Settings)."""
	s = frappe.get_cached_doc("Lead Settings")
	untouched = [x.strip() for x in (s.untouched_statuses or "Lead\nNew").split("\n") if x.strip()]
	cutoff = add_to_date(now_datetime(), hours=-cint(s.first_call_hours or 24))
	return [
		["Lead", "status", "in", untouched],
		["Lead", "custom_lead_user", "is", "set"],
		["Lead", "custom_assigned_on", "<", str(cutoff)],
	]


def tiles():
	"""Tile key -> (label, list filters it applies)."""
	return {
		"all": ("Total Leads", []),
		"new": ("Not Called Yet", [["Lead", "status", "in", stage_statuses("New")]]),
		"contacted": ("Contacted", [["Lead", "status", "in", stage_statuses("Contacted")]]),
		"interested": ("Interested", [["Lead", "status", "in", stage_statuses("Interested")]]),
		"won": ("Admissions", [["Lead", "status", "in", stage_statuses("Won")]]),
		"lost": ("Lost", [["Lead", "status", "in", stage_statuses("Lost")]]),
		"late": ("Past First-call Limit", late_filters()),
	}


def ready_for_opportunity(lead):
	"""A lead moves to an Opportunity only once the call connected and the student is interested
	(or it is already further along the pipeline)."""
	return lead.get("custom_connected_status") == "Interested" or stage_of(lead.get("status")) in ("Interested", "Won")


@frappe.whitelist()
def can_make_opportunity(lead):
	doc = frappe.get_doc("Lead", lead)
	doc.check_permission("read")
	return ready_for_opportunity(doc)


def validate_opportunity_from_lead(doc, method=None):
	"""Opportunity before_insert: block opportunities from leads that are not interested yet."""
	if doc.opportunity_from != "Lead" or not doc.party_name or frappe.flags.in_import or frappe.flags.in_migrate:
		return
	lead = frappe.db.get_value("Lead", doc.party_name, ["status", "custom_connected_status"], as_dict=True)
	if lead and not ready_for_opportunity(lead):
		frappe.throw(
			frappe._("Create the opportunity once the lead is Connected and Interested. Update the call status on the lead first."),
			title=frappe._("Lead not interested yet"),
		)


# ----------------------------------------------------------------------------- required reasons
#
# The forms mark these as required (mandatory_depends_on), but Frappe evaluates that only in the
# browser. These validate hooks hold the same rules on the server (API, scripts); data imports are
# exempt so historic rows without reasons can still be loaded.


def _skip():
	return frappe.flags.in_import or frappe.flags.in_migrate or frappe.flags.in_install or frappe.flags.in_patch


def validate_lead_reasons(doc, method=None):
	if _skip():
		return
	if doc.get("custom_connected_status") == "Not Interested" and not (doc.get("custom_reason") or "").strip():
		frappe.throw(frappe._("Type why the student is not interested (Reason)."), frappe.MandatoryError, title=frappe._("Reason needed"))
	if doc.get("custom_student_class") == "Other" and not (doc.get("custom_class") or "").strip():
		frappe.throw(frappe._("Student Class is Other: type which class (Which class?)."), frappe.MandatoryError, title=frappe._("Class needed"))
	sub = doc.get("custom_course_sub_category")
	if sub:
		course = frappe.db.get_value("Course Sub Category", sub, "course_category")
		if course and course != doc.get("custom_course_categories"):
			frappe.throw(
				frappe._("Category {0} belongs to {1}, not {2}.").format(sub, course, doc.get("custom_course_categories") or "-"),
				title=frappe._("Wrong category"),
			)


def validate_opportunity_reasons(doc, method=None):
	if _skip():
		return
	if doc.status in ("Lost", "Closed") and not (doc.get("order_lost_reason") or "").strip():
		frappe.throw(frappe._("Type why this opportunity was lost (Why was it lost?)."), frappe.MandatoryError, title=frappe._("Reason needed"))


def set_opportunity_discount(doc, method=None):
	"""Opportunity validate: the chosen Discount decides percentage and amount; work out the fee to pay."""
	from frappe.utils import flt

	if not doc.get("custom_add_discount"):
		doc.custom_fee_after_discount = 0
		return
	discount = 0
	if doc.get("custom_merit_based") and doc.get("custom_discount_id"):
		row = frappe.db.get_value(
			"Discount", doc.custom_discount_id, ["percentage", "discount_amount", "base_of_discount"], as_dict=True
		)
		if row:
			if doc.get("custom_base_of_discount") and row.base_of_discount != doc.custom_base_of_discount and not _skip():
				frappe.throw(
					frappe._("Discount {0} is of type {1}, not {2}.").format(
						doc.custom_discount_id, row.base_of_discount, doc.custom_base_of_discount
					),
					title=frappe._("Wrong discount"),
				)
			doc.custom_percentage = row.percentage
			doc.custom_discount_amount = row.discount_amount
			discount = flt(row.discount_amount)
	elif doc.get("custom_customer_based"):
		discount = flt(doc.get("custom_special_discount_amount"))
	total = flt(doc.get("custom_total_amount_gst"))
	doc.custom_fee_after_discount = max(total - discount, 0) if total and discount else 0
