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
        add_tenure_button(frm);
        add_request_change_button(frm);
        add_appointment_letter_button(frm);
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

// HR Manager: raise the Tenure Review of a milestone that applies now (also how the go-live backlog is worked through).
function add_tenure_button(frm) {
    if (frm.is_new() || frm.doc.status !== "Active" || !frappe.user.has_role("HR Manager")) return;
    if (!frappe.boot.tenure_enabled) return;
    const name = frm.doc.name;
    frm.add_custom_button(
        __("Start Tenure Review"),
        () => {
            frappe.xcall("future.hr.tenure.desk.start_options", { employee: name }).then((types) => {
                if (!types.length) {
                    frappe.msgprint(__("No tenure milestone applies to this employee."));
                    return;
                }
                const d = new frappe.ui.Dialog({
                    title: __("Start Tenure Review"),
                    fields: [
                        {
                            fieldname: "review_type",
                            label: __("Review Type"),
                            fieldtype: "Select",
                            options: types.map((t) => ({ value: t, label: __(t) })),
                            default: types[0],
                            reqd: 1,
                        },
                    ],
                    primary_action_label: __("Start"),
                    primary_action(v) {
                        frappe
                            .call({
                                method: "future.hr.tenure.flow.start_review",
                                args: { employee: name, review_type: v.review_type },
                                freeze: true,
                            })
                            .then((r) => {
                                d.hide();
                                frappe.set_route("Form", "Tenure Review", r.message);
                            });
                    },
                });
                d.show();
            });
        },
        __("Actions"),
    );
}

// Employee Access: a restricted employee changes fields outside the self-edit list through an Employee
// Profile Request that HR approves (future.hr.access.profile). The server offers the fields only on the
// user's own record while they are restricted, so the button shows nowhere else.
function add_request_change_button(frm) {
    if (frm.is_new() || !frm.doc.user_id || frm.doc.user_id !== frappe.session.user) return;
    const employee = frm.doc.name;
    frappe
        .xcall("future.hr.access.profile.requestable_fields", { employee })
        .then((fields) => {
            if (!fields || !fields.length || frm.doc.name !== employee) return;
            frm.add_custom_button(__("Request Change"), () => request_change_dialog(frm, fields));
        });
}

function request_change_dialog(frm, fields) {
    // labels can repeat; the fieldname tells them apart
    const counts = {};
    fields.forEach((f) => (counts[f.label] = (counts[f.label] || 0) + 1));
    const by_label = {};
    fields.forEach((f) => {
        by_label[counts[f.label] > 1 ? `${f.label} (${f.fieldname})` : f.label] = f.fieldname;
    });
    const d = new frappe.ui.Dialog({
        title: __("Request Change"),
        size: "large",
        fields: [
            {
                fieldname: "changes",
                fieldtype: "Table",
                label: __("Changes"),
                reqd: 1,
                in_place_edit: true,
                data: [{}],
                fields: [
                    {
                        fieldname: "field",
                        fieldtype: "Select",
                        label: __("Field"),
                        options: ["", ...Object.keys(by_label).sort()],
                        in_list_view: 1,
                        reqd: 1,
                    },
                    {
                        fieldname: "value",
                        fieldtype: "Data",
                        label: __("New Value"),
                        in_list_view: 1,
                    },
                ],
            },
            { fieldname: "reason", fieldtype: "Small Text", label: __("Reason") },
            { fieldname: "attachment", fieldtype: "Attach", label: __("Attachment") },
        ],
        primary_action_label: __("Send to HR"),
        primary_action(v) {
            const changes = (v.changes || [])
                .filter((row) => row.field)
                .map((row) => ({ fieldname: by_label[row.field], value: row.value || "" }));
            frappe
                .call({
                    method: "future.hr.access.profile.request_change",
                    args: {
                        employee: frm.doc.name,
                        changes,
                        reason: v.reason || "",
                        attachment: v.attachment || "",
                    },
                    freeze: true,
                })
                .then((r) => {
                    d.hide();
                    frappe.show_alert({
                        message: __("Request {0} sent to HR", [r.message]),
                        indicator: "green",
                    });
                });
        },
    });
    d.show();
}

// Appointment Letter (future.hr.appointment): downloads the PDF on the Edfuture letterhead. The first
// click gives the letter its Ref. No. and date, later clicks reprint with the same ones. HR only; the
// server checks the roles again. prepare() first, so a missing CTC etc. shows here as a message.
function add_appointment_letter_button(frm) {
    if (frm.is_new() || !frappe.user.has_role(["HR Manager", "HR User", "System Manager"])) return;
    frm.add_custom_button(__("Appointment Letter"), () => {
        // opened on the click itself: a window opened after the server call is blocked as a pop-up
        const tab = window.open("", "_blank");
        frappe
            .call({
                method: "future.hr.appointment.prepare",
                args: { employee: frm.doc.name },
                freeze: true,
            })
            .then(() => {
                const url = `/api/method/future.hr.appointment.download_letter?${new URLSearchParams({
                    employee: frm.doc.name,
                })}`;
                if (tab) tab.location = url;
                else window.open(url, "_blank");
                frm.reload_doc();
            })
            .catch(() => tab && tab.close());
    });
}
