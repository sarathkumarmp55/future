"""Travel approval routing (travel policy FHP001, TR-16..TR-18): who approves a travel claim (and,
from Task 5, a Travel Request), from the approval matrix in Future HR Settings
(`travel_approval_matrix`).

While `travel_policy_enabled` is on, a claim with at least one travel line is approved by the levels
its lines' natures need, instead of the employee's HR Admin -> Team Lead -> Reporting Manager chain.
The chain engine (future.mobile.connect.chain) stores the list on the document
(`custom_approval_levels`) and runs it as it runs the employee's chain; this module only says who is
on it.

- natures(doc): Local Conveyance (an own-vehicle, public transport or parking line within the local
  distance), Inland Travel (daily allowance, hotel and fare lines, or any line beyond the local
  distance), Policy Exception (a line that needs one, a line filed from an older app included),
  Upgrade (a fare class outside the entitlement, or a hotel above its limit: always a Policy
  Exception too), Travel Advance (a Travel Request asking for an advance).
- travel_levels(doc): the union of the natures' levels in the fixed order Reporting Manager,
  Department Head, HR Head, Finance Head, Management; one person decides once (at their first place).
  "A / B" is A, else B when A is nobody (or the applicant); an "A / B" level is already met when A or
  B is on the list for another nature (one of them approves anyway). The claim's applicants
  (claim.applicant_users) are never on it. A level with nobody set is skipped and named in a note to
  HR on the document (note_missing_levels)."""

import frappe
from frappe import _
from frappe.utils import cint, flt

from future.hr.travel import claim, engine
from future.hr.travel.policy import NATURES, SETTINGS, TABLES, enabled

LEVELS_FIELD = "custom_approval_levels"
MATRIX_FIELD = "travel_approval_matrix"
# The levels in their fixed order (TR-18); "A / B" levels resolve to one of these.
ORDER = ("Reporting Manager", "Department Head", "HR Head", "Finance Head", "Management")
ALTERNATIVE = " / "
MANAGEMENT = "Management"
INTERNATIONAL = "International"
# Items of a local trip unless the line's one-way distance is beyond the local distance.
INLAND_ITEMS = claim.INLAND_ITEMS
# Fare reasons the engine gives a class outside the grade's entitlement (engine._fare).
UPGRADE_FARE_MARK = "entitlement"
# Travel Request: the advance Task 5 adds (read only when the field exists).
ADVANCE_FIELDS = ("custom_advance_amount", "custom_advance_needed")
# doc.flags: the levels nobody holds, for note_missing_levels after the save.
MISSING_FLAG = "travel_missing_levels"
MISSING_NOTE = "Travel approval: nobody is set as {0} for this request, so that level was skipped. HR: {1}"
WHERE_TO_SET = {
	"Reporting Manager": "set the employee's Reports To.",
	"Department Head": "set the department's HOD.",
	"HR Head": "set the HR Head in Future HR Settings > Travel & Reimbursement.",
	"Finance Head": "set the Finance Head in Future HR Settings > Travel & Reimbursement.",
	"Management": "set the department's Director, or the Management user in Future HR Settings.",
}


def is_travel_doc(doc) -> bool:
	"""The travel matrix routes this document: the policy is on and it is a Travel Request, or an Expense
	Claim with at least one travel line (claim.before_validate has priced it)."""
	if not enabled():
		return False
	if doc.get("doctype") == "Travel Request":
		return True
	return any(row.get(claim.ITEM_FIELD) for row in doc.get("expenses") or [])


def is_international(doc) -> bool:
	"""A Travel Request for international travel (HRMS travel_type): Management approves it, after the
	matrix's levels (design: international = Management approval, no rate checks)."""
	return doc.get("doctype") == "Travel Request" and doc.get("travel_type") == INTERNATIONAL


def natures(doc) -> list[str]:
	"""The natures of expense of the document, in the matrix's order (policy.NATURES)."""
	found = set()
	if doc.get("doctype") == "Travel Request":
		found.add("Inland Travel")
		if any(flt(doc.get(f)) for f in ADVANCE_FIELDS):
			found.add("Travel Advance")
	else:
		local_km = None
		for row in doc.get("expenses") or []:
			item = row.get(claim.ITEM_FIELD)
			if not item:
				continue  # not a travel line: today's routing has no say in a travel claim
			if item in INLAND_ITEMS:
				found.add("Inland Travel")
			else:
				if local_km is None:
					local_km = flt(engine._tables().local_km)
				found.add(
					"Inland Travel" if flt(row.get("custom_distance_km")) > local_km else "Local Conveyance"
				)
			if cint(row.get("custom_needs_exception")):
				found.add("Policy Exception")
				if _is_upgrade(row, item):
					found.add("Upgrade")
	return [n for n in NATURES if n in found]


