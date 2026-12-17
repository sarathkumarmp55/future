frappe.query_reports["My Team"] = {
	filters: [
		{
			fieldname: "status",
			label: __("Status"),
			fieldtype: "Select",
			options: ["", "Active", "Inactive", "Suspended", "Left"],
			default: "Active",
		},
		{ fieldname: "department", label: __("Department"), fieldtype: "Link", options: "Department" },
	],
	formatter(value, row, column, data, default_formatter) {
		value = default_formatter(value, row, column, data);
		if (data && column.fieldname === "employee" && data.employee) {
			const id = frappe.utils.escape_html(data.employee);
			value = `<a href="/app/attendance?employee=${encodeURIComponent(data.employee)}">${id}</a>`;
		}
		return value;
	},
};
