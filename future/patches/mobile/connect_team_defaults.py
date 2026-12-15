import frappe

DEFAULTS = {"team_hr_sees_all": 1, "notify_applicant_on_next_level": 1, "team_leave_lookahead_days": 7}


def execute():
	"""Singles keep no value for a field added after the site's settings were first saved, so the
	My Team defaults are written where nothing is stored yet."""
	stored = frappe.db.get_singles_dict("Future Connect Settings")
	for field, value in DEFAULTS.items():
		if stored.get(field) is None:
			frappe.db.set_single_value("Future Connect Settings", field, value)
