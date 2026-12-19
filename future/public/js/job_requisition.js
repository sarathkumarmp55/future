// MRF: whoever acts at the requisition's stage decides here as in the app (future.hr.mrf.flow): at
// Verification the verifier role holder Verifies, at Director Approval the director Approves; both may Ask
// clarification (question required) and Reject (reason required). Banners show the stage and who acts, and
// the TAT and positions filled. What may be done comes from the server (__onload.mrf, set only while MRF is
// switched on).
frappe.ui.form.on("Job Requisition", {
	refresh(frm) {
		const mrf = (frm.doc.__onload || {}).mrf;
		if (!mrf) return;
		show_stage(frm, mrf);
		show_tat(frm, mrf);
		const group = __("MRF");
		if (mrf.can_verify) {
			// with Director approval off, Verify approves
			const label = mrf.verify_approves ? __("Approve") : __("Verify");
			frm.add_custom_button(label, () => decide(frm, "verify"), group);
		}
		if (mrf.can_approve) {
			frm.add_custom_button(__("Approve"), () => decide(frm, "approve"), group);
		}
		if (mrf.can_ask) {
			frm.add_custom_button(
				__("Ask clarification"),
				() => ask(frm, "ask_clarification", __("Ask clarification"), __("Question"), "question"),
				group,
			);
		}
		if (mrf.can_reject) {
			frm.add_custom_button(
				__("Reject"),
				() => ask(frm, "reject", __("Reject"), __("Reason"), "reason"),
				group,
			);
		}
	},
});

function show_stage(frm, mrf) {
	if (!mrf.stage) return;
	const parts = [__("Stage: {0}", [__(mrf.stage)])];
	if (mrf.waiting_for) parts.push(__("waiting for {0}", [mrf.waiting_for]));
	if (mrf.verified_by) parts.push(__("verified by {0}", [mrf.verified_by]));
	frm.dashboard.add_comment(parts.join(" · "), "blue", true);
}

function show_tat(frm, mrf) {
	const doc = frm.doc;
	if (!doc.custom_tat_days) return;
	const parts = [__("TAT: {0} days ({1})", [doc.custom_tat_days, __(doc.custom_tat_category || "")])];
	if (doc.custom_tat_due) {
		parts.push(__("due {0}", [frappe.datetime.str_to_user(doc.custom_tat_due)]));
	}
	if (mrf.days_left !== null && mrf.days_left !== undefined) {
		parts.push(
			mrf.days_left >= 0
				? __("{0} days left", [mrf.days_left])
				: __("overdue by {0} days", [-mrf.days_left]),
		);
	}
	parts.push(__("filled {0} of {1}", [mrf.positions_filled, doc.no_of_positions]));
	const overdue = mrf.days_left !== null && mrf.days_left !== undefined && mrf.days_left < 0;
	frm.dashboard.add_comment(parts.join(" · "), overdue ? "red" : "blue", true);
}

function decide(frm, method, args) {
	return frappe
		.call({
			method: `future.hr.mrf.flow.${method}`,
			args: { name: frm.doc.name, ...(args || {}) },
			freeze: true,
		})
		.then(() => frm.reload_doc());
}

function ask(frm, method, title, label, fieldname) {
	frappe.prompt(
		{ fieldname, label, fieldtype: "Small Text", reqd: 1 },
		(values) => decide(frm, method, { [fieldname]: values[fieldname] }),
		title,
		__("Send"),
	);
}
