"""Push delivery of PWA Notifications through the relay (Plan 5 R5-R7).

A PWA Notification's after_insert queues `deliver` once the transaction commits (R7), only when the
relay is configured and the recipient has a deliverable device; it never fails the insert, so a
decision, a request or an announcement is never blocked by push. `deliver` sends the fixed lock-screen
copy in the recipient's language (render.lock_screen, R6), with data carrying only opaque ids, and
deletes the devices the relay reports `unregistered` or `invalid` (R5), and only those: `failed`
never deletes a device. `reseal` (the relay cannot unseal the token with its current seal keys or
site id: a retired or lost key, a renamed site) keeps the device but clears its seal, so it is
skipped until the app's next register seals the token again; it counts as failed and never opens
the breaker.

Bounded retry (Plan 5 final review I3): a 429 or a 5xx is retried within the job, waiting the
relay's Retry-After (at most MAX_RETRY_WAIT s) or a short backoff, at most MAX_ATTEMPTS attempts and
RETRY_BUDGET s in all; a worker is never held for minutes. Any other failure, or the last retry's,
opens the relay breaker (relay.trip_breaker) and is logged once per window (relay.log_relay_error):
an announcement to 300 staff during an outage writes one Error Log, not 300. Push is best effort and
the inbox is the record.
"""

import hashlib
import re
import time
from functools import partial

import frappe
from frappe.translate import get_user_lang

from future.mobile.notifications import render
from future.mobile.push import relay as relay_client
from future.mobile.push.devices import DEVICE, deliverable_devices
from future.mobile.push.relay import MAX_TOKENS_PER_SEND, RelayError, user_tag

PWA = "PWA Notification"
DELIVER = "future.mobile.push.sender.deliver"
ROW_FIELDS = [
	"name",
	"to_user",
	"message",
	"hr_api_event",
	"reference_document_type",
	"reference_document_name",
]
DATA_VERSION = "1"
# The relay's limits (relay/app.py SendRequest): a data value is at most 200 characters, and a
# collapse key matches COLLAPSE_KEY_RE.
MAX_DATA_VALUE = 200
COLLAPSE_KEY_RE = re.compile(r"[A-Za-z0-9:_.\-]{1,64}")
PRUNED_STATUSES = ("unregistered", "invalid")
RESEAL_STATUS = "reseal"
DELIVERY_ERROR_TITLE = "Future Connect push delivery"
ENQUEUE_ERROR_TITLE = "Future Connect push not queued"
# Delivery jobs go to `default`: `short` is Frappe's own (and a retry may wait a few seconds).
DELIVER_QUEUE = "default"
MAX_ATTEMPTS = 3
MAX_RETRY_WAIT = 10  # seconds: a longer Retry-After is capped
RETRY_BACKOFF = (2, 4)  # seconds before attempts 2 and 3 when the relay gave no Retry-After
RETRY_BUDGET = 60  # seconds a job may spend from its first send to its last retry


def on_notification_insert(doc, method=None) -> None:
	"""doc_events hook (PWA Notification, after_insert): queue `deliver` after commit (R7).
	Never fails the insert: an error is logged once and the notification stays in the inbox."""
	try:
		_enqueue(doc)
	except (frappe.QueryDeadlockError, frappe.QueryTimeoutError):
		# MariaDB has already rolled back (or still holds) the whole transaction: carrying on would
		# commit half of it. Unreachable from the plain reads below, kept as mirror_alert does.
		raise
	except Exception:
		frappe.log_error(title=ENQUEUE_ERROR_TITLE, reference_doctype=PWA, reference_name=doc.name)


def _enqueue(doc) -> None:
	user = doc.get("to_user")
	if not user or not frappe.db.exists(DEVICE, {"user": user}):
		return
	if relay_client.get_relay() is None or not deliverable_devices(user):
		return
	# Our own after-commit callback rather than enqueue_after_commit=True: frappe's would raise a
	# Redis failure out of commit, turning a committed decision into an error response.
	frappe.db.after_commit.add(partial(_enqueue_now, str(doc.name)))  # names are autoincrement ints


def _enqueue_now(notification: str) -> None:
	"""Runs after the transaction commits (R7): queue `deliver`, logging (never raising) a failure."""
	try:
		frappe.enqueue(
			DELIVER,
			queue=DELIVER_QUEUE,
			enqueue_after_commit=False,
			job_id=f"hr_api_push_{notification}",
			deduplicate=True,
			notification=notification,
		)
	except Exception as e:
		frappe.logger("future.mobile").error(f"Push {notification} not queued: {type(e).__name__}")


