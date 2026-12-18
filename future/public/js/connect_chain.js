// Future Connect approval chain (future/mobile/connect/chain.py): "Approve (level n of m)" and
// "Reject" for the current level's approver (or HR Manager / System Manager on their behalf).
// Included for each chain doctype through hooks.doctype_js; registering is idempotent.
frappe.provide("future.connect_chain");

future.connect_chain.registered = future.connect_chain.registered || {};

future.connect_chain.decide = function (frm, decision, reason) {
	return frappe.call({
		method: "future.mobile.connect.chain.decide_from_desk",
		args: {
			doctype: frm.doctype,
			name: frm.doc.name,
			decision: decision,
			reason: reason || "",
			// Refused when the request was saved since this form loaded it.
			expected_modified: frm.doc.modified,
		},
		freeze: true,
		callback: () => frm.reload_doc(),
	});
};

future.connect_chain.refresh = function (frm) {
	const state = (frm.doc.__onload || {}).connect_chain;
	if (!state || !state.can_act || frm.is_new()) return;

	const label = __("Approve (level {0} of {1})", [state.level, state.levels]);
	frm.add_custom_button(label, () => {
		frappe.confirm(__("Approve this request at level {0} ({1})?", [state.level, state.label]), () =>
			future.connect_chain.decide(frm, "Approve")
		);
	}).addClass("btn-primary");

	frm.add_custom_button(__("Reject"), () => {
		frappe.prompt(
			{ fieldname: "reason", fieldtype: "Small Text", label: __("Reason"), reqd: 1 },
			(values) => future.connect_chain.decide(frm, "Reject", values.reason),
			__("Reject request"),
			__("Reject")
		);
	});
};

[
	"Leave Application",
	"Attendance Request",
	"Compensatory Leave Request",
	"Expense Claim",
	"Travel Request",
].forEach(
	(doctype) => {
		if (future.connect_chain.registered[doctype]) return;
		future.connect_chain.registered[doctype] = true;
		frappe.ui.form.on(doctype, { refresh: future.connect_chain.refresh });
	}
);
