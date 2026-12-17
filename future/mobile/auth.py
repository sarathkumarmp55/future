"""OAuth2 support for the Future Connect mobile app.

The app signs in with future.mobile.api.v1.auth.login, which issues an OAuth Bearer Token of the OAuth
Client provisioned here (Frappe 15.125 removed the OAuth2 password grant the app used before), and
refreshes and revokes it with Frappe's standard OAuth2 endpoints. Frappe leaves the previous OAuth Bearer Token Active after a refresh,
so `revoke_superseded_token` (an `after_insert` doc_event) revokes it: the old access
token and the old refresh token both stop working once a refresh succeeds.
"""

import frappe
from frappe import _
from frappe.oauth import get_url_delimiter
from frappe.utils import add_to_date, now_datetime

CLIENT_APP_NAME = "Future Connect"
DEFAULT_REDIRECT_URI = "in.edfuture.hr://oauth"
ESS_REDIRECT_URI = "in.edfuture.ess://oauth"
# The only redirects the apps use (Future Connect, Future ESS); both sign in through the one client.
MOBILE_REDIRECT_URIS = (DEFAULT_REDIRECT_URI, ESS_REDIRECT_URI)
# The scheme of the app this API was ported from: removed from the client, as nothing uses it here
# and a registered custom scheme another app could claim is a code-interception risk.
LEGACY_REDIRECT_URIS = ("com.crenya.hr://oauth",)


def get_oauth_client_id() -> str | None:
	"""Return the client_id (== OAuth Client name) of the mobile app's client, if provisioned."""
	return frappe.db.get_value("OAuth Client", {"app_name": CLIENT_APP_NAME}, "name")


def social_login_enabled(excluding: str | None = None) -> bool:
	"""Whether the site has an enabled Social Login Key (other than [excluding])."""
	filters = {"enable_social_login": 1}
	if excluding:
		filters["name"] = ("!=", excluding)
	return bool(frappe.db.exists("Social Login Key", filters))


def ensure_oauth_client() -> str:
	"""Create the mobile app's OAuth Client if missing, and bring it to the authorization-code
	setup the app's social sign-in needs; return its client_id. Idempotent: an up-to-date client
	is not saved, so its `modified` stays.

	The app opens Frappe's authorize page in a system browser and receives the code at
	DEFAULT_REDIRECT_URI (Future Connect) or ESS_REDIRECT_URI (Future ESS). `skip_authorization` hides the consent page (the app is first-party),
	but only while the site has an enabled Social Login Key: the custom-scheme redirect could be
	claimed by another app on the device (RFC 8252 section 8.6), so without social login the
	consent page stays. sync_consent_skip keeps it in line when keys change.
	"""
	wanted = {
		"scopes": "all",
		"default_redirect_uri": DEFAULT_REDIRECT_URI,
		"grant_type": "Authorization Code",
		"response_type": "Code",
		"skip_authorization": int(social_login_enabled()),
	}
	client_id = get_oauth_client_id()
	if not client_id:
		client = frappe.get_doc(
			{
				"doctype": "OAuth Client",
				"app_name": CLIENT_APP_NAME,
				"redirect_uris": get_url_delimiter().join(MOBILE_REDIRECT_URIS),
				**wanted,
			}
		).insert(ignore_permissions=True)
		frappe.logger("future.mobile").info(f"Created OAuth Client {client.name} for {CLIENT_APP_NAME}")
		return client.name

	client = frappe.get_doc("OAuth Client", client_id)
	changed = False
	for field, value in wanted.items():
		if client.get(field) != value:
			client.set(field, value)
			changed = True
	# Frappe's OAuth validator splits redirect_uris on get_url_delimiter() (a space), so the
	# field is space-joined. Any whitespace is read as a separator, which also normalises a
	# newline-joined value an earlier hr_api wrote. Other URIs an admin added are kept.
	uris = [uri for uri in (client.redirect_uris or "").split() if uri not in LEGACY_REDIRECT_URIS]
	for mobile_uri in MOBILE_REDIRECT_URIS:
		if mobile_uri not in uris:
			uris.append(mobile_uri)
	redirect_uris = get_url_delimiter().join(uris)
	if client.redirect_uris != redirect_uris:
		client.redirect_uris = redirect_uris
		changed = True
	if changed:
		client.save(ignore_permissions=True)
	return client_id


