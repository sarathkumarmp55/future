"""Plan 5 Task 7: HR App Device registry bound to the OAuth session, the relay client, push.register /
push.unregister, session carry on refresh, daily prune and bootstrap's push block."""

import hashlib
import json
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import frappe
import requests
from frappe.tests import IntegrationTestCase
from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request

from future.mobile.api.v1 import bootstrap, push
from future.mobile.auth import ensure_oauth_client
from future.mobile.push import relay as relay_module
from future.mobile.push.devices import (
	DEVICE,
	active_session_hashes,
	current_session_hash,
	deliverable_devices,
	prune_devices,
)
from future.mobile.push.relay import RelayClient, RelayError, get_relay, reset_relay_guards, sign
from future.mobile.tests.fake_relay import FakeRelay
from future.mobile.tests.seed import EMPLOYEE_USER, MANAGER_USER, run
from future.mobile.tests.test_approvals import _ensure_user
from future.mobile.tests.test_auth import _other_client

SETTINGS = "HR App Settings"
TOKEN = "OAuth Bearer Token"
KEY = "ab" * 32
DEVICE_A = "a" * 32
DEVICE_B = "b" * 32
RELAY_ERROR_TITLE = "Future Connect push relay"
# A raw FCM token whose variable names in these tests never contain "token" or "key" (frappe's
# traceback redacts locals by those names, which would hide a leak).
RAW_FCM = "fcm-raw-5e1f0c2a9d7b4436"
TEMP_USER = "push.temp@alnoor.test"


def _sha(value: str) -> str:
	return hashlib.sha256(value.encode()).hexdigest()


def _device_id(i: int) -> str:
	return f"{i:032x}"


@contextmanager
def _request(headers: dict | None = None, form: dict | None = None):
	"""frappe.local.request for the code under test, restored afterwards."""
	had = hasattr(frappe.local, "request")
	old = getattr(frappe.local, "request", None)
	builder = EnvironBuilder(
		path="/api/method/frappe.integrations.oauth2.get_token",
		base_url="https://hr-test.local",
		method="POST",
		headers=headers or {},
		data=form,
	)
	frappe.local.request = Request(builder.get_environ())
	try:
		yield frappe.local.request
	finally:
		if had:
			frappe.local.request = old
		else:
			del frappe.local.request


def _bearer(access_token: str):
	return _request({"Authorization": f"Bearer {access_token}"})


def _set_push(url=None, site_id=None, key=None):
	doc = frappe.get_single(SETTINGS)
	doc.push_relay_url, doc.push_site_id, doc.push_site_key = url, site_id, key
	doc.save()
	return doc