def deliver(notification: str) -> dict:
	"""Send one notification to its recipient's deliverable devices: {"sent", "pruned", "failed"}.
	A relay failure (after bounded retries) opens the breaker, is logged at most once per window and
	counts every device not yet sent to as failed; while the breaker is open nothing is sent."""
	counts = {"sent": 0, "pruned": 0, "failed": 0}
	row = frappe.db.get_value(PWA, notification, ROW_FIELDS, as_dict=True)
	if not row or not row.to_user:  # deleted before the job ran
		return counts
	relay = relay_client.get_relay()
	if relay is None:
		return counts
	devices = deliverable_devices(row.to_user)
	if not devices:
		return counts

	text = render.lock_screen(row, get_user_lang(row.to_user))
	data = push_data(row, relay.site_id)
	key = collapse_key(data["event"], data["kind"], data["doc"])
	dead = []
	unsealed = []
	started = time.monotonic()
	for start in range(0, len(devices), MAX_TOKENS_PER_SEND):
		batch = devices[start : start + MAX_TOKENS_PER_SEND]
		try:
			statuses = _send(relay, [d.sealed_token for d in batch], text, data, key, started)
		except _BreakerOpen:
			frappe.logger("future.mobile").info(f"Push {row.name}: relay breaker open, not sent")
			counts["failed"] += len(devices) - start
			break
		except RelayError as e:  # its message names the route and status only
			relay_client.trip_breaker(e)
			relay_client.log_relay_error(DELIVERY_ERROR_TITLE, e, PWA, row.name)
			counts["failed"] += len(devices) - start
			break
		for device, status in zip(batch, statuses, strict=True):
			if status == "ok":
				counts["sent"] += 1
			elif status in PRUNED_STATUSES:
				dead.append(device)
			else:
				if status == RESEAL_STATUS:
					unsealed.append(device)
				counts["failed"] += 1
	counts["pruned"] = _prune(dead)
	_clear_seals(unsealed)
	frappe.logger("future.mobile").info(f"Push {row.name}: {counts}")
	return counts


class _BreakerOpen(Exception):
	pass


def _send(relay, tokens: list[str], text: dict, data: dict, key: str | None, started: float) -> list[str]:
	"""relay.send with bounded retries of a 429 or a 5xx; raises _BreakerOpen (nothing sent) or
	the last RelayError."""
	attempt = 1
	while True:
		if relay_client.breaker_open():
			raise _BreakerOpen
		try:
			return relay.send(tokens, text["title"], text["body"], data, key)
		except RelayError as e:
			if not e.retryable or attempt >= MAX_ATTEMPTS:
				raise
			wait = min(
				e.retry_after if e.retry_after is not None else RETRY_BACKOFF[attempt - 1], MAX_RETRY_WAIT
			)
			if time.monotonic() - started + wait > RETRY_BUDGET:
				raise
			time.sleep(wait)
			attempt += 1


def push_data(row: dict, site_id: str) -> dict[str, str]:
	"""The push's data (R6): opaque ids only, every value a string. `event` and `kind` are the
	inbox's (render.event_and_kind); `doc` is the request's name for a request event with a
	routable kind, else ""."""
	event, kind = render.event_and_kind(row)
	doc = ""
	# Only a request the app routes to carries its name (an announcement's document, an "other"
	# row's reference, never leave the site); never a truncated name, which would point elsewhere.
	if event in render.REQUEST_EVENTS and kind in render.COPY_KINDS:
		doc = str(row.get("reference_document_name") or "")
		if len(doc) > MAX_DATA_VALUE:
			doc = ""
	return {
		"v": DATA_VERSION,
		"site": site_id,
		"user": user_tag(site_id, row.get("to_user")),
		"nid": str(row.get("name")),
		"event": event,
		"kind": kind or "",
		"doc": doc,
	}


def collapse_key(event: str, kind: str, doc: str) -> str | None:
	"""f"{kind}:{doc}" for a request event (a newer push about the same request replaces the shown
	one), else None. A name the relay's pattern refuses (spaces, "/", too long) is hashed."""
	if event not in render.REQUEST_EVENTS or not kind or not doc:
		return None
	key = f"{kind}:{doc}"
	if COLLAPSE_KEY_RE.fullmatch(key):
		return key
	return f"{kind}:{hashlib.sha256(doc.encode()).hexdigest()[:40]}"


def _clear_seals(devices: list[dict]) -> None:
	"""Clear the seal (and token hash) of the devices the relay answered "reseal": the row stays,
	delivery skips it, and register seals the token again (it never reuses an empty seal). A device
	re-registered with a fresh seal while the send was in flight is left alone."""
	for device in devices:
		frappe.db.set_value(
			DEVICE,
			{"name": device.name, "sealed_token": device.sealed_token},
			{"sealed_token": None, "token_sha256": None},
			update_modified=False,
		)


def _prune(devices: list[dict]) -> int:
	"""Delete the devices the relay reported dead, unless re-registered with another FCM token
	while the send was in flight."""
	pruned = 0
	for device in devices:
		filters = {"name": device.name, "token_sha256": device.token_sha256}
		if frappe.db.exists(DEVICE, filters):
			frappe.db.delete(DEVICE, filters)
			pruned += 1
	return pruned
