"""Install-time setup.

Frappe marks an app's patches as already run when the app is installed (they are meant for
upgrading existing data), so the data steps below are called here too: a site that installs
Future on top of existing leads and workspaces gets them done straight away."""

import frappe

CONNECT_SETTINGS_FIELDS = (
	# approval chain (connect.chain): level names, who is told of final decisions, RM-only switch (off)
	"chain_level_1_label",
	"chain_level_2_label",
	"chain_level_3_label",
	"chain_level_4_label",
	"chain_reporting_manager_label",
	"chain_inform_role",
	"cl_leave_type",
	"sl_leave_type",
	"el_leave_type",
	"dot_leave_type",
	"comp_off_leave_type",
	"cl_days_per_month",
	"sl_days_per_month",
	"el_min_days",
	"el_max_days",
	"dot_max_per_month",
	"dot_allowed_gender",
	"regularisation_max_per_month",
	"require_regularisation_reason",
	"comp_off_valid_days",
	"joiner_cutoff_day",
	"policy_gate",
	"post_moderation",
	"post_image_hint",
	"post_image_max_mb",
	"instagram_url",
	"facebook_url",
	"linkedin_url",
	"youtube_url",
	"website_url",
	"hr_contact_name",
	"hr_contact_phone",
	"hr_contact_email",
	"it_contact_name",
	"it_contact_phone",
	"it_contact_email",
	"support_email",
)


def after_install():
	from future.patches import (
		backfill_lead_assignment,
		copy_lead_source_to_utm_source,
		course_category_master,
		lead_board_and_categories,
		remove_broken_workspace_links,
		unblock_future_module_for_sales_users,
	)

	for patch in (
		copy_lead_source_to_utm_source,
		backfill_lead_assignment,
		unblock_future_module_for_sales_users,
		remove_broken_workspace_links,
		course_category_master,
		lead_board_and_categories,
	):
		patch.execute()
	ensure_roles()
	from future.hr.appointment import ensure_setup as appointment_setup

	appointment_setup()
	frappe.db.commit()


def after_migrate():
	# Workspaces are synced on every migrate; drop links to DocTypes/Reports/Pages that do not exist
	# (e.g. "Timetable Generator" left behind by an app that was removed).
	from future.lead_stages import ensure_status_options
	from future.patches.lead_board_and_categories import copy_lead_categories
	from future.patches.remove_broken_workspace_links import execute
	from future.setup import cockpit_dashboards, education_home, sidebar_items

	execute()
	education_home.ensure()
	cockpit_dashboards.ensure()
	sidebar_items.hide_unused_items()
	ensure_status_options()
	ensure_single_defaults(
		"Lead Settings",
		(
			"bulk_assign_background_after",
			"discount_approver_roles",
			"converted_lead_roles",
			"converted_lead_statuses",
		),
	)
	ensure_single_defaults("Future Connect Settings", CONNECT_SETTINGS_FIELDS)
	# Travel policy: the switch (off) and its numbers; the tables only through Apply Travel Defaults.
	from future.hr.travel.policy import SETTINGS as TRAVEL_SETTINGS
	from future.hr.travel.policy import SETTINGS_FIELDS as TRAVEL_SETTINGS_FIELDS

	ensure_single_defaults(TRAVEL_SETTINGS, TRAVEL_SETTINGS_FIELDS)
	copy_lead_categories()
	ensure_roles()
	# Performance & MRF: settings defaults, the two roles, Work Locations from employees, TAT rules.
	from future.hr.performance.policy import after_migrate as performance_after_migrate

	performance_after_migrate()
	# Employee Access: the settings tables and field lists, only while empty (no permissions seeded here).
	from future.hr.access.settings import ensure_default_rules
	from future.hr.access.settings import seed_defaults as seed_employee_access

	seed_employee_access()
	ensure_default_rules()
	# Lead "Created By": customizations sync after patches, so the patch can find no column on the
	# migrate that adds it; fill blanks here too (cheap, only touches empty values).
	from future.patches.lead_created_by_backfill import execute as backfill_lead_created_by

	backfill_lead_created_by()
	# Appointment Letter: Employee Ref. No./date fields and the settings' defaults.
	from future.hr.appointment import ensure_setup as appointment_setup

	appointment_setup()


def ensure_single_defaults(doctype, fieldnames):
	"""Store the default of new settings fields never saved, so they take effect without opening the
	form (an unsaved Single field reads as 0). Only the named fields: storing every default could
	switch on features a site deliberately left off."""
	stored = set(frappe.db.sql_list("select field from tabSingles where doctype = %s", doctype))
	for df in frappe.get_meta(doctype).fields:
		if df.fieldname in fieldnames and df.default not in (None, "") and df.fieldname not in stored:
			frappe.db.set_single_value(doctype, df.fieldname, df.default)


def ensure_roles():
	"""Roles the app's permission rules refer to (future.permissions.visibility, future.hr.salary_privacy)."""
	for role in ("Lead Uploader", "Lead Full Access"):
		if not frappe.db.exists("Role", role):
			frappe.get_doc({"doctype": "Role", "role_name": role, "desk_access": 1}).insert(ignore_permissions=True)
	from future.hr.salary_privacy import ensure_setup

	ensure_setup()
