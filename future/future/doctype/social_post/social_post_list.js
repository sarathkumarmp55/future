frappe.listview_settings["Social Post"] = {
	add_fields: ["status"],
	get_indicator(doc) {
		const colors = { Pending: "orange", Approved: "green", Rejected: "red" };
		return [__(doc.status), colors[doc.status] || "gray", "status,=," + doc.status];
	},
	onload(listview) {
		// Moderators open on the posts awaiting a decision, unless they chose a filter themselves.
		if (!listview.filter_area.get().length && !frappe.route_options) {
			listview.filter_area.add([["Social Post", "status", "=", "Pending"]]);
		}
	},
};
