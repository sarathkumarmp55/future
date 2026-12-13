frappe.ui.form.on("Social Post", {
	refresh(frm) {
		if (frm.is_new() || frm.doc.status !== "Pending") return;
		frm.add_custom_button(__("Approve"), () => {
			frm.call("approve").then(() => frm.reload_doc());
		}, __("Moderate"));
		frm.add_custom_button(__("Reject"), () => {
			frappe.prompt(
				{ fieldname: "reason", fieldtype: "Small Text", label: __("Reason"), reqd: 1 },
				(values) => frm.call("reject", { reason: values.reason }).then(() => frm.reload_doc()),
				__("Reject post")
			);
		}, __("Moderate"));
	},
});
