const FLOW = "future.hr.resignation.flow.";
const EXIT = "future.hr.resignation.exit.";
const GROUP = __("Actions");

frappe.ui.form.on("Resignation", {
	refresh(frm) {
		if (frm.is_new()) return;
		frappe
			.xcall("future.hr.resignation.desk.form_state", { name: frm.doc.name })
			.then((state) => {
				frm.__state = state;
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
	if (can_hr && is("Approved", "Notice Period")) {
		add("Start Exit Clearance", () => call(frm, EXIT + "start_clearance"));
	}
	if (
		can_hr &&
		is("Approved", "Notice Period", "Exit Clearance", "Relieved") &&
		!frm.doc.full_and_final_statement
	) {
		add("Create Full & Final", () => create_fnf(frm));
	}
	if (can_manager && is("Exit Clearance")) add("Mark Relieved", () => mark_relieved(frm));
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
	frappe.prompt(
		[{ fieldname: "question", label: __("Question"), fieldtype: "Small Text", reqd: 1 }],
		(v) => call(frm, FLOW + "request_clarification", { question: v.question }),
		__("Request Clarification"),
		__("Send")
	);
}

function reject(frm) {
	frappe.prompt(
		[{ fieldname: "hr_remark", label: __("HR Remark"), fieldtype: "Small Text", reqd: 1 }],
		(v) => call(frm, FLOW + "reject", { hr_remark: v.hr_remark }),
		__("Reject Resignation"),
		__("Reject")
	);
}

function approve(frm, preview) {
	preview = preview || {};
	const base = frm.doc.resignation_date;
	let edited = null; // "lwd" or "notice_days": the field the user touched last
	let busy = false;
	const set_both = (d, days, lwd) => {
		busy = true;
		d.set_value("notice_days", days);
		d.set_value("lwd", lwd);
		busy = false;
	};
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
				onchange() {
					if (busy) return;
					edited = "notice_days";
					const days = cint(d.get_value("notice_days"));
					busy = true;
					d.set_value("lwd", frappe.datetime.add_days(base, days));
					busy = false;
				},
			},
			{
				fieldname: "lwd",
				label: __("Last Working Day"),
				fieldtype: "Date",
				default: preview.lwd,
				onchange() {
					if (busy) return;
					const lwd = d.get_value("lwd");
					if (!lwd) return;
					edited = "lwd";
					busy = true;
					d.set_value("notice_days", frappe.datetime.get_diff(lwd, base));
					busy = false;
				},
			},
			{
				fieldname: "waive",
				label: __("Waive Notice"),
				fieldtype: "Check",
				onchange() {
					if (busy || !d.get_value("waive")) return;
					edited = "lwd";
					set_both(d, 0, base);
				},
			},
			{ fieldname: "hr_remark", label: __("HR Remark"), fieldtype: "Small Text" },
		],
		primary_action_label: __("Approve"),
		primary_action(v) {
			const args = { waive: v.waive ? 1 : 0, hr_remark: v.hr_remark || "" };
			if (edited === "lwd") args.lwd = v.lwd;
			else if (edited === "notice_days") args.notice_days = v.notice_days;
			d.hide();
			call(frm, FLOW + "approve", args);
		},
	});
	d.show();
}

function update_lwd(frm) {
	const base = frm.doc.resignation_date;
	let edited = null;
	let busy = false;
	const d = new frappe.ui.Dialog({
		title: __("Update Last Working Day"),
		fields: [
			{
				fieldname: "notice_days",
				label: __("Notice Days"),
				fieldtype: "Int",
				default: frm.doc.notice_days,
				onchange() {
					if (busy) return;
					edited = "notice_days";
					busy = true;
					d.set_value("lwd", frappe.datetime.add_days(base, cint(d.get_value("notice_days"))));
					busy = false;
				},
			},
			{
				fieldname: "lwd",
				label: __("Last Working Day"),
				fieldtype: "Date",
				default: frm.doc.lwd,
				onchange() {
					if (busy || !d.get_value("lwd")) return;
					edited = "lwd";
					busy = true;
					d.set_value("notice_days", frappe.datetime.get_diff(d.get_value("lwd"), base));
					busy = false;
				},
			},
		],
		primary_action_label: __("Update"),
		primary_action(v) {
			if (!edited) {
				d.hide();
				return;
			}
			const args = edited === "lwd" ? { lwd: v.lwd } : { notice_days: v.notice_days };
			d.hide();
			call(frm, FLOW + "update_lwd", args);
		},
	});
	d.show();
}

function create_fnf(frm) {
	frappe.call({ method: EXIT + "create_fnf", args: { name: frm.doc.name }, freeze: true }).then((r) => {
		const doc = frappe.model.sync(r.message)[0];
		frappe.set_route("Form", "Full and Final Statement", doc.name);
	});
}

function mark_relieved(frm) {
	frappe.confirm(
		__("Mark {0} as relieved? The employee will be set to Left.", [frm.doc.employee_name || frm.doc.employee]),
		() =>
			call(frm, EXIT + "mark_relieved", {}, (out) => {
				const warnings = (out && out.warnings) || [];
				if (warnings.length) {
					frappe.msgprint({
						title: __("Relieved, with warnings"),
						indicator: "orange",
						message: "<ul>" + warnings.map((w) => `<li>${frappe.utils.escape_html(w)}</li>`).join("") + "</ul>",
					});
				}
			})
	);
}

function issue(frm, kind) {
	call(frm, EXIT + "issue_document", { kind });
}

function render_clearance(frm, tasks) {
	const field = frm.fields_dict.clearance_html;
	if (!field) return;
	if (!tasks.length) {
		field.$wrapper.html(`<p class="text-muted">${__("No clearance activities yet.")}</p>`);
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
