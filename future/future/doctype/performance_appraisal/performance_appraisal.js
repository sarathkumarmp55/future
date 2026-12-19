// HR actions of the appraisal flow (future.hr.performance.desk); the employee and appraiser steps are in
// the Future Connect app.
const PA_DESK = "future.hr.performance.desk.";
const PA_GROUP = __("Actions");

frappe.ui.form.on("Performance Appraisal", {
	refresh(frm) {
		if (frm.is_new()) return;
		render_goals(frm);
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

// "Goals in this period": the appraisee's goals ending in the cycle (future.hr.goals.appraisal), read only
const PA_RAG = { Green: "green", Amber: "orange", Red: "red" };

function render_goals(frm) {
	const data = frm.doc.__onload && frm.doc.__onload.goals_in_period;
	const field = frm.get_field("goals_html");
	if (!field) return;
	if (!data || !data.goals || !data.goals.length) {
		field.$wrapper.html("");
		return;
	}
	const rows = data.goals
		.map((g) => {
			const dot = `<span class="indicator-pill ${PA_RAG[g.rag] || "gray"}" title="${__(g.rag)}"></span>`;
			const link = `<a href="/app/goal/${encodeURIComponent(g.name)}">${frappe.utils.escape_html(g.goal_name || g.name)}</a>`;
			return `<tr><td>${dot} ${link}</td>
				<td class="text-right">${format_number(g.target_value)}</td>
				<td class="text-right">${format_number(g.achieved_value)}</td>
				<td class="text-right">${g.weight ? format_number(g.weight) + "%" : ""}</td>
				<td>${g.result ? __(g.result) : ""}</td></tr>`;
		})
		.join("");
	const score = data.score === null ? "" : `<p class="text-muted">${__("Goal score")}: <b>${data.score}%</b></p>`;
	field.$wrapper.html(`<div class="form-section-heading">${__("Goals in this period")}
		<span class="text-muted">(${frappe.datetime.str_to_user(data.from)} – ${frappe.datetime.str_to_user(data.to)})</span></div>
		<table class="table table-bordered"><thead><tr>
		<th>${__("Goal")}</th><th class="text-right">${__("Target")}</th><th class="text-right">${__("Achieved")}</th>
		<th class="text-right">${__("Weight")}</th><th>${__("Result")}</th></tr></thead><tbody>${rows}</tbody></table>${score}`);
}
