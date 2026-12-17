// Employee Access: "Switch to scope rules" and "Restore User Permissions" (future.hr.access.switch).
// Each counts first (dry run) and applies only after HR confirms. Calls are POST (frappe.call's default).

frappe.ui.form.on("Future HR Settings", {
	refresh(frm) {
		if (frm.is_dirty() || !frappe.user.has_role(["HR Manager", "System Manager"])) return;
		const group = __("Employee Access");
		if (frm.doc.employee_access_enabled) {
			frm.add_custom_button(
				__("Switch to scope rules"),
				() =>
					run_access_switch(frm, "switch_to_scope", (counts) =>
						__(
							"Remove {0} self User Permissions of {1} restricted users, stop ERPNext making them again, and give the Employee role the rights the rules rely on?",
							[counts.user_permissions, counts.users]
						)
					),
				group
			);
		}
		frm.add_custom_button(
			__("Restore User Permissions"),
			() =>
				run_access_switch(frm, "restore", (counts) =>
					__(
						"Make {0} self User Permissions again for {1} restricted users? The Employee role's seeded rights are kept.",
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
		// the switch still seeds the role rights and sets the scope flag; Restore still clears the flag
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
