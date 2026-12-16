// Performance: "Create Scorecards" makes one Performance Appraisal per appraisee whose designation has a
// scorecard template (future.hr.performance.desk.create_scorecards). Safe to press again.
frappe.ui.form.on("Appraisal Cycle", {
	refresh(frm) {
		if (frm.is_new() || frm.doc.status === "Completed") return;
		if (!frappe.user.has_role(["HR Manager", "HR User"]) && frappe.session.user !== "Administrator") return;
		frm.add_custom_button(__("Create Scorecards"), () => {
			frappe
				.call({
					method: "future.hr.performance.desk.create_scorecards",
					args: { cycle: frm.doc.name },
					freeze: true,
				})
				.then(() => frm.reload_doc());
		});
	},
});
