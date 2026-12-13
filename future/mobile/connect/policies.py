"""HR policies for Future Connect: the published list, acknowledgement and the pending names."""

import builtins

import frappe
from frappe import _
from frappe.utils import now_datetime

from future.mobile.connect.context import connect_api, current_employee
from future.mobile.connect.gate import clear_pending_cache, pending_policies


@connect_api(methods=["GET"])
def list_policies() -> builtins.list[dict]:
	"""Published policies, each flagged acknowledged for the current version."""
	user = frappe.session.user
	rows = frappe.get_all(
		"HR Policy",
		filters={"published": 1},
		fields=["name", "title", "category", "summary", "policy_file as file_url", "version", "mandatory"],
		order_by="title asc",
		ignore_permissions=True,
	)
	done = {
		(a.policy, a.version)
		for a in frappe.get_all(
			"Policy Acknowledgement", filters={"user": user}, fields=["policy", "version"], ignore_permissions=True
		)
	}
	for row in rows:
		row["mandatory"] = bool(row["mandatory"])
		row["acknowledged"] = (row["name"], row["version"]) in done
	return rows


@connect_api(methods=["GET"])
def pending() -> builtins.list[str]:
	return [*pending_policies()]


@connect_api(methods=["POST"])
def acknowledge(policy: str, app_version: str = "") -> dict:
	"""Record the acknowledgement of the policy's current version; the server sets who and when."""
	employee = current_employee()
	user = frappe.session.user
	row = frappe.db.get_value("HR Policy", policy, ["version", "published"], as_dict=True)
	if not row or not row.published:
		frappe.throw(_("Policy not found."), frappe.DoesNotExistError)
	if not frappe.db.exists("Policy Acknowledgement", {"policy": policy, "version": row.version, "user": user}):
		ack = frappe.get_doc(
			{
				"doctype": "Policy Acknowledgement",
				"policy": policy,
				"version": row.version,
				"employee": employee.name,
				"user": user,
				"acknowledged_on": now_datetime(),
				"app_version": (app_version or "")[:140],
			}
		)
		try:
			ack.insert(ignore_permissions=True)
		except (frappe.DuplicateEntryError, frappe.UniqueValidationError):
			# a concurrent acknowledgement of the same version: already done
			frappe.clear_messages()
	clear_pending_cache()
	return {"pending": len(pending_policies())}


# the endpoint is policies.list; the module-level name is bound last so the builtin stays usable above
list = list_policies
