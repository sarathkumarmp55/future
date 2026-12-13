import frappe

from future.mobile.auth import get_oauth_client_id


def execute():
	"""The password grant never shows the authorization page, so the client must not skip it."""
	client_id = get_oauth_client_id()
	if client_id:
		frappe.db.set_value("OAuth Client", client_id, "skip_authorization", 0)
