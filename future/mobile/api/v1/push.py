"""Push registration for the Future Connect app (Plan 5 R8, R9).

register binds an install (device_id) to the session user and to the OAuth session it signed in
with; unregister removes the session user's own row. The FCM token never reaches the database or
a log: the relay seals it and only its sealed form and sha256 are stored.
"""

import re
import time

import frappe
from frappe import _
from frappe.utils import add_to_date, now_datetime

from future.mobile.auth import get_oauth_client_id
from future.mobile.push import relay as relay_client
from future.mobile.push.devices import (
	DEVICE,
	MAX_DEVICES_PER_USER,
	TOKEN,
	bearer_token,
	delete_devices,
	sha256_hex,
)
from future.mobile.push.relay import RelayError

DEVICE_ID_RE = re.compile(r"[0-9a-f]{32}")
PLATFORMS = ("ios", "android")
MAX_TOKEN_LENGTH = 4096
MAX_APP_VERSION_LENGTH = 32
RELAY_ERROR_TITLE = "Future Connect push relay"
# Seals per user per hour (the relay's own seal limit is per site: one user must not spend it).
SEAL_BUDGET = 10
SEAL_BUDGET_WINDOW = 3600
# A stored seal older than this is not reused: the next register seals the token again, under the
# relay's current seal key. The app registers at least daily, so the relay can drop a retired seal
# key this long (plus a margin) after a new one became current (relay README, "Rotate the seal key").
SEAL_MAX_AGE_DAYS = 7


@frappe.whitelist(methods=["POST"])
def register(*, device_id: str, platform: str, token: str, app_version: str = "") -> dict:
	"""{"registered": bool}: false when push is not configured or the relay failed (logged)."""
	_check_device_id(device_id)
	if platform not in PLATFORMS:
		frappe.throw(_("Unsupported platform."))
	if not isinstance(token, str) or not 1 <= len(token) <= MAX_TOKEN_LENGTH:
		frappe.throw(_("Invalid notification token."))
	app_version = (app_version or "").strip()[:MAX_APP_VERSION_LENGTH]

	user = frappe.session.user
	# Holds the bearer row's lock until the request ends, across the seal call (bounded by SEAL_TIMEOUT).
	session_hash = _lock_session(user)

	relay = relay_client.get_relay()  # looked up on the module so tests patch one place
	if relay is None:
		return {"registered": False}
	token_sha256 = sha256_hex(token)
	sealed = _reusable_seal(device_id, token_sha256)
	sealed_at = None
	# While the relay breaker is open (a recent relay failure) nothing is sealed: false, quietly.
	if not sealed and not relay_client.breaker_open() and _within_seal_budget(user):
		sealed = _seal(relay, token)
		sealed_at = now_datetime()
	# From here on no frame of this request holds the raw FCM token (a traceback with locals, an
	# Error Log or Sentry, cannot show it).
	del token
	if not sealed:
		return {"registered": False}

	values = {
		"user": user,
		"platform": platform,
		"sealed_token": sealed,
		"token_sha256": token_sha256,
		"session_hash": session_hash,
		"app_version": app_version,
		"last_seen": now_datetime(),
	}
	if sealed_at:  # a reused seal keeps its age
		values["sealed_at"] = sealed_at
	_upsert(device_id, values)
	# The same FCM token under another device_id is a reinstall: one row per token.
	frappe.db.delete(DEVICE, {"token_sha256": token_sha256, "name": ("!=", device_id)})
	others = frappe.get_all(
		DEVICE,
		filters={"user": user, "name": ("!=", device_id)},
		order_by="last_seen desc, modified desc",
		pluck="name",
	)
	delete_devices(others[MAX_DEVICES_PER_USER - 1 :])
	return {"registered": True}


@frappe.whitelist(methods=["POST"])
def unregister(device_id: str) -> dict:
	"""{"unregistered": bool}: deletes the session user's row for this install, nobody else's."""
	_check_device_id(device_id)
	user = frappe.session.user
	if not frappe.db.exists(DEVICE, {"name": device_id, "user": user}):
		return {"unregistered": False}
	frappe.db.delete(DEVICE, {"name": device_id, "user": user})
	return {"unregistered": True}


def _check_device_id(device_id) -> None:
	if not isinstance(device_id, str) or not DEVICE_ID_RE.fullmatch(device_id):
		frappe.throw(_("Invalid device."))


def _lock_session(user: str) -> str:
	"""sha256 of the request's Bearer token, after locking its OAuth Bearer Token row (SELECT ...
	FOR UPDATE): an Active "Future Connect" session of `user`, or PermissionError. A cookie, API
	key or other client's session never becomes deliverable. The lock (token row, then device row:
	the order revoke_superseded_token takes) makes a concurrent refresh either wait for this
	register and carry its device, or revoke the session first, so this register fails."""
	access_token = bearer_token()
	client = get_oauth_client_id()
	if not (
		access_token
		and client
		and frappe.db.get_value(
			TOKEN,
			{"name": access_token, "status": "Active", "user": user, "client": client},
			"name",
			for_update=True,
		)
	):
		frappe.throw(
			_("Sign in from the Future Connect app to receive notifications."), frappe.PermissionError
		)
	return sha256_hex(access_token)


def _within_seal_budget(user: str) -> bool:
	"""At most SEAL_BUDGET seals per user per clock hour; beyond it register answers false, without
	calling the relay or logging (the app registers again on its next resume)."""
	window = int(time.time()) // SEAL_BUDGET_WINDOW
	key = frappe.cache.make_key(f"hr_api:push_seal_budget:{user}:{window}")
	count = frappe.cache.incr(key)
	if count == 1:
		frappe.cache.expire(key, SEAL_BUDGET_WINDOW)
	return count <= SEAL_BUDGET


def _seal(relay, token: str) -> str | None:
	"""The relay's sealed form of the FCM token, or None when the relay failed: the breaker opens
	(unless rate limited) and the failure is logged at most once per window."""
	try:
		return relay.seal(token)
	except RelayError as e:
		relay_client.trip_breaker(e)
		relay_client.log_relay_error(RELAY_ERROR_TITLE, e, DEVICE)
		return None


def _reusable_seal(device_id: str, token_sha256: str) -> str | None:
	"""The install's stored sealed token when the FCM token is unchanged and the seal is younger than
	SEAL_MAX_AGE_DAYS: the app registers on every resume, and re-sealing each time would spend the
	relay's seal rate limit for nothing. None (seal again) when the relay asked for a new seal (the
	sender cleared it on "reseal") or the seal is old or undated, so a retired or lost relay seal key
	never leaves an active install undeliverable for good."""
	row = frappe.db.get_value(DEVICE, device_id, ["token_sha256", "sealed_token", "sealed_at"], as_dict=True)
	if not row or row.token_sha256 != token_sha256 or not row.sealed_token or not row.sealed_at:
		return None
	if row.sealed_at <= add_to_date(now_datetime(), days=-SEAL_MAX_AGE_DAYS):
		return None
	return row.sealed_token


def _upsert(device_id: str, values: dict) -> None:
	"""One row per device_id; registering moves it to the current user (R9)."""
	if frappe.db.get_value(DEVICE, device_id, "name", for_update=True):
		frappe.db.set_value(DEVICE, device_id, values)
		return
	try:
		frappe.get_doc({"doctype": DEVICE, "device_id": device_id, **values}).insert(ignore_permissions=True)
	except frappe.DuplicateEntryError:  # a concurrent register of the same install won the insert
		frappe.db.set_value(DEVICE, device_id, values)
