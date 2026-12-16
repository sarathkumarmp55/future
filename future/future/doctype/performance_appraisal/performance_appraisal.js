// HR actions of the appraisal flow (future.hr.performance.desk); the employee and appraiser steps are in
// the Future Connect app.
const PA_DESK = "future.hr.performance.desk.";
const PA_GROUP = __("Actions");

frappe.ui.form.on("Performance Appraisal", {
	refresh(frm) {
		if (frm.is_new()) return;
		const token = (frm.__pa_token = frappe.utils.get_random(8));
		const name = frm.doc.name;
		frappe.xcall(PA_DESK + "form_state", { name }).then((state) => {
			if (frm.__pa_token !== token || frm.doc.name !== name) return; // a newer refresh won
			if (state.send_back_employee) {
				frm.add_custom_button(__("Send back to employee"), () => send_back(frm, "employee"), PA_GROUP);
			}
			if (state.send_back_appraiser) {
				frm.add_custom_button(__("Send back to appraiser"), () => send_back(frm, "appraiser"), PA_GROUP);
			}
			if (state.complete) {
				frm.add_custom_button(__("Complete"), () => complete(frm), PA_GROUP);
			}
			if (state.set_appraiser) {
				frm.add_custom_button(__("Set appraiser"), () => set_appraiser(frm), PA_GROUP);
			}
		});
	},
});

// keeps the dialog open when the server refuses, so nothing typed is lost
function pa_call(frm, method, args, dialog) {
	if (frm.is_dirty()) {
		frappe.msgprint(__("Save the form first."));
		return;
	}
	return frappe
		.call({ method: PA_DESK + method, args: { name: frm.doc.name, ...args }, freeze: true })
		.then(() => {
			dialog.hide();
			frm.reload_doc();
		});
}

function send_back(frm, to) {
	const d = new frappe.ui.Dialog({
		title: to === "employee" ? __("Send back to employee") : __("Send back to appraiser"),
		fields: [{ fieldname: "reason", label: __("Reason"), fieldtype: "Small Text", reqd: 1 }],
		primary_action_label: __("Send back"),
		primary_action: (v) => pa_call(frm, "send_back", { to, reason: v.reason }, d),
	});
	d.show();
}

function complete(frm) {
	const d = new frappe.ui.Dialog({
		title: __("Complete"),
		fields: [
			{
				fieldname: "remarks",
				label: __("HR Remarks"),
				fieldtype: "Small Text",
				reqd: 1,
				default: frm.doc.hr_remarks || "",
			},
		],
		primary_action_label: __("Complete"),
		primary_action: (v) => pa_call(frm, "complete", { remarks: v.remarks }, d),
	});
	d.show();
}

function set_appraiser(frm) {
	const d = new frappe.ui.Dialog({
		title: __("Set appraiser"),
		fields: [
			{
				fieldname: "employee",
				label: __("Appraiser"),
				fieldtype: "Link",
				options: "Employee",
				reqd: 1,
				default: frm.doc.appraiser || "",
				get_query: () => ({ filters: { status: "Active", name: ["!=", frm.doc.employee] } }),
			},
		],
		primary_action_label: __("Set"),
		primary_action: (v) => pa_call(frm, "set_appraiser", { employee: v.employee }, d),
	});
	d.show();
}
