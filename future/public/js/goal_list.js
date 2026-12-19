// Mirrors future.hr.goals.scoring.rag: change both together (the cases are pinned in
// future/hr/goals/tests/test_scoring.py test_rag_cases_mirrored_in_list_view).
// Goals: Green / Amber / Red colour in the list, worked out on the server (future.hr.goals.scoring.rag).
frappe.listview_settings["Goal"] = Object.assign(frappe.listview_settings["Goal"] || {}, {
	add_fields: ["status", "progress", "start_date", "end_date", "custom_target_value", "custom_result"],
	get_indicator(doc) {
		if (!frappe.boot.goals_enabled) return undefined;
		const closed = ["Completed", "Archived", "Closed"].includes(doc.status);
		if (closed || doc.custom_result) {
			return doc.custom_result === "Not Achieved"
				? [__("Red"), "red", "custom_result,=,Not Achieved"]
				: [__("Green"), "green", "status,=," + doc.status];
		}
		if (!doc.end_date || !(doc.custom_target_value > 0)) return [__("Green"), "green", "status,=," + doc.status];
		const today = frappe.datetime.get_today();
		if (doc.end_date < today) return [__("Red"), "red", "status,=," + doc.status];
		const days = frappe.datetime.get_diff(doc.end_date, doc.start_date || today) + 1;
		if (days <= 0) return [__("Green"), "green", "status,=," + doc.status];
		const gone = frappe.datetime.get_diff(today, doc.start_date || today);
		const expected = Math.min(Math.max((gone / days) * 100, 0), 100);
		const gap = expected - (doc.progress || 0);
		const gapLimit = frappe.boot.goal_amber_gap ?? 20;
		if (gap <= 0) return [__("Green"), "green", "status,=," + doc.status];
		return gap <= gapLimit
			? [__("Amber"), "orange", "status,=," + doc.status]
			: [__("Red"), "red", "status,=," + doc.status];
	},
});
