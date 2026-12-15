// Group (custom_payroll_group) decides the Employee ID (Future HR Settings > Employee ID by Group).
// - New employee: Group is required, the next ID shows under the Group field, and saving asks to
//   confirm the Group and ID.
// - Saved employee: changing the Group asks to confirm and, when the ID belongs to another series,
//   renames the employee to the new Group's next ID (future.hr.employee_id.change_group).
const GROUP = "custom_payroll_group";
const METHOD = "future.hr.employee_id";

frappe.ui.form.on("Employee", {
    refresh(frm) {
        frm.toggle_reqd(GROUP, frm.is_new());
        frm._saved_group = frm.is_new() ? null : frm.doc[GROUP];
        frm._id_confirmed = false;
        show_id_preview(frm);
    },

    custom_payroll_group(frm) {
        if (frm.is_new()) {
            show_id_preview(frm);
            return;
        }
        const group = frm.doc[GROUP];
        if (!group || group === frm._saved_group) return;
        confirm_group_change(frm, group);
    },

    before_save(frm) {
        if (!frm.is_new() || frm._id_confirmed || !frm.doc[GROUP]) return;
        return new Promise((resolve) => {
            frappe.xcall(`${METHOD}.preview_employee_id`, { group: frm.doc[GROUP] }).then((id) => {
                if (!id) return resolve();
                frappe.confirm(
                    __("Group: {0}<br>Employee ID: {1}<br><br>Is the Group correct?", [
                        `<b>${frappe.utils.escape_html(frm.doc[GROUP])}</b>`,
                        `<b>${id}</b>`,
                    ]),
                    () => {
                        frm._id_confirmed = true;
                        resolve();
                    },
                    () => {
                        frappe.validated = false;
                        resolve();
                    },
                );
            }, resolve);
        });
    },
});

function show_id_preview(frm) {
    if (!frm.is_new() || !frm.doc[GROUP]) {
        frm.set_df_property(GROUP, "description", "");
        return;
    }
    frappe.xcall(`${METHOD}.preview_employee_id`, { group: frm.doc[GROUP] }).then((id) => {
        frm.set_df_property(
            GROUP,
            "description",
            id ? __("Employee ID will be: {0}", [`<b>${id}</b>`]) : "",
        );
    });
}

function confirm_group_change(frm, group) {
    const revert = () => frm.set_value(GROUP, frm._saved_group);
    frappe.xcall(`${METHOD}.preview_employee_id`, { group }).then((next_id) => {
        const message = __(
            "Change the Group from {0} to {1}?<br><br>If the Employee ID {2} does not belong to the {1} series, it changes to {3}. All linked records move to the new ID. Unsaved changes on this form are discarded.",
            [
                `<b>${frappe.utils.escape_html(frm._saved_group || "-")}</b>`,
                `<b>${frappe.utils.escape_html(group)}</b>`,
                `<b>${frm.doc.name}</b>`,
                `<b>${next_id || "-"}</b>`,
            ],
        );
        frappe.confirm(
            message,
            () => {
                frappe
                    .xcall(`${METHOD}.change_group`, { employee: frm.doc.name, group })
                    .then((name) => {
                        frappe.show_alert({
                            message: __("Employee ID: {0}", [name]),
                            indicator: "green",
                        });
                        if (name === frm.doc.name) {
                            frm.reload_doc();
                        } else {
                            frappe.set_route("Form", "Employee", name);
                        }
                    })
                    .catch(revert);
            },
            revert,
        );
    });
}
