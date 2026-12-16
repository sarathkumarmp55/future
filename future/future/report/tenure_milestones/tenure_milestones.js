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
	onload(report) {
		report.page.wrapper.off("click.tenure").on("click.tenure", ".tenure-start", function () {
			const { employee, type } = this.dataset;
			frappe.confirm(__("Start the {0} review for {1}?", [__(type), employee]), () => {
				frappe
					.call({
						method: "future.hr.tenure.flow.start_review",
						args: { employee, review_type: type },
						freeze: true,
					})
					.then(() => report.refresh());
			});
		});
	},
	formatter(value, row, column, data, default_formatter) {
		value = default_formatter(value, row, column, data);
		if (!data) return value;
		if (column.fieldname === "days_left" && data.days_left != null && data.days_left < 0) {
			value = `<span class="text-danger">${value}</span>`;
		}
		if (column.fieldname === "flags" && data.flags) {
			value = `<span class="indicator-pill red">${value}</span>`;
		}
		if (column.fieldname === "review_status" && !data.review && frappe.boot.tenure_enabled && frappe.user.has_role("HR Manager")) {
			const esc = frappe.utils.escape_html;
			value += ` <a class="tenure-start" href="#" onclick="return false" data-employee="${esc(
				data.employee,
			)}" data-type="${esc(data.review_type)}">${__("Start review")}</a>`;
		}
		return value;
	},
};
