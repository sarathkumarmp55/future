// HR approves or rejects in Desk (future.hr.access.profile.decide); the employee only reads the request.
frappe.ui.form.on("Employee Profile Request", {
    refresh(frm) {
        if (frm.is_new() || frm.doc.status !== "Pending") return;
        if (!frappe.user.has_role("HR Manager") && !frappe.user.has_role("HR User")) return;
        for (const [decision, label] of [
            ["Approve", __("Approve")],
            ["Reject", __("Reject")],
        ]) {
            frm.add_custom_button(label, () => decide(frm, decision), __("Decide"));
        }
    },
});

function decide(frm, decision) {
    const d = new frappe.ui.Dialog({
        title: decision === "Approve" ? __("Approve the change") : __("Reject the change"),
        fields: [{ fieldname: "remarks", fieldtype: "Small Text", label: __("Remarks") }],
        primary_action_label: decision === "Approve" ? __("Approve") : __("Reject"),
        primary_action(v) {
            frappe
                .call({
                    method: "future.hr.access.profile.decide",
                    args: { name: frm.doc.name, decision, remarks: v.remarks || "" },
                    freeze: true,
                })
                .then(() => {
                    d.hide();
                    frm.reload_doc();
                });
        },
    });
    d.show();
}
