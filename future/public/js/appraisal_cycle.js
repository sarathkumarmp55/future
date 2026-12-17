// Performance: "Create Scorecards" makes one Performance Appraisal per appraisee whose designation has a
// scorecard template (future.hr.performance.desk.create_scorecards), in the background: the result shows
// when it is done. Safe to press again. Shown only while Performance is on (frappe.boot.performance_enabled).
frappe.ui.form.on("Appraisal Cycle", {
	refresh(frm) {
		if (!frappe.boot.performance_enabled || frm.is_new() || frm.doc.status === "Completed") return;
		if (!frappe.user.has_role(["HR Manager", "HR User"]) && frappe.session.user !== "Administrator") return;
		frm.add_custom_button(__("Create Scorecards"), () => {
			frappe
				.call({
					method: "future.hr.performance.desk.create_scorecards",
					args: { cycle: frm.doc.name },
				})
				.then(() => frm.reload_doc());
		});
	},
});