def sync_consent_skip(doc=None, method=None) -> None:
	"""Social Login Key on_update / on_trash: the mobile client skips the consent page only while
	some key is enabled. A key being trashed still exists, so it is left out of the count.
	Leaves a missing client alone (ensure_oauth_client creates it at install/migrate)."""
	client_id = get_oauth_client_id()
	if not client_id:
		return
	excluding = doc.name if doc is not None and method == "on_trash" else None
	wanted = int(social_login_enabled(excluding=excluding))
	client = frappe.get_doc("OAuth Client", client_id)
	if client.skip_authorization != wanted:
		client.skip_authorization = wanted
		client.save(ignore_permissions=True)


def ensure_refresh_token_index() -> None:
	"""Index OAuth Bearer Token.refresh_token (used by `revoke_superseded_token`). Idempotent.

	Runs from `after_install` and `after_migrate`, not only as a patch: a fresh install marks
	every patch as done without running it, and a schema sync may drop an index that no
	`search_index` field backs. `after_migrate` runs after the schema sync, so it re-adds it.
	`add_index` checks `has_index` first and commits (the ALTER is DDL).
	"""
	frappe.db.add_index("OAuth Bearer Token", ["refresh_token"])


def ensure_session_index() -> None:
	"""Index OAuth Bearer Token (user, status). Idempotent (`add_index` checks first).

	Push deliverability (future.mobile.push.devices.active_session_hashes) reads a user's Active tokens
	for every notification inserted, inside the transaction that made it: unindexed, that is a
	scan of a table that grows with every refresh. Runs from after_install and after_migrate, like
	ensure_refresh_token_index, and from a patch."""
	frappe.db.add_index("OAuth Bearer Token", ["user", "status"])


# Mobile tokens revoked by a refresh or a sign-out are kept about this long (for audit), then
# deleted in batches of this size. The age is counted from the row's `modified`; see
# purge_revoked_mobile_tokens for idle-expired rows, which go sooner.
PURGE_AFTER_DAYS = 30
PURGE_BATCH = 1000


def purge_revoked_mobile_tokens(days: int = PURGE_AFTER_DAYS) -> int:
	"""Delete the mobile app's Revoked (or Expired) OAuth Bearer Tokens whose `modified` is more
	than `days` days ago, in batches; return the count. Runs daily (hooks.scheduler_events).

	For a token revoked by a refresh or a sign-out (a document save), `modified` is the revocation,
	so it is kept `days` days after it. expire_idle_mobile_tokens revokes with a raw update that
	leaves `modified` alone, and it only revokes rows created more than 30 days ago: such a row is
	usually purged at the next run after it was revoked, not 30 days later. Accepted: a revoked row
	is never usable again, and its audit value is in its creation and user, not its revocation date.

	- Only "Future Connect" rows; other clients' tokens are never touched. Never an Active row.
	- A Revoked row can never be used again: Frappe refreshes only an Active row's refresh token
	  and accepts only an Active access token, so deleting it changes no outcome. A replayed old
	  refresh token is refused by Frappe either way, before revoke_superseded_token runs.
	- Push devices bound to such a session are already undeliverable (and pruned daily)."""
	token = frappe.qb.DocType("OAuth Bearer Token")
	client = frappe.qb.DocType("OAuth Client")
	mobile_clients = frappe.qb.from_(client).select(client.name).where(client.app_name == CLIENT_APP_NAME)
	cutoff = add_to_date(now_datetime(), days=-days)
	total = 0
	while True:
		names = (
			frappe.qb.from_(token)
			.select(token.name)
			.where(token.status.isin(["Revoked", "Expired"]))
			.where(token.modified < cutoff)
			.where(token.client.isin(mobile_clients))
			.limit(PURGE_BATCH)
			.run(pluck=True)
		)
		if not names:
			break
		frappe.qb.from_(token).delete().where(token.name.isin(names)).where(token.status != "Active").run()
		total += len(names)
		if not frappe.flags.in_test:
			# Scheduler job: one commit per batch keeps transactions short on a busy table.
			# one batch at a time: short transactions on a busy table
			frappe.db.commit()  # nosemgrep
		if len(names) < PURGE_BATCH:
			break
	frappe.logger("future.mobile").info(
		f"Deleted {total} revoked {CLIENT_APP_NAME} token(s) older than {days} days"
	)
	return total


