frappe.ui.form.on("Salary Access PIN", {
	refresh(frm) {
		if (frm.is_new()) {
			frm.set_intro(__("Approving gives this user the right to set their own 6-digit PIN. They also need the Salary Viewer role and an HR role that can open payroll documents."));
			return;
		}
		frm.set_intro(frm.doc.pin_set_on ? "" : __("Waiting for the user to set their PIN. They will be asked the next time they open a salary document."));
		if (frm.doc.pin_set_on) {
			frm.add_custom_button(__("Reset PIN"), () =>
				frappe.confirm(__("Clear {0}'s PIN? They will set a new one on their next salary view.", [frm.doc.user]), () =>
					frappe.call("future.hr.salary_privacy.reset_pin", { user: frm.doc.user }).then(() => frm.reload_doc())
				)
			);
		}
	},
});
