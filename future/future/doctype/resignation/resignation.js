const FLOW = "future.hr.resignation.flow.";
const EXIT = "future.hr.resignation.exit.";
const GROUP = __("Actions");

frappe.ui.form.on("Resignation", {
	refresh(frm) {
		if (frm.is_new()) return;
		// the server refuses these once HR has picked the resignation up
		["employee", "resignation_date"].forEach((f) =>
			frm.set_df_property(f, "read_only", frm.doc.status !== "Submitted")
		);
		const token = (frm.__rsg_token = frappe.utils.get_random(8));
		const name = frm.doc.name;
		frappe.xcall("future.hr.resignation.desk.form_state", { name }).then((state) => {
			if (frm.__rsg_token !== token || frm.doc.name !== name) return; // a newer refresh won
			frm.toggle_display("clearance_html", !!state.can_hr);
			render_clearance(frm, state.clearance_tasks || []);
			add_actions(frm, state);
		});
	},
});

function call(frm, method, args, done) {
	return frappe.call({ method, args: { name: frm.doc.name, ...args }, freeze: true }).then((r) => {
		frm.reload_doc();
		done && done(r.message);
		return r.message;
	});
}

function add_actions(frm, state) {
	const status = frm.doc.status;
	const is = (...s) => s.includes(status);
	const add = (label, fn) => frm.add_custom_button(__(label), fn, GROUP);
	const { can_hr, can_manager } = state;

	if (can_hr && is("Submitted")) add("Start Review", () => call(frm, FLOW + "start_review"));
	if (can_hr && is("Under Review", "Pending Approval")) {
		add("Request Clarification", () => request_clarification(frm));
	}
	if (can_hr && is("Under Review") && !frm.doc.sent_for_recommendation) {
		add("Send for Recommendation", () => call(frm, FLOW + "send_for_recommendation"));
	}
	if (can_manager && is("Under Review", "Pending Approval")) {
		add("Approve", () => approve(frm, state.preview));
		add("Reject", () => reject(frm));
	}
	if (can_manager && is("Approved", "Notice Period", "Exit Clearance")) {
		add("Update LWD", () => update_lwd(frm));
	}
	if (can_hr && (is("Approved", "Notice Period") || state.can_restart_clearance)) {
		add("Start Exit Clearance", () => call(frm, EXIT + "start_clearance"));
	}
	if (
		can_hr &&
		is("Approved", "Notice Period", "Exit Clearance", "Relieved") &&
		!frm.doc.full_and_final_statement
	) {
		add("Create Full & Final", () => create_fnf(frm));
	}
	if (can_manager && is("Exit Clearance")) {
		add("Mark Relieved", () => mark_relieved(frm, state.warnings_preview || []));
	}
	if (can_manager && is("Relieved")) {
		if (!frm.doc.relieving_letter_issued) {
			add("Issue Relieving Letter", () => issue(frm, "relieving_letter"));
		}
		if (!frm.doc.experience_certificate_issued) {
			add("Issue Experience Certificate", () => issue(frm, "experience_certificate"));
		}
	}
}

function request_clarification(frm) {
	const d = new frappe.ui.Dialog({
		title: __("Request Clarification"),
		fields: [{ fieldname: "question", label: __("Question"), fieldtype: "Small Text", reqd: 1 }],
		primary_action_label: __("Send"),
		primary_action: (v) => call(frm, FLOW + "request_clarification", { question: v.question }, () => d.hide()),
	});
	d.show();
}

function reject(frm) {
	const d = new frappe.ui.Dialog({
		title: __("Reject Resignation"),
		fields: [{ fieldname: "hr_remark", label: __("HR Remark"), fieldtype: "Small Text", reqd: 1 }],
		primary_action_label: __("Reject"),
		primary_action: (v) => call(frm, FLOW + "reject", { hr_remark: v.hr_remark }, () => d.hide()),
	});
	d.show();
}

// Notice days and LWD edit each other. `last` holds the value each field is known to have, so an
// onchange that only echoes a value we set (or a default) is ignored and never counts as a user edit.
function link_notice(d, base, state) {
	const put = (field, value) => {
		state.last[field] = value;
		d.set_value(field, value);
	};
	const user_changed = (field) => {
		const value = d.get_value(field);
		if (value === state.last[field] || (value == null && state.last[field] == null)) return false;
		state.last[field] = value;
		return true;
	};
	const untick_waive = (days) => {
		if (d.fields_dict.waive && days > 0 && state.last.waive) put("waive", 0);
	};
	return {
		notice_days() {
			if (!user_changed("notice_days")) return;
			const days = cint(d.get_value("notice_days"));
			state.edited = "notice_days";
			put("lwd", frappe.datetime.add_days(base, days));
			untick_waive(days);
		},
		lwd() {
			if (!user_changed("lwd") || !d.get_value("lwd")) return;
			const days = frappe.datetime.get_diff(d.get_value("lwd"), base);
			state.edited = "lwd";
			put("notice_days", days);
			untick_waive(days);
		},
		waive() {
			if (!user_changed("waive") || !d.get_value("waive")) return;
			state.edited = "lwd";
			put("notice_days", 0);
			put("lwd", base);
		},
	};
}

