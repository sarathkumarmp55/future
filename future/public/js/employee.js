// Group (custom_payroll_group) is required for a new employee: it decides the Employee ID
// (Future HR Settings > Employee ID by Group). Existing employees can be saved without it.
frappe.ui.form.on("Employee", {
    refresh(frm) {
        frm.toggle_reqd("custom_payroll_group", frm.is_new());
    },
});
