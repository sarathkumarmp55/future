// Future Connect Settings: "Apply Policy Defaults" shows a dry run of the leave policy defaults
// (future.mobile.connect.leave_policy) and applies them only when HR confirms.

const POLICY_METHOD = "future.mobile.connect.leave_policy.apply_policy_defaults";

frappe.ui.form.on("Future Connect Settings", {
	refresh(frm) {
		if (!frappe.user.has_role(["HR Manager", "System Manager"])) return;
		frm.add_custom_button(__("Apply Policy Defaults"), () => preview_policy_defaults(frm));
	},
});

function preview_policy_defaults(frm) {
	frappe.call({ method: POLICY_METHOD, args: { dry_run: 1 }, freeze: true }).then(({ message }) => {
		if (!message.changes.length) {
			frappe.msgprint({
				title: __("Apply Policy Defaults"),
				message: [
					__("Nothing to change: every policy default is already set."),
					...(message.kept || []).map((k) => `${k.name}: ${k.label} (${k.status})`),
					...message.notes,
				]
					.map((line) => `<p>${frappe.utils.escape_html(line)}</p>`)
					.join(""),
			});
			return;
		}
		const dialog = new frappe.ui.Dialog({
			title: __("Apply Policy Defaults"),
			size: "large",
			fields: [{ fieldtype: "HTML", fieldname: "preview" }],
			primary_action_label: __("Apply"),
			primary_action() {
				const button = dialog.get_primary_btn();
				if (button.prop("disabled")) return;
				button.prop("disabled", true); // one apply at a time
				frappe.call({
					method: POLICY_METHOD,
					args: { dry_run: 0 },
					freeze: true,
					callback({ message: applied }) {
						dialog.hide();
						frappe.show_alert({
							message: __("{0} policy defaults applied", [applied.changes.length]),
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
		dialog.fields_dict.preview.$wrapper.html(preview_html(message));
		dialog.show();
	});
}

function preview_html({ changes, kept, notes }) {
	const esc = (value) => frappe.utils.escape_html(value == null || value === "" ? "" : String(value));
	const rows = changes
		.map(
			(c) => `<tr>
				<td>${esc(c.name)}</td>
				<td>${esc(c.label)}</td>
				<td class="text-muted">${c.action === "create" ? "" : esc(c.old) || __("(blank)")}</td>
				<td>${c.action === "create" ? __("Created") : esc(c.new)}</td>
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
		<p>${__("Dry run: nothing has changed yet. Only blank rules are filled; values HR has set are kept.")}</p>
		${note_html}
		<table class="table table-sm">
			<thead><tr>
				<th>${__("Leave Type / Setting")}</th><th>${__("Rule")}</th>
				<th>${__("Now")}</th><th>${__("Will be")}</th>
			</tr></thead>
			<tbody>${rows}${kept_rows}</tbody>
		</table>`;
}
