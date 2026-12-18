// Employee Access: "Switch to scope rules" and "Restore User Permissions" (future.hr.access.switch).
// Each counts first (dry run) and applies only after HR confirms. Calls are POST (frappe.call's default).
// Travel & Reimbursement: "Apply Travel Defaults" (future.hr.travel.defaults), at the end of this file.

frappe.ui.form.on("Future HR Settings", {
	refresh(frm) {
		if (frm.is_dirty() || !frappe.user.has_role(["HR Manager", "System Manager"])) return;
		frm.add_custom_button(__("Apply Travel Defaults"), () => preview_travel_defaults(frm));
		const group = __("Employee Access");
		if (frm.doc.employee_access_enabled) {
			frm.add_custom_button(
				__("Switch to scope rules"),
				() =>
					run_access_switch(frm, "switch_to_scope", (counts) => {
						const ungoverned = (counts.ungoverned_employee_doctypes || []).map(
							(row) => row.doctype
						);
						let question = __(
							"Remove {0} Employee User Permissions of {1} restricted users, stop ERPNext making them again, and give the Employee role the rights the rules rely on?",
							[counts.user_permissions, counts.users]
						);
						if (ungoverned.length) {
							question +=
								"<br><br>" +
								__(
									"Restricted users can still read every record of these Employee-linked doctypes (add a rule row to narrow them): {0}",
									[frappe.utils.escape_html(ungoverned.join(", "))]
								);
						}
						return question;
					}),
				group
			);
		}
		frm.add_custom_button(
			__("Restore User Permissions"),
			() =>
				run_access_switch(frm, "restore", (counts) =>
					__(
						"Make {0} Employee User Permissions again for {1} users and revert the rights Switch to scope rules gave the Employee role?",
						[counts.user_permissions, counts.users]
					)
				),
			group
		);
	},
});

function run_access_switch(frm, method, question) {
	const path = `future.hr.access.switch.${method}`;
	frappe.call({ method: path, args: { dry_run: 1 } }).then(({ message: counts }) => {
		// the switch still seeds the role rights and sets the scope flag; Restore still reverts them and
		// clears the flag
		const flag_only = method === "restore" && frm.doc.employee_access_scope_active;
		if (method === "restore" && !flag_only && !counts.users && !counts.user_permissions) {
			frappe.msgprint(__("Nothing to change."));
			return;
		}
		frappe.confirm(question(counts), () =>
			frappe
				.call({ method: path, args: { dry_run: 0 }, freeze: true })
				.then(({ message: done }) => {
					frappe.show_alert({
						message: __("{0} users, {1} User Permissions", [done.users, done.user_permissions]),
						indicator: "green",
					});
					frm.reload_doc();
				})
		);
	});
}

// Travel & Reimbursement: "Apply Travel Defaults" shows a dry run of the travel policy's defaults
// (future.hr.travel.defaults) and applies them only when HR confirms.
const TRAVEL_DEFAULTS_METHOD = "future.hr.travel.defaults.apply_travel_defaults";

function preview_travel_defaults(frm) {
	const title = __("Apply Travel Defaults");
	frappe.call({ method: TRAVEL_DEFAULTS_METHOD, args: { dry_run: 1 }, freeze: true }).then(({ message }) => {
		if (!message.changes.length) {
			frappe.msgprint({
				title,
				message: [
					__("Nothing to change: every travel default is already set."),
					...(message.kept || []).map((k) => `${k.name}: ${k.label} (${k.status})`),
					...message.notes,
				]
					.map((line) => `<p>${frappe.utils.escape_html(line)}</p>`)
					.join(""),
			});
			return;
		}
		const dialog = new frappe.ui.Dialog({
			title,
			size: "large",
			fields: [{ fieldtype: "HTML", fieldname: "preview" }],
			primary_action_label: __("Apply"),
			primary_action() {
				const button = dialog.get_primary_btn();
				if (button.prop("disabled")) return;
				button.prop("disabled", true); // one apply at a time
				frappe.call({
					method: TRAVEL_DEFAULTS_METHOD,
					args: { dry_run: 0 },
					freeze: true,
					callback({ message: applied }) {
						dialog.hide();
						frappe.show_alert({
							message: __("{0} travel defaults applied", [applied.changes.length]),
							indicator: "green",
						});
						frm.reload_doc();
					},
					always() {
						button.prop("disabled", false);
					},
				});
			},
		});
		dialog.fields_dict.preview.$wrapper.html(travel_preview_html(message));
		dialog.show();
	});
}

function travel_preview_html({ changes, kept, notes }) {
	const esc = (value) => frappe.utils.escape_html(value == null || value === "" ? "" : String(value));
	const rows = changes
		.map(
			(c) => `<tr>
				<td>${esc(c.name)}</td>
				<td>${esc(c.label)}</td>
				<td class="text-muted">${c.action === "set" ? esc(c.old) || __("(blank)") : ""}</td>
				<td>${esc(c.new)}</td>
			</tr>`
		)
		.join("");
	const kept_rows = (kept || [])
		.map(
			(k) => `<tr>
				<td>${esc(k.name)}</td>
				<td>${esc(k.label)}</td>
				<td>${esc(k.value) || __("(blank)")}</td>
				<td class="text-muted">${esc(k.status)}</td>
			</tr>`
		)
		.join("");
	const note_html = notes.map((n) => `<p class="text-warning">${esc(n)}</p>`).join("");
	return `
		<p>${__("Dry run: nothing has changed yet. Only missing values are filled; values HR has set are kept.")}</p>
		${note_html}
		<table class="table table-sm">
			<thead><tr>
				<th>${__("Record")}</th><th>${__("Table / Field")}</th>
				<th>${__("Now")}</th><th>${__("Will be")}</th>
			</tr></thead>
			<tbody>${rows}${kept_rows}</tbody>
		</table>`;
}
