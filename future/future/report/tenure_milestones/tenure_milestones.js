frappe.query_reports["Tenure Milestones"] = {
	filters: [
		{ fieldname: "department", label: __("Department"), fieldtype: "Link", options: "Department" },
		{
			fieldname: "review_type",
			label: __("Review Type"),
			fieldtype: "Select",
			options: ["", "Probation", "Trainee", "Contract"],
		},
		{ fieldname: "only_flagged", label: __("Only Flagged"), fieldtype: "Check" },
	],
	formatter(value, row, column, data, default_formatter) {
		value = default_formatter(value, row, column, data);
		if (!data) return value;
		if (column.fieldname === "days_left" && data.days_left != null && data.days_left < 0) {
			value = `<span class="text-danger">${value}</span>`;
		}
		if (column.fieldname === "flags" && data.flags) {
			value = `<span class="indicator-pill red">${value}</span>`;
		}
		return value;
	},
};
