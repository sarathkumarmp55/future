// Travel policy on Expense Claim lines (future/hr/travel/claim.py). While the policy is on
// (__onload.travel_policy_enabled) a line of a travel Expense Claim Type gets its travel item, which
// shows and requires its travel fields; the server prices it on save. HRMS's amount handler copies
// the claimed amount into the sanctioned amount: on a travel line that is put back to the policy's
// sanction (min(claimed, policy amount), or claimed once the exception is approved), which the
// server sets again on save. With the policy off nothing here changes anything.
frappe.provide("future.travel_claim");

future.travel_claim.enabled = function (frm) {
	return !!(frm.doc.__onload || {}).travel_policy_enabled;
};

future.travel_claim.sanction = function (row) {
	const claimed = flt(row.amount);
	if (row.custom_exception_approved) return claimed;
	return Math.min(claimed, flt(row.custom_policy_amount));
};

if (!future.travel_claim.registered) {
	future.travel_claim.registered = true;

	frappe.ui.form.on("Expense Claim Detail", {
		expense_type(frm, cdt, cdn) {
			const row = locals[cdt][cdn];
			if (!future.travel_claim.enabled(frm) || !row.expense_type) {
				if (row.custom_travel_item) frappe.model.set_value(cdt, cdn, "custom_travel_item", "");
				return;
			}
			frappe.db
				.get_value("Expense Claim Type", row.expense_type, "custom_travel_item")
				.then((r) => {
					const item = (r.message || {}).custom_travel_item || "";
					frappe.model.set_value(cdt, cdn, "custom_travel_item", item);
				});
		},

		amount(frm, cdt, cdn) {
			const row = locals[cdt][cdn];
			if (!future.travel_claim.enabled(frm) || !row.custom_travel_item) return;
			frappe.model.set_value(cdt, cdn, "sanctioned_amount", future.travel_claim.sanction(row));
		},
	});
}
