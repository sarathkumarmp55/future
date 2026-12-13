"""Client for the Future Connect push relay (Plan 5 R2-R5; the relay is ~/crenya-push-relay).

Every request is signed with the site's HMAC key: headers X-Crenya-Site, X-Crenya-Timestamp (unix
seconds, canonical decimal) and X-Crenya-Signature "v1=<hex>" over
f"{ts}\\n{METHOD}\\n{path}\\n{sha256hex(body)}". The relay refuses a query string on signed routes, so
none is ever sent, and the signed path is exactly the request path.

Any failure (network, timeout, 401, 413, 422, 429 with Retry-After, 5xx, a malformed reply) raises
RelayError. Its message names the route and the status only: never a token, title, body or key.
Business code catches it and logs it; push is best effort (R5).

Guards against a flood (Plan 5 final review I3), both in the site's Redis cache:
- a circuit breaker: after a relay failure other than a rate limit, sends and seals are skipped for
  BREAKER_SECONDS (counted as failed; register answers registered: false);
- at most one Error Log per ERROR_LOG_WINDOW per error title and class; the rest go to
  frappe.logger("future.mobile").
"""

import hashlib
import hmac
import json
import re
import time
from urllib.parse import urlsplit

import frappe
import requests

STATUSES = frozenset({"ok", "unregistered", "invalid", "failed", "reseal"})
MAX_TOKENS_PER_SEND = 100  # the relay's limit per /v1/send
# The relay gives /v1/send up to 25 s (its deadline) before answering; a shorter read timeout would
# fail a send that is still in progress.
SEND_READ_TIMEOUT = 30.0
# register waits on /v1/seal inside the app's request: fail fast (connect, read).
SEAL_TIMEOUT = (3.0, 5.0)
SETTINGS = "HR App Settings"
KEY_RE = re.compile(r"[0-9a-fA-F]{64}")
BREAKER_SECONDS = 60
ERROR_LOG_WINDOW = 600
_BREAKER_KEY = "hr_api:push_relay_down"
_ERROR_LOG_KEY = "hr_api:push_error_logged"


class RelayError(Exception):
	"""The relay could not be reached or refused the request. Carries no secret.

	`status` is the HTTP status (None: unreachable or a malformed reply); `retry_after` the
	relay's Retry-After in seconds, when it sent a numeric one."""

	def __init__(self, message: str, status: int | None = None, retry_after: int | None = None):
		super().__init__(message)
		self.status = status
		self.retry_after = retry_after

	@property
	def rate_limited(self) -> bool:
		return self.status == 429

	@property
	def retryable(self) -> bool:
		"""A rate limit or a server error: worth another attempt shortly. A network failure is
		not (a black-holed relay costs a connect timeout per attempt): the breaker handles it."""
		return self.status is not None and (self.status == 429 or self.status >= 500)

	@property
	def kind(self) -> str:
		"""The error's class, for one Error Log per window per class."""
		if self.status is None:
			return "unreachable"
		return f"http_{self.status}"


def sign(key_hex: str, timestamp: int, method: str, path: str, body: bytes) -> str:
	message = f"{timestamp}\n{method.upper()}\n{path}\n{hashlib.sha256(body).hexdigest()}".encode()
	return "v1=" + hmac.new(bytes.fromhex(key_hex), message, hashlib.sha256).hexdigest()


LOCAL_RELAY_HOSTS = ("127.0.0.1", "localhost")


def relay_url_allowed(url: str) -> bool:
	"""HTTPS anywhere; plain HTTP only to this machine in developer mode (a local relay). Shared by
	HR App Settings and RelayClient, so no caller can send tokens in cleartext."""
	try:
		parts = urlsplit(url)
		host = parts.hostname
		_ = parts.port  # raises ValueError for a malformed port
	except ValueError:
		return False
	if not host or parts.query or parts.fragment or parts.username or parts.password:
		return False
	if "%" in parts.path:  # a percent-encoded prefix would be signed differently from what the relay sees
		return False
	if parts.scheme == "https":
		return True
	return parts.scheme == "http" and host in LOCAL_RELAY_HOSTS and bool(frappe.conf.developer_mode)


