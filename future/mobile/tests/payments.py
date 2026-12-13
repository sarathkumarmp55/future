"""Paying advances and claims in tests, as finance would on HRMS 16.

HRMS 15's `make_bank_entry` (a Journal Entry) for Employee Advance and Expense Claim is gone in
HRMS 16; the desk's "Payment" button makes a Payment Entry with get_payment_entry_for_employee.
"""

import frappe
from frappe.utils import nowdate
from hrms.overrides.employee_payment_entry import get_payment_entry_for_employee


def pay(doctype: str, name: str, reference: str = "HR-API-TEST"):
	"""Pay `doctype` `name` in full with HRMS's own Payment Entry; return it (submitted)."""
	pe = get_payment_entry_for_employee(doctype, name)
	pe.posting_date = nowdate()
	pe.reference_no = reference
	pe.reference_date = nowdate()
	pe.insert()
	pe.submit()
	return pe


def clean_payment_entries(doctype: str, names) -> None:
	"""The Payment Entries that paid these advances or claims, with their ledger rows."""
	entries = frappe.get_all(
		"Payment Entry Reference",
		filters={"reference_doctype": doctype, "reference_name": ("in", names or [""])},
		pluck="parent",
		distinct=True,
	)
	for pe in entries:
		if frappe.db.get_value("Payment Entry", pe, "docstatus") == 1:
			frappe.get_doc("Payment Entry", pe).cancel()
	for pe in entries:
		frappe.delete_doc("Payment Entry", pe, force=1, ignore_permissions=True)
		for ledger in ("GL Entry", "Payment Ledger Entry", "Advance Payment Ledger Entry"):
			frappe.db.delete(ledger, {"voucher_no": pe})
