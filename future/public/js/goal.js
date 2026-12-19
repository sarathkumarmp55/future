// Goals: an Admissions / Fee Revenue goal is calculated from approved Payment Approval Logs and their
// Sales Invoices (future.hr.goals.sources). "Refresh" recalculates now; "Calculated from" lists them.
// Shown only while Goals is switched on (frappe.boot.goals_enabled, future.hr.performance.desk).
frappe.ui.form.on("Goal", {
	refresh(frm) {
		if (!frappe.boot.goals_enabled) return;
		const info = (frm.doc.__onload || {}).goals || {};
		const colour = { Green: "green", Amber: "orange", Red: "red" }[info.rag];
		if (colour && !frm.is_new()) frm.page.set_indicator(__(info.rag), colour);
		if (info.can_ask) {
			frm.add_custom_button(__("Ask details"), () => prompt_text(frm, __("Ask details"), __("Question"), "ask"), __("Query"));
		}
		if (info.can_answer) {
			frm.add_custom_button(__("Answer"), () => prompt_text(frm, __("Answer"), __("Answer"), "answer"), __("Query"));
		}
		if (frm.is_new() || !["Admissions", "Fee Revenue"].includes(frm.doc.custom_source)) return;
		frm.add_custom_button(__("Refresh"), () => {
			frappe
				.call({ method: "future.hr.goals.sources.refresh", args: { goal: frm.doc.name }, freeze: true })
				.then(() => frm.reload_doc());
		});
		frm.add_custom_button(__("Calculated from"), () => {
			frappe
				.call({ method: "future.hr.goals.sources.trace", args: { goal: frm.doc.name } })
				.then((r) => show_trace(r.message));
		});
	},
});

function prompt_text(frm, title, label, method) {
	frappe.prompt(
		[{ fieldname: "text", fieldtype: "Small Text", label, reqd: 1 }],
		(values) =>
			frappe
				.call({
					method: "future.hr.goals.desk." + method,
					args: { name: frm.doc.name, [method === "ask" ? "question" : "answer"]: values.text },
					freeze: true,
				})
				.then(() => frm.reload_doc()),
		title,
		__("Send"),
	);
}

function show_trace(data) {
	const esc = frappe.utils.escape_html;
	const link = (doctype, name) =>
		`<a href="/app/${frappe.router.slug(doctype)}/${encodeURIComponent(name)}">${esc(name)}</a>`;
	const logs = data.logs
		.map(
			(r) =>
				`<tr><td>${link("Payment Approval Log", r.name)}</td><td>${esc(r.student_name || "")}</td>` +
				`<td>${r.lead_reference ? link("Lead", r.lead_reference) : ""}</td>` +
				`<td>${frappe.datetime.str_to_user(r.approved_on) || ""}</td></tr>`,
		)
		.join("");
	const invoices = data.invoices
		.map(
			(r) =>
				`<tr><td>${link("Sales Invoice", r.name)}${r.is_return ? ` (${__("Return")})` : ""}</td>` +
				`<td>${esc(r.customer_name || "")}</td><td>${frappe.datetime.str_to_user(r.posting_date)}</td>` +
				`<td class="text-right">${format_currency(r.grand_total)}</td></tr>`,
		)
		.join("");
	const table = (head, body) =>
		body
			? `<table class="table table-sm"><thead><tr>${head.map((h) => `<th>${__(h)}</th>`).join("")}</tr></thead><tbody>${body}</tbody></table>`
			: `<p class="text-muted">${__("None")}</p>`;
	const dialog = new frappe.ui.Dialog({
		title: __("Calculated from {0} admissions / {1} invoices", [data.logs.length, data.invoices.length]),
		size: "large",
		fields: [{ fieldtype: "HTML", fieldname: "body" }],
	});
	dialog.fields_dict.body.$wrapper.html(
		`<h6>${__("Approved admissions")}</h6>` +
			table(["Payment Approval Log", "Student", "Lead", "Approved On"], logs) +
			`<h6>${__("Sales Invoices")}</h6>` +
			table(["Invoice", "Customer", "Date", "Amount"], invoices),
	);
	dialog.show();
}