class RelayClient:
	def __init__(self, url: str, site_id: str, key_hex: str, timeout: float = 10.0):
		parts = urlsplit(url.strip())
		if not relay_url_allowed(url.strip()):
			raise ValueError("invalid relay URL")
		if not KEY_RE.fullmatch(key_hex or ""):
			raise ValueError("invalid relay key")  # never include the key
		self._origin = f"{parts.scheme}://{parts.netloc}"
		self._prefix = parts.path.rstrip("/")  # a relay mounted under a path prefix
		self.site_id = site_id
		self._key_hex = key_hex
		self.timeout = timeout

	def __repr__(self) -> str:  # never show the key
		return f"RelayClient({self._origin}{self._prefix!s}, site={self.site_id!r})"

	def seal(self, token: str) -> str:
		reply = self._post("/v1/seal", {"token": token}, SEAL_TIMEOUT)
		sealed = reply.get("sealed")
		if not isinstance(sealed, str) or not sealed.startswith("s1."):
			raise RelayError("relay /v1/seal: malformed reply")
		return sealed

	def send(
		self,
		tokens: list[str],
		title: str,
		body: str,
		data: dict[str, str],
		collapse_key: str | None,
	) -> list[str]:
		"""One status per sealed token, in order: ok | unregistered | invalid | failed | reseal."""
		results: list[str] = []
		for start in range(0, len(tokens), MAX_TOKENS_PER_SEND):
			batch = tokens[start : start + MAX_TOKENS_PER_SEND]
			reply = self._post(
				"/v1/send",
				{"tokens": batch, "title": title, "body": body, "data": data, "collapse_key": collapse_key},
				(self.timeout, max(self.timeout, SEND_READ_TIMEOUT)),
			)
			statuses = reply.get("results")
			if (
				not isinstance(statuses, list)
				or len(statuses) != len(batch)
				or not all(isinstance(s, str) and s in STATUSES for s in statuses)
			):
				raise RelayError("relay /v1/send: malformed reply")
			results.extend(statuses)
		return results

	def _post(self, route: str, payload: dict, timeout: tuple[float, float]) -> dict:
		path = self._prefix + route
		body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
		timestamp = int(time.time())
		headers = {
			"Content-Type": "application/json",
			"X-Crenya-Site": self.site_id,
			"X-Crenya-Timestamp": str(timestamp),
			"X-Crenya-Signature": sign(self._key_hex, timestamp, "POST", path, body),
		}
		failure = None
		try:
			response = requests.post(
				self._origin + path,
				data=body,
				headers=headers,
				timeout=timeout,
				allow_redirects=False,  # a redirect would drop or replay the signed request elsewhere
			)
		except Exception as e:  # any failure, not only RequestException: push is best effort
			failure = type(e).__name__
		# The body holds the raw FCM token on /v1/seal: no frame keeps it once it has been sent, so a
		# traceback with locals (Error Log, Sentry) cannot show it. The RelayError is raised outside
		# the except block: no chained exception carries requests' own frames either.
		del body
		if failure:
			raise RelayError(f"relay {route}: {failure}")
		status = response.status_code
		retry_after = _retry_after(response.headers.get("Retry-After"))
		if status == 429:
			raise RelayError(
				f"relay {route}: rate limited, Retry-After {retry_after if retry_after is not None else '?'}",
				status,
				retry_after,
			)
		if status != 200:
			raise RelayError(f"relay {route}: HTTP {status}", status, retry_after)
		try:
			reply = response.json()
		except ValueError:
			raise RelayError(f"relay {route}: malformed reply") from None
		if not isinstance(reply, dict):
			raise RelayError(f"relay {route}: malformed reply")
		return reply


def _retry_after(value: str | None) -> int | None:
	"""A Retry-After in seconds (the relay sends whole seconds); None when absent or not numeric."""
	value = (value or "").strip()
	if value.isdigit() and len(value) <= 6:
		return int(value)
	return None


