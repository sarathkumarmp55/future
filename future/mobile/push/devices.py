"""HR App Device rows bound to the OAuth session they registered with (Plan 5 R9).

`session_hash` is sha256 of the OAuth access token. Frappe names an OAuth Bearer Token row by its
access token (autoname field:access_token) and reads it by that name for every Bearer request, so
sha256(row.name) of an Active "Future Connect" row identifies a live session without storing the
token. A refresh inserts a new row and future.mobile.auth.revoke_superseded_token revokes the old one;
it calls carry_session (under its row lock) so the binding follows the session.

Only devices whose session is Active are deliverable; prune_devices (daily) deletes the rest, so a
signed-out, revoked or idle-expired session never gets a push, even if its unregister never arrived.
"""

import hashlib

import frappe

from future.mobile.auth import get_oauth_client_id

DEVICE = "HR App Device"
TOKEN = "OAuth Bearer Token"
MAX_DEVICES_PER_USER = 10
DELIVERY_FIELDS = ["name", "device_id", "user", "platform", "sealed_token", "token_sha256"]
_DELETE_BATCH = 500


def sha256_hex(value: str) -> str:
	return hashlib.sha256(value.encode()).hexdigest()


def bearer_token() -> str | None:
	"""The request's OAuth Bearer token, or None (cookie session, API key, no request)."""
	request = getattr(frappe.local, "request", None)
	if request is None:
		return None
	parts = (request.headers.get("Authorization") or "").split()
	if len(parts) != 2 or parts[0].lower() != "bearer":
		return None
	return parts[1]


def current_session_hash() -> str | None:
	"""sha256 of the request's Bearer token; None for cookie or API-key auth."""
	token = bearer_token()
	return sha256_hex(token) if token else None


def active_session_hashes(user: str | None = None) -> set[str]:
	"""sha256 of every Active "Future Connect" access token (of `user`, when given)."""
	client = get_oauth_client_id()
	if not client:
		return set()
	filters = {"status": "Active", "client": client}
	if user:
		filters["user"] = user
	return {sha256_hex(name) for name in frappe.get_all(TOKEN, filters=filters, pluck="name")}


def carry_session(old_access_tokens: list[str], new_access_token: str) -> None:
	"""Move the devices bound to the superseded tokens onto the refreshed one. Called by
	revoke_superseded_token inside its SELECT ... FOR UPDATE, so two refreshes cannot both carry."""
	if not old_access_tokens:
		return
	device = frappe.qb.DocType(DEVICE)
	try:
		(
			frappe.qb.update(device)
			.set(device.session_hash, sha256_hex(new_access_token))
			.where(device.session_hash.isin([sha256_hex(t) for t in old_access_tokens]))
			.run()
		)
	except frappe.db.ProgrammingError as e:
		# Code deployed before migrate created the table: never fail a refresh over push.
		if not frappe.db.is_table_missing(e):
			raise


def deliverable_devices(user: str) -> list[dict]:
	"""The user's devices whose session is an Active "Future Connect" token and that hold a seal
	(the sender clears it when the relay answers "reseal"); none for a disabled user (a leaver's
	session stays Active until its idle expiry)."""
	if not frappe.db.get_value("User", user, "enabled"):
		return []
	hashes = active_session_hashes(user)
	if not hashes:
		return []
	return frappe.get_all(
		DEVICE,
		filters={"user": user, "session_hash": ("in", sorted(hashes)), "sealed_token": ("is", "set")},
		fields=DELIVERY_FIELDS,
		order_by="last_seen desc",
	)


def delete_devices(names: list[str]) -> None:
	for start in range(0, len(names), _DELETE_BATCH):
		frappe.db.delete(DEVICE, {"name": ("in", names[start : start + _DELETE_BATCH])})


def prune_devices() -> int:
	"""Delete every device whose session is not an Active "Future Connect" token; return the count.
	Runs daily (hooks.scheduler_events)."""
	active = active_session_hashes()
	rows = frappe.get_all(DEVICE, fields=["name", "session_hash"])
	stale = [row.name for row in rows if row.session_hash not in active]
	delete_devices(stale)
	frappe.logger("future.mobile").info(f"Pruned {len(stale)} push device(s) without an active session")
	return len(stale)


def delete_user_devices(doc, method=None) -> None:
	"""User on_trash: their devices go with them (and do not block the delete as links)."""
	try:
		frappe.db.delete(DEVICE, {"user": doc.name})
	except frappe.db.ProgrammingError as e:
		if not frappe.db.is_table_missing(e):
			raise
