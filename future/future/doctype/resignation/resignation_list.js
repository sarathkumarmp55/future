frappe.listview_settings["Resignation"] = {
	add_fields: ["status"],
	get_indicator(doc) {
		const colors = {
			Submitted: "blue",
			"Under Review": "blue",
			"Pending Approval": "orange",
			Approved: "green",
			"Notice Period": "green",
			"Exit Clearance": "purple",
			Relieved: "gray",
			Rejected: "red",
		};
		return [__(doc.status), colors[doc.status] || "gray", "status,=," + doc.status];
	},
};
