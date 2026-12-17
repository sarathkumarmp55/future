frappe.ui.form.on("Goal Assignment", {
	refresh(frm) {
		if (frm.is_new()) return;
		frm.add_custom_button(__("Add New Members"), () =>
			frm.call("add_new_members").then((r) => {
				const count = (r.message || []).length;
				frappe.show_alert({
					message: count
						? __("{0} goal(s) created", [count])
						: __("Everyone in scope already has this goal"),
					indicator: count ? "green" : "blue",
				});
				frm.reload_doc();
			})
		);
	},
});
