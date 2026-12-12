"""Install-time setup.

Frappe marks an app's patches as already run when the app is installed (they are meant for
upgrading existing data), so the data steps below are called here too: a site that installs
Future on top of existing leads and workspaces gets them done straight away."""

import frappe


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
	frappe.db.commit()


def after_migrate():
	# Workspaces are synced on every migrate; drop links to DocTypes/Reports/Pages that do not exist
	# (e.g. "Timetable Generator" left behind by an app that was removed).
	from future.lead_stages import ensure_status_options
	from future.patches.lead_board_and_categories import copy_lead_categories
	from future.patches.remove_broken_workspace_links import execute
	from future.setup import education_home

	execute()
	education_home.ensure()
	ensure_status_options()
	ensure_single_defaults("Lead Settings", ("bulk_assign_background_after",))
	copy_lead_categories()
	ensure_roles()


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
