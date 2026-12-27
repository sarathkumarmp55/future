// Employee list: "Import approval matrix" (HR Manager / System Manager). Upload HR's sheet, see what
// would change (dry run), then apply. Server: future.hr.approval_matrix.import_matrix.
(() => {
	const settings = (frappe.listview_settings["Employee"] = frappe.listview_settings["Employee"] || {});
	const previous = settings.onload;
	const METHOD = "future.hr.approval_matrix.import_matrix";

	const esc = (v) => frappe.utils.escape_html(String(v ?? ""));
	const LABELS = {
		custom_hod: __("HOD"),
		reports_to: __("Reporting Manager"),
		custom_approval_level_1: __("Level 1"),
		custom_approval_level_2: __("Level 2"),
		custom_approval_level_3: __("Level 3"),
		custom_approval_level_4: __("Level 4"),
		custom_division: __("Division"),
		custom_function: __("Function"),
		custom_programme: __("Programme"),
	};

	function report(r, applied) {
		const lines = [];
		if (applied) {
			lines.push(`<p><b>${__("Updated")}:</b> ${r.applied.length}</p>`);
			if (r.failed.length) {
				lines.push(`<p><b>${__("Could not update")}:</b></p><ul>${r.failed
					.map((f) => `<li>${esc(f.employee)}: ${esc(f.error)}</li>`)
					.join("")}</ul>`);
			}
		} else {
			lines.push(`<p><b>${__("Employees to update")}:</b> ${r.to_change}</p>`);
		}
		if (r.skipped_not_found.length) {
			lines.push(`<p><b>${__("Not in the system (skipped)")}:</b> ${esc(r.skipped_not_found.join(", "))}</p>`);
		}
		const masters = Object.entries(r.new_masters || {});
		if (masters.length) {
			lines.push(`<p><b>${__("New values to add")}:</b></p><ul>${masters
				.map(([dt, vals]) => `<li>${esc(__(dt))}: ${esc(vals.join(", "))}</li>`)
				.join("")}</ul>`);
		}
		if (r.problems.length) {
			lines.push(`<p><b>${__("Left out")}:</b></p><ul>${r.problems.map((p) => `<li>${esc(p)}</li>`).join("")}</ul>`);
		}
		if (!applied && r.changes.length) {
			const rows = r.changes
				.slice(0, 200)
				.map(
					(c) =>
						`<tr><td>${esc(c.employee)}<br><span class="text-muted">${esc(c.name)}</span></td><td>${Object.entries(c.set)
							.map(([f, [o, n]]) => `${esc(LABELS[f] || f)}: ${esc(o || "–")} → <b>${esc(n || "–")}</b>`)
							.join("<br>")}</td></tr>`
				)
				.join("");
			lines.push(`<table class="table table-bordered table-sm"><tbody>${rows}</tbody></table>`);
			if (r.changes.length > 200) lines.push(`<p class="text-muted">${__("First 200 shown.")}</p>`);
		}
		return lines.join("");
	}

	function run(file_url) {
		frappe.call({ method: METHOD, args: { file_url, apply: 0 }, freeze: true }).then(({ message: r }) => {
			const d = new frappe.ui.Dialog({
				title: __("Approval matrix: check"),
				size: "extra-large",
				fields: [{ fieldtype: "HTML", fieldname: "out", options: report(r, false) }],
				primary_action_label: r.to_change ? __("Apply {0} updates", [r.to_change]) : __("Close"),
				primary_action() {
					if (!r.to_change) return d.hide();
					d.hide();
					frappe
						.call({ method: METHOD, args: { file_url, apply: 1 }, freeze: true, freeze_message: __("Updating employees...") })
						.then(({ message: done }) => {
							frappe.msgprint({ title: __("Approval matrix: done"), message: report(done, true), wide: true });
						});
				},
			});
			d.show();
		});
	}

	settings.onload = function (listview) {
		if (previous) previous.apply(this, arguments);
		if (!frappe.user.has_role(["HR Manager", "System Manager"])) return;
		listview.page.add_menu_item(__("Import approval matrix (HOD, levels)"), () => {
			new frappe.ui.FileUploader({
				restrictions: { allowed_file_types: [".xlsx"] },
				make_attachments_public: false,
				on_success: (file) => run(file.file_url),
			});
		});
	};
})();