function approve(frm, preview) {
	preview = preview || {};
	const base = frm.doc.resignation_date;
	const state = {
		edited: null,
		last: { notice_days: preview.notice_days, lwd: preview.lwd, waive: 0 },
	};
	let on;
	const d = new frappe.ui.Dialog({
		title: __("Approve Resignation"),
		fields: [
			{
				fieldname: "policy_notice_days",
				label: __("Policy Notice Days"),
				fieldtype: "Int",
				read_only: 1,
				default: preview.policy_notice_days,
			},
			{
				fieldname: "notice_days",
				label: __("Notice Days"),
				fieldtype: "Int",
				default: preview.notice_days,
				onchange: () => on.notice_days(),
			},
			{
				fieldname: "lwd",
				label: __("Last Working Day"),
				fieldtype: "Date",
				default: preview.lwd,
				onchange: () => on.lwd(),
			},
			{ fieldname: "waive", label: __("Waive Notice"), fieldtype: "Check", onchange: () => on.waive() },
			{ fieldname: "hr_remark", label: __("HR Remark"), fieldtype: "Small Text" },
		],
		primary_action_label: __("Approve"),
		primary_action(v) {
			const args = { waive: v.waive ? 1 : 0, hr_remark: v.hr_remark || "" };
			if (state.edited === "lwd") args.lwd = v.lwd;
			else if (state.edited === "notice_days") args.notice_days = v.notice_days;
			call(frm, FLOW + "approve", args, () => d.hide());
		},
	});
	on = link_notice(d, base, state);
	d.show();
}

function update_lwd(frm) {
	const base = frm.doc.resignation_date;
	const state = { edited: null, last: { notice_days: frm.doc.notice_days, lwd: frm.doc.lwd } };
	let on;
	const d = new frappe.ui.Dialog({
		title: __("Update Last Working Day"),
		fields: [
			{
				fieldname: "notice_days",
				label: __("Notice Days"),
				fieldtype: "Int",
				default: frm.doc.notice_days,
				onchange: () => on.notice_days(),
			},
			{
				fieldname: "lwd",
				label: __("Last Working Day"),
				fieldtype: "Date",
				default: frm.doc.lwd,
				onchange: () => on.lwd(),
			},
		],
		primary_action_label: __("Update"),
		primary_action(v) {
			if (!state.edited) {
				d.hide();
				return;
			}
			const args = state.edited === "lwd" ? { lwd: v.lwd } : { notice_days: v.notice_days };
			call(frm, FLOW + "update_lwd", args, () => d.hide());
		},
	});
	on = link_notice(d, base, state);
	d.show();
}

function create_fnf(frm) {
	frappe.call({ method: EXIT + "create_fnf", args: { name: frm.doc.name }, freeze: true }).then((r) => {
		// a fresh local doc with the server's values, so it is new and unsaved
		const doc = frappe.model.get_new_doc("Full and Final Statement");
		["employee", "company", "transaction_date"].forEach((f) => {
			if (r.message[f]) doc[f] = r.message[f];
		});
		frappe.model.sync(doc);
		frappe.set_route("Form", "Full and Final Statement", doc.name);
	});
}

function mark_relieved(frm, warnings) {
	const esc = frappe.utils.escape_html;
	let message = __("Mark {0} as relieved? The employee will be set to Left.", [
		esc(frm.doc.employee_name || frm.doc.employee),
	]);
	if (warnings.length) {
		message +=
			`<p class="text-warning" style="margin-top: var(--margin-md)">${__("Please note:")}</p>` +
			"<ul>" + warnings.map((w) => `<li>${esc(w)}</li>`).join("") + "</ul>";
	}
	frappe.confirm(message, () => call(frm, EXIT + "mark_relieved"));
}

function issue(frm, kind) {
	call(frm, EXIT + "issue_document", { kind });
}

function render_clearance(frm, tasks) {
	const field = frm.fields_dict.clearance_html;
	if (!field) return;
	if (!tasks.length) {
		field.$wrapper.empty();
		return;
	}
	const esc = frappe.utils.escape_html;
	const rows = tasks
		.map((t) => {
			const link = t.task
				? `<a href="${frappe.utils.get_form_link("Task", t.task)}">${esc(t.task)}</a>`
				: "";
			return `<tr><td>${esc(t.activity || "")}</td><td>${esc(t.user || t.role || "")}</td><td>${esc(
				__(t.status || "")
			)}</td><td>${link}</td></tr>`;
		})
		.join("");
	field.$wrapper.html(
		`<table class="table table-bordered table-sm"><thead><tr><th>${__("Activity")}</th><th>${__(
			"Owner"
		)}</th><th>${__("Status")}</th><th>${__("Task")}</th></tr></thead><tbody>${rows}</tbody></table>`
	);
}