class TestPushDevices(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		run()
		cls.client_id = ensure_oauth_client()

	def setUp(self):
		frappe.set_user("Administrator")
		frappe.form_dict.clear()
		self.lang = frappe.local.lang
		frappe.db.delete(DEVICE)
		frappe.cache.delete_keys("hr_api:push_seal_budget:")
		reset_relay_guards()
		self.fatma_token = self._token(EMPLOYEE_USER)
		self.salim_token = self._token(MANAGER_USER)

	def tearDown(self):
		frappe.local.lang = self.lang
		frappe.form_dict.clear()
		frappe.set_user("Administrator")
		_set_push()  # also refreshes the cached settings doc, which a rollback would not
		frappe.db.delete(DEVICE)
		frappe.cache.delete_keys("hr_api:push_seal_budget:")
		reset_relay_guards()

	def _token(self, user: str, client: str | None = None):
		return frappe.get_doc(
			{
				"doctype": TOKEN,
				"client": client or self.client_id,
				"user": user,
				"scopes": "all",
				"access_token": frappe.generate_hash(length=30),
				"refresh_token": frappe.generate_hash(length=30),
				"expires_in": 3600,
			}
		).insert(ignore_permissions=True)

	def _register(self, user, token_doc, device_id=DEVICE_A, fcm="tok-1", platform="ios", **kwargs):
		frappe.set_user(user)
		with _bearer(token_doc.access_token):
			return push.register(device_id=device_id, platform=platform, token=fcm, **kwargs)

	def _rows(self):
		return frappe.get_all(DEVICE, fields=["*"], order_by="creation")

	# --- relay client

	def test_sign_vector(self):
		self.assertEqual(
			sign("00" * 32, 1760000000, "POST", "/v1/send", b'{"tokens":[]}'),
			"v1=7ca1bdcdb1a784a9f4480738f11b3fd0d31e271b01fe876b50b6a7e4ef061e34",
		)

	def test_relay_client_signs_requests(self):
		client = RelayClient("https://relay.example/prefix/", "site-a", KEY)
		response = MagicMock(status_code=200)
		response.json.return_value = {"sealed": "s1.k1.abc"}
		with (
			patch("future.mobile.push.relay.requests.post", return_value=response) as post,
			patch("future.mobile.push.relay.time.time", return_value=1760000000.7),
		):
			self.assertEqual(client.seal("tok-1"), "s1.k1.abc")
		url = post.call_args.args[0]
		kwargs = post.call_args.kwargs
		self.assertEqual(url, "https://relay.example/prefix/v1/seal")
		self.assertEqual(json.loads(kwargs["data"]), {"token": "tok-1"})
		headers = kwargs["headers"]
		self.assertEqual(headers["X-Crenya-Site"], "site-a")
		self.assertEqual(headers["X-Crenya-Timestamp"], "1760000000")
		self.assertEqual(
			headers["X-Crenya-Signature"], sign(KEY, 1760000000, "POST", "/prefix/v1/seal", kwargs["data"])
		)
		self.assertFalse(kwargs["allow_redirects"])
		self.assertNotIn(KEY, repr(client))

		response.json.return_value = {"results": ["ok", "unregistered"]}
		with patch("future.mobile.push.relay.requests.post", return_value=response) as post:
			statuses = client.send(["s1", "s2"], "T", "B", {"v": "1"}, "leave:HR-LAP-1")
		self.assertEqual(statuses, ["ok", "unregistered"])
		self.assertEqual(
			json.loads(post.call_args.kwargs["data"]),
			{
				"tokens": ["s1", "s2"],
				"title": "T",
				"body": "B",
				"data": {"v": "1"},
				"collapse_key": "leave:HR-LAP-1",
			},
		)
		self.assertEqual(post.call_args.args[0], "https://relay.example/prefix/v1/send")

	def test_relay_client_errors(self):
		client = RelayClient("https://relay.example", "site-a", KEY)
		cases = [
			(MagicMock(status_code=429, headers={"Retry-After": "12"}), "Retry-After 12"),
			(MagicMock(status_code=503, headers={}), "HTTP 503"),
			(MagicMock(status_code=401, headers={}), "HTTP 401"),
			(MagicMock(status_code=422, headers={}), "HTTP 422"),
		]
		for response, message in cases:
			with patch("future.mobile.push.relay.requests.post", return_value=response):
				with self.assertRaisesRegex(RelayError, message):
					client.seal("tok-secret")
		bad_json = MagicMock(status_code=200)
		bad_json.json.side_effect = ValueError("x")
		short = MagicMock(status_code=200)
		short.json.return_value = {"results": ["ok"]}
		unknown = MagicMock(status_code=200)
		unknown.json.return_value = {"results": ["ok", "maybe"]}
		for response in (bad_json, short, unknown):
			with patch("future.mobile.push.relay.requests.post", return_value=response):
				with self.assertRaisesRegex(RelayError, "malformed"):
					client.send(["s1", "s2"], "T", "B", {}, None)
		with patch(
			"future.mobile.push.relay.requests.post", side_effect=requests.ConnectTimeout("tok-secret")
		):
			with self.assertRaises(RelayError) as ctx:
				client.seal("tok-secret")
		self.assertNotIn("tok-secret", str(ctx.exception))
		for url in ("ftp://relay.example", "https://relay.example/?a=1", "relay.example"):
			with self.assertRaises(ValueError):
				RelayClient(url, "site-a", KEY)
		# The client enforces the settings' HTTPS rule itself, for any caller.
		for url in ("http://relay.example", "http://127.0.0.1:8787"):
			with self.assertRaises(ValueError):
				RelayClient(url, "site-a", KEY)
		with patch.dict(frappe.conf, {"developer_mode": 1}):
			RelayClient("http://127.0.0.1:8787", "site-a", KEY)
			with self.assertRaises(ValueError):
				RelayClient("http://relay.example", "site-a", KEY)
		with self.assertRaises(ValueError) as ctx:
			RelayClient("https://relay.example", "site-a", "zz" * 32)
		self.assertNotIn("zz", str(ctx.exception))

	def test_send_batches_over_100_tokens(self):
		client = RelayClient("https://relay.example", "site-a", KEY)

		def reply(url, data, **kwargs):
			response = MagicMock(status_code=200)
			response.json.return_value = {"results": ["ok"] * len(json.loads(data)["tokens"])}
			return response

		with patch("future.mobile.push.relay.requests.post", side_effect=reply) as post:
			self.assertEqual(client.send([f"s{i}" for i in range(150)], "T", "B", {}, None), ["ok"] * 150)
		self.assertEqual(post.call_count, 2)

	def test_relay_error_classes(self):
		"""Final review I3: what the sender's retry and the breaker read from a RelayError."""
		client = RelayClient("https://relay.example", "site-a", KEY)
		cases = [
			({"Retry-After": "12"}, 429, 12, True, True),
			({"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}, 429, None, True, True),
			({"Retry-After": "5"}, 503, 5, True, False),
			({}, 500, None, True, False),
			({}, 401, None, False, False),
			({}, 422, None, False, False),
		]
		for headers, status, retry_after, retryable, rate_limited in cases:
			response = MagicMock(status_code=status, headers=headers)
			with patch("future.mobile.push.relay.requests.post", return_value=response):
				with self.assertRaises(RelayError) as ctx:
					client.send(["s1"], "T", "B", {}, None)
			error = ctx.exception
			self.assertEqual(
				(error.status, error.retry_after, error.retryable, error.rate_limited, error.kind),
				(status, retry_after, retryable, rate_limited, f"http_{status}"),
				headers,
			)
		with patch("future.mobile.push.relay.requests.post", side_effect=requests.ConnectTimeout("x")):
			with self.assertRaises(RelayError) as ctx:
				client.send(["s1"], "T", "B", {}, None)
		self.assertEqual(
			(ctx.exception.status, ctx.exception.retryable, ctx.exception.kind), (None, False, "unreachable")
		)

	def test_undecryptable_key_leaves_no_message(self):
		"""Final review M5: a key frappe cannot decrypt (a site restored with another
		encryption_key) turns push off without an "Encryption key is invalid!" message riding on the
		request's successful response."""
		_set_push("https://relay.example", "site-a", KEY)
		auth = frappe.qb.Table("__Auth")
		(
			frappe.qb.update(auth)
			.set(auth.password, "gAAAAABnot-a-valid-fernet-token")
			.where((auth.doctype == SETTINGS) & (auth.fieldname == "push_site_key"))
			.run()
		)
		frappe.clear_document_cache(SETTINGS, SETTINGS)
		frappe.local.message_log = []
		frappe.get_cached_doc(SETTINGS).get_password("push_site_key", raise_exception=False)
		self.assertTrue(frappe.local.message_log)  # frappe's own call does leave the message
		frappe.local.message_log = [{"message": "earlier"}]
		self.assertIsNone(get_relay())
		self.assertEqual(frappe.local.message_log, [{"message": "earlier"}])
		frappe.local.message_log = []

	def test_get_relay_reads_settings(self):
		self.assertIsNone(get_relay())
		_set_push("https://relay.example", "site-a", KEY)
		client = get_relay()
		self.assertIsInstance(client, RelayClient)
		self.assertEqual(client.site_id, "site-a")

	# --- register

	def test_register_creates_bound_row(self):
		with FakeRelay():
			self.assertEqual(
				self._register(EMPLOYEE_USER, self.fatma_token, app_version="1.2.0"), {"registered": True}
			)
		rows = self._rows()
		self.assertEqual(len(rows), 1)
		row = rows[0]
		self.assertEqual(row.device_id, DEVICE_A)
		self.assertEqual(row.user, EMPLOYEE_USER)
		self.assertEqual(row.platform, "ios")
		self.assertEqual(row.app_version, "1.2.0")
		self.assertEqual(row.sealed_token, "sealed:tok-1")
		self.assertEqual(row.token_sha256, _sha("tok-1"))
		self.assertEqual(row.session_hash, _sha(self.fatma_token.access_token))
		self.assertTrue(row.last_seen)
		# The raw FCM token is in no column (the fake relay's "sealed" form embeds it by design).
		for column, value in row.items():
			if column != "sealed_token":
				self.assertNotIn("tok-1", str(value), column)
		# ... and the raw bearer is not stored either.
		for value in row.values():
			self.assertNotIn(self.fatma_token.access_token, str(value))

	def test_register_reuses_seal_for_unchanged_token(self):
		with FakeRelay() as relay:
			self._register(EMPLOYEE_USER, self.fatma_token)
			self._register(EMPLOYEE_USER, self.fatma_token)
			self.assertEqual(relay.seals, ["tok-1"])
			self._register(EMPLOYEE_USER, self.fatma_token, fcm="tok-2")
			self.assertEqual(relay.seals, ["tok-1", "tok-2"])
		self.assertEqual(frappe.db.get_value(DEVICE, DEVICE_A, "sealed_token"), "sealed:tok-2")

	def _age_seal(self, days: float):
		sealed_at = frappe.utils.add_to_date(frappe.utils.now_datetime(), days=-days)
		frappe.db.set_value(DEVICE, DEVICE_A, "sealed_at", sealed_at)
		return sealed_at

	def test_fresh_seal_is_reused(self):
		"""Final review B1: a seal younger than SEAL_MAX_AGE_DAYS is reused and keeps its age."""
		self.assertEqual(push.SEAL_MAX_AGE_DAYS, 7)
		with FakeRelay() as relay:
			self._register(EMPLOYEE_USER, self.fatma_token)
			self.assertTrue(frappe.db.get_value(DEVICE, DEVICE_A, "sealed_at"))
			sealed_at = self._age_seal(6.9)
			self.assertEqual(self._register(EMPLOYEE_USER, self.fatma_token), {"registered": True})
			self.assertEqual(relay.seals, ["tok-1"])
		self.assertEqual(frappe.db.get_value(DEVICE, DEVICE_A, "sealed_at"), sealed_at)

	def test_seal_older_than_7_days_is_not_reused(self):
		"""Final review B1: an old (or undated) seal is sealed again on the next register, so a
		retired relay seal key can be removed once every active install has registered."""
		with FakeRelay() as relay:
			self._register(EMPLOYEE_USER, self.fatma_token)
			self._age_seal(7.01)
			before = frappe.utils.now_datetime()
			self.assertEqual(self._register(EMPLOYEE_USER, self.fatma_token), {"registered": True})
			self.assertEqual(relay.seals, ["tok-1", "tok-1"])
			self.assertGreaterEqual(frappe.db.get_value(DEVICE, DEVICE_A, "sealed_at"), before)
			frappe.db.set_value(DEVICE, DEVICE_A, "sealed_at", None)  # a row from before sealed_at
			self._register(EMPLOYEE_USER, self.fatma_token)
			self.assertEqual(relay.seals, ["tok-1", "tok-1", "tok-1"])
			self.assertTrue(frappe.db.get_value(DEVICE, DEVICE_A, "sealed_at"))

	def test_register_after_reseal_seals_again(self):
		"""Final review B1: after the relay answers "reseal" the device is kept but undeliverable,
		and the next register calls relay.seal again (an empty seal is never reused)."""
		from future.mobile.push import sender

		with FakeRelay() as relay:
			self._register(EMPLOYEE_USER, self.fatma_token)
		frappe.set_user("Administrator")
		nid = str(
			frappe.get_doc(
				{"doctype": "PWA Notification", "to_user": EMPLOYEE_USER, "message": "reseal test"}
			)
			.insert(ignore_permissions=True)
			.name
		)
		try:
			with FakeRelay(statuses=["reseal"]):
				self.assertEqual(sender.deliver(nid), {"sent": 0, "pruned": 0, "failed": 1})
			row = frappe.db.get_value(DEVICE, DEVICE_A, ["sealed_token", "token_sha256"], as_dict=True)
			self.assertEqual((row.sealed_token, row.token_sha256), (None, None))
			self.assertEqual(deliverable_devices(EMPLOYEE_USER), [])
			with FakeRelay() as relay:
				self.assertEqual(self._register(EMPLOYEE_USER, self.fatma_token), {"registered": True})
				self.assertEqual(relay.seals, ["tok-1"])
			self.assertEqual([d.sealed_token for d in deliverable_devices(EMPLOYEE_USER)], ["sealed:tok-1"])
		finally:
			frappe.set_user("Administrator")
			frappe.db.delete("PWA Notification", nid)

	def test_register_moves_device_to_new_user(self):
		with FakeRelay():
			self._register(EMPLOYEE_USER, self.fatma_token)
			self._register(MANAGER_USER, self.salim_token)
		rows = self._rows()
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0].user, MANAGER_USER)
		self.assertEqual(rows[0].session_hash, _sha(self.salim_token.access_token))

	def test_same_token_new_device_replaces(self):
		with FakeRelay():
			self._register(EMPLOYEE_USER, self.fatma_token, device_id=DEVICE_A)
			self._register(EMPLOYEE_USER, self.fatma_token, device_id=DEVICE_B)
		self.assertEqual([r.device_id for r in self._rows()], [DEVICE_B])

	def test_cap_10_devices(self):
		with FakeRelay(), patch.object(push, "SEAL_BUDGET", 100):
			for i in range(12):
				self._register(EMPLOYEE_USER, self.fatma_token, device_id=_device_id(i), fcm=f"tok-{i}")
				frappe.db.set_value(DEVICE, _device_id(i), "last_seen", f"2026-10-01 10:{i:02d}:00")
			# salim's devices do not count against fatma's
			self._register(MANAGER_USER, self.salim_token, device_id=DEVICE_A, fcm="tok-salim")
		mine = frappe.get_all(DEVICE, {"user": EMPLOYEE_USER}, pluck="device_id")
		self.assertEqual(sorted(mine), sorted(_device_id(i) for i in range(2, 12)))
		self.assertTrue(frappe.db.exists(DEVICE, DEVICE_A))

	def test_register_is_keyword_only(self):
		frappe.set_user(EMPLOYEE_USER)
		with FakeRelay(), _bearer(self.fatma_token.access_token), self.assertRaises(TypeError):
			push.register(DEVICE_A, "ios", "tok-1")
		self.assertEqual(self._rows(), [])

	def test_register_validation(self):
		frappe.set_user(EMPLOYEE_USER)
		cases = [
			(("A" * 32, "ios", "tok"), "Invalid device.", "جهاز غير صالح."),
			(("a" * 31, "ios", "tok"), "Invalid device.", "جهاز غير صالح."),
			((DEVICE_A, "web", "tok"), "Unsupported platform.", "نظام تشغيل غير مدعوم."),
			((DEVICE_A, "ios", ""), "Invalid notification token.", "رمز الإشعارات غير صالح."),
			((DEVICE_A, "ios", "x" * 4097), "Invalid notification token.", "رمز الإشعارات غير صالح."),
		]
		with FakeRelay(), _bearer(self.fatma_token.access_token):
			for lang, index in (("en", 1), ("ar", 2)):
				frappe.local.lang = lang
				for case in cases:
					with self.assertRaises(frappe.ValidationError) as ctx:
						push.register(**dict(zip(("device_id", "platform", "token"), case[0], strict=True)))
					self.assertEqual(str(ctx.exception), case[index])
			frappe.local.lang = "en"
			self.assertEqual(
				push.register(device_id=DEVICE_A, platform="android", token="x" * 4096), {"registered": True}
			)
		self.assertEqual(len(self._rows()), 1)

	def test_register_requires_bearer(self):
		frappe.set_user(EMPLOYEE_USER)
		other_client = frappe.db.get_value("OAuth Client", {"app_name": ("!=", "Future Connect")})
		with FakeRelay():
			# A cookie session: no Authorization header.
			with self.assertRaisesRegex(
				frappe.PermissionError, "^Sign in from the Future Connect app to receive notifications.$"
			):
				push.register(device_id=DEVICE_A, platform="ios", token="tok-1")
			frappe.local.lang = "ar"
			with self.assertRaisesRegex(
				frappe.PermissionError, "^سجّل الدخول من تطبيق Future Connect لتلقي الإشعارات.$"
			):
				push.register(device_id=DEVICE_A, platform="ios", token="tok-1")
			frappe.local.lang = "en"
			# API key auth ("token key:secret") is not a Bearer.
			with _request({"Authorization": "token abc:def"}), self.assertRaises(frappe.PermissionError):
				push.register(device_id=DEVICE_A, platform="ios", token="tok-1")
			# Someone else's bearer (the session user is fatma).
			with _bearer(self.salim_token.access_token), self.assertRaises(frappe.PermissionError):
				push.register(device_id=DEVICE_A, platform="ios", token="tok-1")
			# A revoked session.
			frappe.db.set_value(TOKEN, self.fatma_token.name, "status", "Revoked")
			with _bearer(self.fatma_token.access_token), self.assertRaises(frappe.PermissionError):
				push.register(device_id=DEVICE_A, platform="ios", token="tok-1")
			if other_client:  # another OAuth client's session is not the app's
				frappe.set_user("Administrator")
				other = self._token(EMPLOYEE_USER, client=other_client)
				frappe.set_user(EMPLOYEE_USER)
				with _bearer(other.access_token), self.assertRaises(frappe.PermissionError):
					push.register(device_id=DEVICE_A, platform="ios", token="tok-1")
		self.assertEqual(self._rows(), [])

	def test_unconfigured_returns_false(self):
		errors = frappe.db.count("Error Log")
		self.assertEqual(self._register(EMPLOYEE_USER, self.fatma_token), {"registered": False})
		self.assertEqual(self._rows(), [])
		self.assertEqual(frappe.db.count("Error Log"), errors)

	def test_relay_error_returns_false(self):
		before = set(frappe.get_all("Error Log", pluck="name"))
		with FakeRelay(error="relay /v1/seal: HTTP 503"):
			self.assertEqual(self._register(EMPLOYEE_USER, self.fatma_token), {"registered": False})
		self.assertEqual(self._rows(), [])
		new = set(frappe.get_all("Error Log", pluck="name")) - before
		self.assertEqual(len(new), 1)
		log = frappe.get_doc("Error Log", new.pop())
		self.assertEqual(log.method, RELAY_ERROR_TITLE)
		self.assertIn("HTTP 503", log.error)
		self.assertNotIn("tok-1", log.error)
		self.assertNotIn(self.fatma_token.access_token, log.error)

	def test_relay_error_from_real_client_is_logged_without_secrets(self):
		_set_push("https://relay.example", "site-a", KEY)
		before = set(frappe.get_all("Error Log", pluck="name"))
		with patch(
			"future.mobile.push.relay.requests.post", side_effect=requests.ConnectionError("boom tok-1")
		):
			self.assertEqual(self._register(EMPLOYEE_USER, self.fatma_token), {"registered": False})
		new = set(frappe.get_all("Error Log", pluck="name")) - before
		self.assertEqual(len(new), 1)
		log = frappe.get_doc("Error Log", new.pop())
		self.assertIn("ConnectionError", log.error)
		for secret in ("tok-1", KEY, self.fatma_token.access_token):
			self.assertNotIn(secret, log.error)
			self.assertNotIn(secret, log.method)

	# --- unregister

	def test_unregister_only_own(self):
		with FakeRelay():
			self._register(EMPLOYEE_USER, self.fatma_token, device_id=DEVICE_A, fcm="tok-a")
			self._register(MANAGER_USER, self.salim_token, device_id=DEVICE_B, fcm="tok-b")
		frappe.set_user(EMPLOYEE_USER)
		self.assertEqual(push.unregister(DEVICE_B), {"unregistered": False})
		self.assertTrue(frappe.db.exists(DEVICE, DEVICE_B))
		self.assertEqual(push.unregister(DEVICE_A), {"unregistered": True})
		self.assertFalse(frappe.db.exists(DEVICE, DEVICE_A))
		self.assertEqual(push.unregister(DEVICE_A), {"unregistered": False})
		with self.assertRaisesRegex(frappe.ValidationError, "^Invalid device.$"):
			push.unregister("x")

	# --- session binding

	def test_refresh_carries_binding(self):
		with FakeRelay():
			self._register(EMPLOYEE_USER, self.fatma_token)
		frappe.set_user("Guest")
		form = {
			"grant_type": "refresh_token",
			"refresh_token": self.fatma_token.refresh_token,
			"client_id": self.client_id,
		}
		from frappe.integrations.oauth2 import get_token

		frappe.local.form_dict = frappe._dict(form)
		with _request(form=form), patch.object(frappe.db, "commit"):
			get_token()
		new_access_token = frappe.local.response.get("access_token")
		frappe.local.response = frappe._dict()
		frappe.set_user("Administrator")
		self.assertTrue(new_access_token)
		self.assertEqual(frappe.db.get_value(TOKEN, self.fatma_token.name, "status"), "Revoked")
		self.assertEqual(frappe.db.get_value(TOKEN, new_access_token, "status"), "Active")
		self.assertEqual(frappe.db.get_value(DEVICE, DEVICE_A, "session_hash"), _sha(new_access_token))
		self.assertEqual([d.device_id for d in deliverable_devices(EMPLOYEE_USER)], [DEVICE_A])

	def test_revoked_session_not_deliverable(self):
		with FakeRelay():
			self._register(EMPLOYEE_USER, self.fatma_token, device_id=DEVICE_A, fcm="tok-a")
			self._register(MANAGER_USER, self.salim_token, device_id=DEVICE_B, fcm="tok-b")
		self.assertEqual(
			[(d.device_id, d.sealed_token) for d in deliverable_devices(EMPLOYEE_USER)],
			[(DEVICE_A, "sealed:tok-a")],
		)
		frappe.db.set_value(TOKEN, self.fatma_token.name, "status", "Revoked")
		self.assertEqual(deliverable_devices(EMPLOYEE_USER), [])
		self.assertEqual(prune_devices(), 1)
		self.assertFalse(frappe.db.exists(DEVICE, DEVICE_A))
		self.assertTrue(frappe.db.exists(DEVICE, DEVICE_B))  # salim's session is still active

	def test_disabled_user_not_deliverable(self):
		"""Final review M1: a disabled user's devices get nothing, though the session is Active."""
		with FakeRelay():
			self._register(EMPLOYEE_USER, self.fatma_token, device_id=DEVICE_A, fcm="tok-a")
		self.assertEqual(len(deliverable_devices(EMPLOYEE_USER)), 1)
		frappe.db.set_value("User", EMPLOYEE_USER, "enabled", 0)
		try:
			self.assertEqual(deliverable_devices(EMPLOYEE_USER), [])
		finally:
			frappe.db.set_value("User", EMPLOYEE_USER, "enabled", 1)
		self.assertEqual(len(deliverable_devices(EMPLOYEE_USER)), 1)

	def test_register_respects_breaker(self):
		"""Final review I3: while the relay breaker is open, register seals nothing and logs
		nothing (registered: false), but an unchanged token's stored seal still registers."""
		errors = frappe.db.count("Error Log")
		with FakeRelay() as relay:
			self._register(EMPLOYEE_USER, self.fatma_token, device_id=DEVICE_A, fcm="tok-a")
			relay_module.trip_breaker(RelayError("relay /v1/send: HTTP 503", 503))
			self.assertEqual(
				self._register(MANAGER_USER, self.salim_token, device_id=DEVICE_B, fcm="tok-b"),
				{"registered": False},
			)
			self.assertEqual(relay.seal_attempts, 1)
			self.assertEqual(
				self._register(EMPLOYEE_USER, self.fatma_token, device_id=DEVICE_A, fcm="tok-a"),
				{"registered": True},
			)
			self.assertEqual(relay.seal_attempts, 1)
		self.assertEqual(frappe.db.count("Error Log"), errors)

	def test_seal_failures_log_once_and_open_breaker(self):
		"""A failed seal opens the breaker (no further relay calls) and writes one Error Log per
		window; a rate limit is logged the same way but does not open the breaker."""
		before = set(frappe.get_all("Error Log", pluck="name"))
		with FakeRelay(error=RelayError("relay /v1/seal: HTTP 503", 503)) as relay:
			for user, token in ((EMPLOYEE_USER, self.fatma_token), (MANAGER_USER, self.salim_token)):
				self.assertEqual(self._register(user, token), {"registered": False})
			self.assertEqual(relay.seal_attempts, 1)
			self.assertTrue(relay_module.breaker_open())
		self.assertEqual(len(set(frappe.get_all("Error Log", pluck="name")) - before), 1)
		before = set(frappe.get_all("Error Log", pluck="name"))
		limited = RelayError("relay /v1/seal: rate limited, Retry-After 3", 429, 3)
		with FakeRelay(error=limited) as relay:
			for i, (user, token) in enumerate(
				((EMPLOYEE_USER, self.fatma_token), (MANAGER_USER, self.salim_token))
			):
				self._register(user, token, device_id=_device_id(i + 1))
			self.assertEqual(relay.seal_attempts, 2)
			self.assertFalse(relay_module.breaker_open())
		self.assertEqual(len(set(frappe.get_all("Error Log", pluck="name")) - before), 1)

	def test_session_helpers(self):
		self.assertIsNone(current_session_hash())
		with _bearer(self.fatma_token.access_token):
			self.assertEqual(current_session_hash(), _sha(self.fatma_token.access_token))
		self.assertIn(_sha(self.fatma_token.access_token), active_session_hashes(EMPLOYEE_USER))
		self.assertNotIn(_sha(self.salim_token.access_token), active_session_hashes(EMPLOYEE_USER))

	def test_device_doctype_permissions(self):
		meta = frappe.get_meta(DEVICE)
		perms = [(p.role, p.read, p.write, p.create, p.delete) for p in meta.permissions]
		self.assertEqual(perms, [("System Manager", 1, 0, 0, 1)])
		self.assertTrue(meta.get_field("device_id").unique)
		for field in ("user", "token_sha256", "session_hash"):
			self.assertTrue(meta.get_field(field).search_index, field)
		with FakeRelay():
			self._register(EMPLOYEE_USER, self.fatma_token)
		frappe.set_user(EMPLOYEE_USER)
		self.assertFalse(frappe.has_permission(DEVICE, "read", DEVICE_A))
		with self.assertRaises(frappe.PermissionError):
			frappe.get_list(DEVICE)

	# --- bootstrap and settings

	def test_bootstrap_push_block(self):
		frappe.set_user(EMPLOYEE_USER)
		self.assertEqual(bootstrap.get()["push"], {"available": False, "site": None, "user": None})
		frappe.set_user("Administrator")
		_set_push("https://relay.example", "site-a", KEY)
		frappe.set_user(EMPLOYEE_USER)
		self.assertEqual(
			bootstrap.get()["push"], {"available": True, "site": "site-a", "user": "7e7706506bdd4d70"}
		)
		frappe.set_user("Administrator")
		_set_push()
		frappe.set_user(EMPLOYEE_USER)
		self.assertEqual(bootstrap.get()["push"], {"available": False, "site": None, "user": None})

	def test_settings_https(self):
		with self.assertRaisesRegex(frappe.ValidationError, "^The push relay URL must use HTTPS.$"):
			_set_push("http://relay.example", "site-a", KEY)
		with self.assertRaisesRegex(frappe.ValidationError, "must use HTTPS"):
			_set_push("http://127.0.0.1:8080", "site-a", KEY)  # not in developer mode
		with patch.dict(frappe.conf, {"developer_mode": 1}):
			_set_push("http://127.0.0.1:8080", "site-a", KEY)
			_set_push("http://localhost:8080", "site-a", KEY)
			with self.assertRaisesRegex(frappe.ValidationError, "must use HTTPS"):
				_set_push("http://relay.example", "site-a", KEY)
		for url in (
			"ftp://relay.example",
			"https://",
			"https://relay.example/?x=1",
			"https://u:p@relay.example",
		):
			with self.assertRaisesRegex(frappe.ValidationError, "must use HTTPS", msg=url):
				_set_push(url, "site-a", KEY)
		frappe.local.lang = "ar"
		with self.assertRaisesRegex(frappe.ValidationError, "^يجب أن يستخدم عنوان خادم الإشعارات HTTPS.$"):
			_set_push("http://relay.example", "site-a", KEY)
		frappe.local.lang = "en"
		_set_push("https://relay.example", "site-a", KEY)

	def test_settings_all_or_none_and_key_never_echoed(self):
		for values in (
			("https://relay.example", None, None),
			(None, "site-a", KEY),
			("https://r.example", "s", None),
		):
			with self.assertRaisesRegex(frappe.ValidationError, "or none of them"):
				_set_push(*values)
		secret = "f" * 63 + "g"
		with self.assertRaises(frappe.ValidationError) as ctx:
			_set_push("https://relay.example", "site-a", secret)
		self.assertIn("64 hexadecimal", str(ctx.exception))
		self.assertNotIn(secret, str(ctx.exception))
		for site_id in ("site a", "site/a", "site:a", "sité", "x" * 65):
			with self.assertRaisesRegex(
				frappe.ValidationError,
				"^The push site ID may contain only letters, digits, dots, hyphens and underscores, up to 64 characters.$",
				msg=site_id,
			):
				_set_push("https://relay.example", site_id, KEY)
		frappe.local.lang = "ar"
		with self.assertRaisesRegex(frappe.ValidationError, "^يجب أن يحتوي معرّف موقع الإشعارات"):
			_set_push("https://relay.example", "x" * 65, KEY)
		frappe.local.lang = "en"
		for site_id in ("hr.local", "acme-hr_1.example.com", "x" * 64):
			self.assertEqual(_set_push("https://relay.example", site_id, KEY).push_site_id, site_id)
		doc = _set_push(" https://relay.example ", " site-a ", KEY.upper())
		self.assertEqual((doc.push_relay_url, doc.push_site_id), ("https://relay.example", "site-a"))
		self.assertNotIn(KEY, json.dumps(frappe.get_single(SETTINGS).as_dict(), default=str))
		self.assertEqual(doc.get_password("push_site_key"), KEY)
		# Saving again with the stored mask keeps the key.
		frappe.get_single(SETTINGS).save()
		self.assertEqual(frappe.get_single(SETTINGS).get_password("push_site_key"), KEY)
		self.assertIsNotNone(relay_module.get_relay())

	# --- Task 8 carries (Task 7 review)

	def test_relay_timeouts(self):
		client = RelayClient("https://relay.example", "site-a", KEY)
		response = MagicMock(status_code=200)
		response.json.return_value = {"sealed": "s1.k1.abc"}
		with patch("future.mobile.push.relay.requests.post", return_value=response) as post:
			client.seal("tok-1")
		self.assertEqual(post.call_args.kwargs["timeout"], (3.0, 5.0))
		response.json.return_value = {"results": ["ok"]}
		with patch("future.mobile.push.relay.requests.post", return_value=response) as post:
			client.send(["s1"], "T", "B", {}, None)
		self.assertEqual(post.call_args.kwargs["timeout"], (10.0, 30.0))

	def test_relay_any_exception_is_relay_error_without_secret(self):
		client = RelayClient("https://relay.example", "site-a", KEY)
		traceback = ""
		with patch("future.mobile.push.relay.requests.post", side_effect=TypeError(f"bad {RAW_FCM}")):
			try:
				client.seal(RAW_FCM)
			except RelayError as e:
				self.assertEqual(str(e), "relay /v1/seal: TypeError")
				self.assertIsNone(e.__context__)  # requests' frames are not chained in
				traceback = frappe.get_traceback(with_context=True)
		self.assertIn("RelayError", traceback)
		self.assertNotIn(RAW_FCM, traceback)
		self.assertNotIn(KEY, traceback)

	def test_register_traceback_never_shows_raw_token(self):
		_set_push("https://relay.example", "site-a", KEY)
		response = MagicMock(status_code=200)
		response.json.return_value = {"sealed": "s1.k1.opaque"}
		frappe.set_user(EMPLOYEE_USER)
		traceback = ""
		with (
			_bearer(self.fatma_token.access_token),
			patch("future.mobile.push.relay.requests.post", return_value=response),
			patch.object(push, "_upsert", side_effect=RuntimeError("database gone")),
		):
			try:
				# Keyword-only, as frappe.handler calls it: form_dict's "token" key is redacted.
				push.register(device_id=DEVICE_A, platform="ios", token=RAW_FCM)
			except RuntimeError:
				traceback = frappe.get_traceback(with_context=True)
		self.assertIn("database gone", traceback)
		self.assertIn("register", traceback)
		for secret in (RAW_FCM, self.fatma_token.access_token, KEY):
			self.assertNotIn(secret, traceback)
		# A TypeError inside requests: register answers false, the Error Log names only the type.
		before = set(frappe.get_all("Error Log", pluck="name"))
		with (
			_bearer(self.fatma_token.access_token),
			patch("future.mobile.push.relay.requests.post", side_effect=TypeError(f"bad {RAW_FCM}")),
		):
			self.assertEqual(
				push.register(device_id=DEVICE_A, platform="ios", token=RAW_FCM), {"registered": False}
			)
		frappe.set_user("Administrator")
		new = set(frappe.get_all("Error Log", pluck="name")) - before
		self.assertEqual(len(new), 1)
		log = frappe.get_doc("Error Log", new.pop())
		self.assertEqual(log.error, "relay /v1/seal: TypeError")
		self.assertNotIn(RAW_FCM, log.error)

	def test_register_locks_session_row_before_device(self):
		queries = []
		real_sql = frappe.db.sql

		def spy(query, *args, **kwargs):
			queries.append(str(query))
			return real_sql(query, *args, **kwargs)

		with FakeRelay(), patch.object(frappe.db, "sql", side_effect=spy):
			self.assertEqual(self._register(EMPLOYEE_USER, self.fatma_token), {"registered": True})
		locking = [q for q in queries if "for update" in q.lower()]
		self.assertGreaterEqual(len(locking), 2, locking)
		self.assertIn("tabOAuth Bearer Token", locking[0])
		self.assertIn("tabHR App Device", locking[1])
		# The session scan is gone: the bearer row is read by name (its primary key).
		self.assertFalse(
			[q for q in queries if "tabOAuth Bearer Token" in q and "for update" not in q.lower()],
		)

	def test_register_after_session_revoked_is_refused(self):
		# A refresh that revoked the session first (it holds the token row's lock until it commits):
		# the register that follows finds it Revoked and binds nothing.
		frappe.form_dict.update(grant_type="refresh_token", refresh_token=self.fatma_token.refresh_token)
		self._token(EMPLOYEE_USER)
		frappe.form_dict.clear()
		self.assertEqual(frappe.db.get_value(TOKEN, self.fatma_token.name, "status"), "Revoked")
		with FakeRelay() as relay, self.assertRaises(frappe.PermissionError):
			self._register(EMPLOYEE_USER, self.fatma_token)
		self.assertEqual(relay.seals, [])
		self.assertEqual(self._rows(), [])

	def test_seal_budget_per_user(self):
		errors = frappe.db.count("Error Log")
		with FakeRelay() as relay:
			for i in range(10):
				self.assertEqual(
					self._register(EMPLOYEE_USER, self.fatma_token, fcm=f"tok-{i}"), {"registered": True}
				)
			self.assertEqual(
				self._register(EMPLOYEE_USER, self.fatma_token, fcm="tok-10"), {"registered": False}
			)
			self.assertEqual(len(relay.seals), 10)
			# An unchanged token reuses its seal: no budget needed.
			self.assertEqual(
				self._register(EMPLOYEE_USER, self.fatma_token, fcm="tok-9"), {"registered": True}
			)
			# salim has his own budget.
			self.assertEqual(
				self._register(MANAGER_USER, self.salim_token, device_id=DEVICE_B, fcm="tok-s"),
				{"registered": True},
			)
			self.assertEqual(len(relay.seals), 11)
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.count("Error Log"), errors)
		self.assertEqual(frappe.db.get_value(DEVICE, DEVICE_A, "token_sha256"), _sha("tok-9"))
		keys = frappe.cache.get_keys("hr_api:push_seal_budget:")
		self.assertEqual(len(keys), 2)
		for key in keys:
			self.assertTrue(0 < frappe.cache.ttl(key) <= 3600)

	def test_user_delete_deletes_devices(self):
		_ensure_user(TEMP_USER, "Temp", ["Employee"])
		frappe.get_doc(
			{
				"doctype": DEVICE,
				"device_id": DEVICE_B,
				"user": TEMP_USER,
				"platform": "android",
				"sealed_token": "sealed:x",
				"token_sha256": _sha("x"),
				"session_hash": _sha("y"),
			}
		).insert(ignore_permissions=True)
		with FakeRelay():
			self._register(EMPLOYEE_USER, self.fatma_token)
		frappe.delete_doc("User", TEMP_USER, force=1, ignore_permissions=True)
		self.assertFalse(frappe.db.exists(DEVICE, DEVICE_B))
		self.assertTrue(frappe.db.exists(DEVICE, DEVICE_A))  # nobody else's

	def test_refresh_via_other_client_leaves_device_undeliverable(self):
		with FakeRelay():
			self._register(EMPLOYEE_USER, self.fatma_token)
		self.assertEqual([d.device_id for d in deliverable_devices(EMPLOYEE_USER)], [DEVICE_A])
		frappe.set_user("Administrator")
		frappe.form_dict.update(grant_type="refresh_token", refresh_token=self.fatma_token.refresh_token)
		other = self._token(EMPLOYEE_USER, client=_other_client())
		frappe.form_dict.clear()
		self.assertEqual(frappe.db.get_value(TOKEN, self.fatma_token.name, "status"), "Revoked")
		# The binding followed the refresh, onto another client's session: never delivered to.
		self.assertEqual(frappe.db.get_value(DEVICE, DEVICE_A, "session_hash"), _sha(other.access_token))
		self.assertEqual(deliverable_devices(EMPLOYEE_USER), [])
		self.assertEqual(prune_devices(), 1)

	def test_settings_refuse_percent_in_relay_path(self):
		for url in ("https://relay.example/a%2Fb", "https://relay.example/%7Eprefix/"):
			with self.assertRaisesRegex(frappe.ValidationError, "must use HTTPS", msg=url):
				_set_push(url, "site-a", KEY)
			with self.assertRaises(ValueError):
				RelayClient(url, "site-a", KEY)
		_set_push("https://relay.example/prefix", "site-a", KEY)