def _is_upgrade(row, item) -> bool:
	"""A fare class outside the grade's entitlement, or a hotel above its limit (Builder check 10: a hotel
	upgrade takes the exception path). Its levels are within the Policy Exception's in the seeded matrix."""
	if item == "Fare":
		return UPGRADE_FARE_MARK in (row.get("custom_policy_reasons") or "")
	if item == "Hotel":
		return 0 < flt(row.get("custom_policy_amount")) < flt(row.get("amount"))
	return False


def matrix() -> dict[str, list[str]]:
	"""nature -> its levels in table order (Future HR Settings > travel_approval_matrix)."""
	result: dict[str, list[str]] = {}
	for row in frappe.get_all(
		TABLES[MATRIX_FIELD],
		filters={"parent": SETTINGS, "parenttype": SETTINGS, "parentfield": MATRIX_FIELD},
		fields=["nature", "level"],
		order_by="idx asc",
	):
		result.setdefault(row.nature, []).append(row.level)
	return result


def travel_levels(doc, missing: list | None = None) -> list[tuple[str, str]]:
	"""[(user, label)] of the document's travel approvers in order (see the module). `missing`, when given,
	gets the levels nobody is set for."""
	table = matrix()
	wanted: list[str] = []
	for nature in natures(doc):
		for level in table.get(nature, ()):
			if level not in wanted:
				wanted.append(level)
	if is_international(doc) and MANAGEMENT not in wanted:
		wanted.append(MANAGEMENT)  # international travel: Management approves (spec), after the others
	if not wanted:
		return []
	who = _Resolver(doc)
	picked: dict[str, str] = {}
	for level in wanted:
		if ALTERNATIVE in level:
			continue
		user = who(level)
		if user:
			picked[level] = user
		elif missing is not None and who.unset(level):
			missing.append(level)
	for level in wanted:
		if ALTERNATIVE not in level:
			continue
		options = level.split(ALTERNATIVE)
		if any(o in picked for o in options):
			continue  # one of them approves for another nature
		chosen = next((o for o in options if who(o)), None)
		if chosen:
			picked[chosen] = who(chosen)
		elif missing is not None and all(who.unset(o) for o in options):
			missing.append(level)
	result: list[tuple[str, str]] = []
	for source in ORDER:
		user = picked.get(source)
		if user and user not in {u for u, _label in result}:
			result.append((user, source))
	return result


class _Resolver:
	"""The user of each level for the document, looked up once; None for the applicant (never their own
	approver) and for a level nobody is set for (`unset`)."""

	def __init__(self, doc):
		self.doc = doc
		self.raw: dict[str, str | None] = {}
		self.applicants = claim.applicant_users(doc)

	def __call__(self, source: str) -> str | None:
		user = self._raw(source)
		return None if user in self.applicants else user

	def unset(self, source: str) -> bool:
		return not self._raw(source)

	def _raw(self, source: str) -> str | None:
		if source not in self.raw:
			self.raw[source] = _resolve(self.doc, source) or None
		return self.raw[source]


def _resolve(doc, source: str) -> str | None:
	employee = doc.get("employee")
	if source == "Reporting Manager":
		manager = employee and frappe.db.get_value("Employee", employee, "reports_to")
		return manager and frappe.db.get_value("Employee", manager, "user_id")
	if source == "Department Head":
		if not frappe.get_meta("Department").has_field("custom_hod"):
			return None
		from future.hr.resignation.policy import _department_hod

		department = doc.get("department") or (
			employee and frappe.db.get_value("Employee", employee, "department")
		)
		hod = _department_hod(department)
		return hod and frappe.db.get_value("Employee", hod, "user_id")
	if source == "HR Head":
		return frappe.db.get_single_value(SETTINGS, "travel_hr_head")
	if source == "Finance Head":
		return frappe.db.get_single_value(SETTINGS, "travel_finance_head")
	if source == "Management":
		return claim.management_user(doc)
	return None


def note_missing_levels(doc, method=None):
	"""doc_events hook (on_update): tell HR, on the document, which travel level nobody holds (TR-18). Each
	note once per document."""
	for level in doc.flags.pop(MISSING_FLAG, None) or ():
		text = _(MISSING_NOTE).format(_(level), _(WHERE_TO_SET.get(level, "")))
		if not frappe.db.exists(
			"Comment",
			{
				"reference_doctype": doc.doctype,
				"reference_name": doc.name,
				"comment_type": "Info",
				"content": text,
			},
		):
			doc.add_comment("Info", text)
