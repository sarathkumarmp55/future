// Travel policy on Expense Claim lines (future/hr/travel/claim.py). While the policy is on
// (__onload.travel_policy_enabled) a line of a travel Expense Claim Type gets its travel item, which
// shows and requires its travel fields; the server prices it on save. HRMS's amount handler copies
// the claimed amount into the sanctioned amount: on a travel line the policy and sanctioned amounts
// are cleared instead and the line says it will be re-priced on save (the server sets them; it never
// takes them from the form). With the policy off nothing here changes anything.
frappe.provide("future.travel_claim");

future.travel_claim.enabled = function (frm) {
	return !!(frm.doc.__onload || {}).travel_policy_enabled;
};

future.travel_claim.REPRICE = __("Will be re-priced on save.");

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
			// Not the stale policy figures: the server prices the line again on save.
			frappe.model.set_value(cdt, cdn, {
				sanctioned_amount: 0,
				custom_policy_amount: 0,
				custom_policy_reasons: future.travel_claim.REPRICE,
			});
			frappe.show_alert({
				message: __("Row {0}: the travel policy re-prices this line on save.", [row.idx]),
				indicator: "blue",
			});
		},
	});
}
