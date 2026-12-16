const DESK = "future.hr.tenure.desk.";
const FLOW = "future.hr.tenure.flow.";
const GROUP = __("Actions");

frappe.ui.form.on("Tenure Review", {
	refresh(frm) {
		if (frm.is_new()) return;
		const token = (frm.__tr_token = frappe.utils.get_random(8));
		const name = frm.doc.name;
		frappe.xcall(DESK + "form_state", { name }).then((state) => {
			if (frm.__tr_token !== token || frm.doc.name !== name) return; // a newer refresh won
			render_recommendations(frm, state.recommendations || []);
			if (state.can_decide) {
				frm.add_custom_button(__("HR Decision"), () => hr_decision(frm, state), GROUP);
				frm.add_custom_button(__("Cancel Review"), () => cancel_review(frm), GROUP);
			}
		});
	},
});

// keeps the dialog open when the server refuses, so nothing typed is lost
function call(frm, method, args, dialog) {
	return frappe
		.call({ method, args: { name: frm.doc.name, ...args }, freeze: true })
		.then(() => {
			dialog && dialog.hide();
			frm.reload_doc();
		});
}

function hr_decision(frm, state) {
	const extend = state.needs_new_date || [];
	const d = new frappe.ui.Dialog({
		title: __("HR Decision"),
		fields: [
			{
				fieldname: "decision",
				label: __("Decision"),
				fieldtype: "Select",
				options: state.decisions.map((x) => ({ value: x, label: __(x) })),
				reqd: 1,
				onchange: () => toggle(),
			},
			{
				fieldname: "new_date",
				label: __("New Date"),
				fieldtype: "Date",
				description: __("Must be after {0}.", [frappe.datetime.str_to_user(frm.doc.milestone_date)]),
			},
			{
				fieldname: "new_employment_type",
				label: __("New Employment Type"),
				fieldtype: "Link",
				options: "Employment Type",
			},
			{ fieldname: "remark", label: __("Remark"), fieldtype: "Small Text" },
		],
		primary_action_label: __("Record Decision"),
		primary_action(v) {
			call(
				frm,
				FLOW + "hr_decide",
				{
					decision: v.decision,
					new_date: extend.includes(v.decision) ? v.new_date : null,
					new_employment_type: v.new_employment_type || null,
					remark: v.remark || "",
				},
				d,
			);
		},
	});
	function toggle() {
		const decision = d.get_value("decision");
		const needs_date = extend.includes(decision);
		d.set_df_property("new_date", "hidden", needs_date ? 0 : 1);
		d.set_df_property("new_date", "reqd", needs_date ? 1 : 0);
		d.set_df_property(
			"new_employment_type",
			"hidden",
			state.show_employment_type && decision === "Complete training" ? 0 : 1,
		);
	}
	d.show();
	toggle();
}

function cancel_review(frm) {
	const d = new frappe.ui.Dialog({
		title: __("Cancel Review"),
		fields: [{ fieldname: "reason", label: __("Reason"), fieldtype: "Small Text", reqd: 1 }],
		primary_action_label: __("Cancel Review"),
		primary_action: (v) => call(frm, FLOW + "cancel", { reason: v.reason }, d),
	});
	d.show();
}

function render_recommendations(frm, rows) {
	const esc = frappe.utils.escape_html;
	const names = { rm: __("Reporting Manager"), hod: __("HOD") };
	const html = rows
		.map((r) => {
			const remark = r.remark ? ` <span class="text-muted">- ${esc(r.remark)}</span>` : "";
			return `<div>${names[r.step] || esc(r.step)}: <b>${esc(__(r.value_label))}</b>${remark}</div>`;
		})
		.join("");
	frm.dashboard.clear_headline();
	if (html) frm.dashboard.set_headline(html);
}
