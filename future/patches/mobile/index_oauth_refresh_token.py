from future.mobile.auth import ensure_refresh_token_index


def execute():
	"""Refresh-token lookups (revoke_superseded_token) scan the table without an index.

	Kept for sites that ran it; after_install/after_migrate call the same function.
	"""
	ensure_refresh_token_index()