def expire_idle_mobile_tokens(days: int = 30) -> int:
	"""Revoke the mobile app's Active tokens created more than `days` days ago; return the count.

	Frappe never expires refresh tokens. Every refresh inserts a new row and revokes the old
	one, so a row's creation is the session's last refresh: an old Active row belongs to a
	device that has been idle (or lost) that long. Only rows of the "Future Connect"
	client are touched. Runs daily (hooks.scheduler_events); needs the site scheduler.
	"""
	token = frappe.qb.DocType("OAuth Bearer Token")
	client = frappe.qb.DocType("OAuth Client")
	mobile_clients = frappe.qb.from_(client).select(client.name).where(client.app_name == CLIENT_APP_NAME)
	cutoff = add_to_date(now_datetime(), days=-days)

	idle = (
		frappe.qb.from_(token)
		.select(token.name)
		.where(token.status == "Active")
		.where(token.creation < cutoff)
		.where(token.client.isin(mobile_clients))
		.run(pluck=True)
	)
	if idle:
		(
			frappe.qb.update(token)
			.set(token.status, "Revoked")
			.where(token.name.isin(idle))
			.where(token.status == "Active")
			.run()
		)
	frappe.logger("future.mobile").info(
		f"Revoked {len(idle)} idle {CLIENT_APP_NAME} token(s) older than {days} days"
	)
	return len(idle)


def revoke_superseded_token(doc, method=None) -> None:
	"""Revoke the token of ours that a refresh grant just replaced.

	Runs on `after_insert` of OAuth Bearer Token. During a token request Frappe's
	`frappe.form_dict` holds the POSTed form, so a refresh grant names the superseded
	row by its refresh_token.

	- Gated on the superseded row's client, not the new token's: Frappe does not bind a
	  refresh token to its client, so presenting our refresh token with another client_id
	  must still rotate it. Other clients' rows are never touched.
	- Race-safe: the superseded row is re-read with SELECT ... FOR UPDATE, so of two
	  concurrent refreshes with the same token the second blocks, then sees the row
	  already Revoked and fails with AuthenticationError; its new token is rolled back
	  with the request.

	- Push devices bound to the superseded access token (HR App Device.session_hash) are
	  re-bound to the new one (future.mobile.push.devices.carry_session) while the lock is held.

	Errors propagate on purpose: failing the refresh is safer than issuing a new token
	while the old one stays valid.
	"""
	if frappe.form_dict.get("grant_type") != "refresh_token":
		return
	old_refresh_token = frappe.form_dict.get("refresh_token")
	if not old_refresh_token:
		return

	# refresh_token may be unindexed (e.g. mid-migrate), so locate the row first, then lock it
	# by primary key. (A locking scan would lock every row, deadlocking concurrent refreshes.)
	names = frappe.get_all(
		"OAuth Bearer Token",
		filters={
			"refresh_token": old_refresh_token,
			"name": ("!=", doc.name),
			"client": get_oauth_client_id(),
		},
		pluck="name",
	)
	if not names:
		return
	superseded = frappe.db.get_values(
		"OAuth Bearer Token",
		{"name": ("in", names)},
		["name", "status"],
		as_dict=True,
		for_update=True,
	)

	active = [row.name for row in superseded if row.status == "Active"]
	if not active:
		frappe.throw(
			_("This session was refreshed elsewhere. Please sign in again."),
			frappe.AuthenticationError,
		)
	frappe.db.set_value("OAuth Bearer Token", {"name": ("in", active)}, "status", "Revoked")
	# Push devices bound to the superseded session follow it (Plan 5 R9), under the same lock.
	from future.mobile.push.devices import carry_session

	carry_session(active, doc.name)
