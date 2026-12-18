"""The request kinds the app supports, in the order the app shows them (see kinds.base.Kind)."""

import frappe
from frappe import _

from future.mobile.kinds.advance import AdvanceKind
from future.mobile.kinds.attendance import AttendanceKind
from future.mobile.kinds.base import Kind
from future.mobile.kinds.compoff import CompOffKind
from future.mobile.kinds.expense import ExpenseKind
from future.mobile.kinds.leave import LeaveKind
from future.mobile.kinds.mrf import MrfKind
from future.mobile.kinds.resignation import ResignationKind
from future.mobile.kinds.shift import ShiftKind
from future.mobile.kinds.tenure import TenureKind
from future.mobile.kinds.travel import TravelKind

KINDS: dict[str, Kind] = {
	kind.key: kind
	for kind in (
		LeaveKind(),
		AttendanceKind(),
		CompOffKind(),
		ShiftKind(),
		ExpenseKind(),
		AdvanceKind(),
		ResignationKind(),
		TenureKind(),
		MrfKind(),
		# Travel policy: newer app builds ask for it (TravelKind.has_queue); last, so older keys keep their order.
		TravelKind(),
	)
}


def get_kind(kind: str) -> Kind:
	"""The registered kind named `kind`; ValidationError for any other value."""
	if kind not in KINDS:
		frappe.throw(_("Unsupported request type."))
	return KINDS[kind]


def kind_for_doctype(doctype: str | None) -> Kind | None:
	"""The registered kind for `doctype` (a request's reference_document_type); None for any other."""
	return next((kind for kind in KINDS.values() if kind.doctype == doctype), None) if doctype else None