def _cache_key(key: str) -> str:
	return frappe.cache.make_key(key)  # namespaced by site


def breaker_open() -> bool:
	"""True while the relay is presumed down: skip the call. A cache failure reads as closed."""
	try:
		# Keys are per site (_cache_key → frappe.cache.make_key); raw get/set gives SET NX EX.
		return bool(frappe.cache.get(_cache_key(_BREAKER_KEY)))  # nosemgrep
	except Exception:
		return False


def trip_breaker(error: RelayError) -> None:
	"""Open the breaker for BREAKER_SECONDS after a relay failure. A rate limit does not open it:
	it clears within seconds, and the sender already waits for its Retry-After."""
	if error.rate_limited:
		return
	try:
		frappe.cache.set(_cache_key(_BREAKER_KEY), 1, ex=BREAKER_SECONDS)  # nosemgrep
	except Exception:
		pass


def log_relay_error(
	title: str, error: RelayError, reference_doctype: str | None = None, reference_name: str | None = None
) -> bool:
	"""One Error Log per ERROR_LOG_WINDOW per title and error class (True when this call wrote it);
	every other occurrence goes to frappe.logger("future.mobile"). The message names route and status only."""
	try:
		first = frappe.cache.set(  # nosemgrep
			_cache_key(f"{_ERROR_LOG_KEY}:{title}:{error.kind}"), 1, nx=True, ex=ERROR_LOG_WINDOW
		)
	except Exception:
		first = True  # no cache: logging every one is better than none
	if first:
		frappe.log_error(
			title=title,
			message=str(error),
			reference_doctype=reference_doctype,
			reference_name=reference_name,
		)
		return True
	frappe.logger("future.mobile").warning(f"{title}: {error}")
	return False


def reset_relay_guards() -> None:
	"""Close the breaker and reopen every Error Log window (after fixing the relay, or in tests):
	bench --site <site> execute future.mobile.push.relay.reset_relay_guards"""
	frappe.cache.delete(_cache_key(_BREAKER_KEY))
	for key in frappe.cache.scan_iter(_cache_key(f"{_ERROR_LOG_KEY}:*")):
		frappe.cache.delete(key)


def push_configured() -> bool:
	"""All three relay settings are set (R8). Reads the cached settings doc: no query once warm."""
	settings = frappe.get_cached_doc(SETTINGS)
	return bool(
		(settings.get("push_relay_url") or "").strip()
		and (settings.get("push_site_id") or "").strip()
		and settings.get("push_site_key")  # the stored mask ("****") when a key is saved
	)


def push_site_id() -> str | None:
	return (frappe.get_cached_doc(SETTINGS).get("push_site_id") or "").strip() or None


def user_tag(site_id: str, user: str) -> str:
	"""The opaque user id a push's data and bootstrap.push carry (R6, R11)."""
	return hashlib.sha256(f"{site_id}|{user}".encode()).hexdigest()[:16]


def get_relay() -> RelayClient | None:
	"""The configured relay client, or None when push is not configured (R8)."""
	if not push_configured():
		return None
	settings = frappe.get_cached_doc(SETTINGS)
	# A key frappe cannot decrypt (a site restored with another encryption_key) makes decrypt call
	# frappe.throw, which adds "Encryption key is invalid!" to message_log before
	# raise_exception=False swallows it: that message would ride on the successful response of
	# every approval, register or enqueue. Drop it; push is simply off until the key is set again.
	messages = getattr(frappe.local, "message_log", None)
	logged = len(messages) if messages is not None else 0
	try:
		key = settings.get_password("push_site_key", raise_exception=False)
	finally:
		if messages is not None:
			del messages[logged:]
	if not key:
		return None
	try:
		return RelayClient(settings.push_relay_url.strip(), settings.push_site_id.strip(), key.strip())
	except ValueError:  # settings validation prevents this; never break a request over it
		return None
