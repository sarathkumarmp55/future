from future.mobile.auth import ensure_session_index


def execute():
	"""Push deliverability reads a user's Active OAuth Bearer Tokens on every notification insert
	(Plan 5 final review I4): index (user, status). after_install/after_migrate call it too."""
	ensure_session_index()
