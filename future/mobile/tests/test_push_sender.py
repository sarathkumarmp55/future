"""Plan 5 Task 8: push delivery from PWA Notifications through the relay (R5-R7): queued after
commit only when the relay is configured and the recipient has a deliverable device, fixed copy in
the recipient's language, opaque ids only in data, dead devices pruned, and never in the way of
the decision that made the notification.

fatma applies; salim (her leave approver) decides."""

import hashlib
import json
from contextlib import contextmanager
from functools import partial
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests import IntegrationTestCase

from future.mobile.api.v1 import approvals, leave
from future.mobile.auth import ensure_oauth_client
from future.mobile.notifications import render
from future.mobile.push import relay as relay_module
from future.mobile.push import sender
from future.mobile.push.devices import DEVICE
from future.mobile.push.relay import RelayClient, RelayError, reset_relay_guards, user_tag
from future.mobile.tests.fake_relay import FakeRelay
from future.mobile.tests.seed import COMPANY, EMPLOYEE_USER, MANAGER_USER, run
from future.mobile.tests.test_leave import _free_week

PWA = "PWA Notification"
LOG = "Notification Log"
TOKEN = "OAuth Bearer Token"
MARKER = "hr_api push sender test"
DELIVER = "future.mobile.push.sender.deliver"
DATA_KEYS = {"v", "site", "user", "nid", "event", "kind", "doc"}
COLLAPSE_KEY_PATTERN = r"^[A-Za-z0-9:_.\-]{1,64}$"


def _sha(value: str) -> str:
	return hashlib.sha256(value.encode()).hexdigest()


def _pending_push() -> list:
	return [
		f
		for f in frappe.db.after_commit._functions
		if isinstance(f, partial) and f.func is sender._enqueue_now
	]


def _commit_push() -> int:
	"""Run the push callbacks a commit would run (tests never commit); returns how many."""
	pending = _pending_push()
	for callback in pending:
		frappe.db.after_commit._functions.remove(callback)
		callback()
	return len(pending)


@contextmanager
def _enqueue_spy(run_now: bool = False):
	"""Records frappe.enqueue calls of `deliver` (and, with run_now, runs them at once as the
	worker would); every other enqueue goes through. On exit, runs the pending push callbacks as
	the commit would."""
	calls: list[dict] = []
	real = frappe.enqueue

	def fake(method, *args, **kwargs):
		if method != DELIVER:
			return real(method, *args, **kwargs)
		calls.append({"method": method, **kwargs})
		if run_now:
			sender.deliver(kwargs["notification"])

	with patch.object(frappe, "enqueue", side_effect=fake):
		yield calls
		_commit_push()


class TestPushSender(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = run()
		cls.monday = _free_week(cls.seed)
		cls.client_id = ensure_oauth_client()

	def setUp(self):
		frappe.set_user("Administrator")
		self._clean()
		reset_relay_guards()
		self.languages = {
			user: frappe.db.get_value("User", user, "language") for user in (EMPLOYEE_USER, MANAGER_USER)
		}
		self._set_language(EMPLOYEE_USER, "en")
		self._set_language(MANAGER_USER, "en")

	def tearDown(self):
		frappe.set_user("Administrator")
		for user, language in self.languages.items():
			self._set_language(user, language)
		self._clean()
		reset_relay_guards()

	def _clean(self):
		names = frappe.get_all(
			"Leave Application",
			{"employee": ("in", [self.seed["employee"], self.seed["manager"]])},
			pluck="name",
		)
		for name in names:
			for doctype, field in (
				("Comment", "reference_name"),
				("Version", "docname"),
				("Leave Ledger Entry", "transaction_name"),
				(PWA, "reference_document_name"),
				("DocShare", "share_name"),
			):
				frappe.db.delete(doctype, {field: name})
			frappe.db.delete("Leave Application", name)
		logs = frappe.get_all(LOG, {"subject": ("like", f"%{MARKER}%")}, pluck="name")
		frappe.db.delete(PWA, {"hr_api_notification_log": ("in", logs or [""])})
		frappe.db.delete(PWA, {"message": ("like", f"%{MARKER}%")})
		frappe.db.delete(LOG, {"name": ("in", logs or [""])})
		frappe.db.delete(DEVICE)

	def _set_language(self, user, language):
		frappe.db.set_value("User", user, "language", language)
		frappe.clear_document_cache("User", user)

	def _session(self, user, client=None):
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

	def _device(self, user, i=1, session=None, last_seen="2026-10-01 10:00:00"):
		"""A device of `user` bound to an Active mobile session; returns its sealed token."""
		session = session or self._session(user)
		device_id = _sha(f"{user}-{i}")[:32]
		frappe.get_doc(
			{
				"doctype": DEVICE,
				"device_id": device_id,
				"user": user,
				"platform": "ios",
				"sealed_token": f"sealed:{user}:{i}",
				"token_sha256": _sha(f"fcm-{user}-{i}"),
				"session_hash": _sha(session.access_token),
				"last_seen": last_seen,
			}
		).insert(ignore_permissions=True)
		return f"sealed:{user}:{i}"

	def _apply(self, day=0) -> str:
		frappe.set_user(EMPLOYEE_USER)
		name = leave.apply(
			"Annual Leave",
			str(frappe.utils.add_days(self.monday, day)),
			str(frappe.utils.add_days(self.monday, day)),
			reason="Family visit",
		)["name"]
		frappe.set_user("Administrator")
		return name

	def _approve(self, name) -> dict:
		frappe.set_user(MANAGER_USER)
		result = approvals.act("leave", name, "approve")
		frappe.set_user("Administrator")
		return result

	def _notification(self, doc, to_user) -> str:
		name = frappe.get_value(
			PWA, {"reference_document_name": doc, "to_user": to_user}, "name", order_by="creation desc"
		)
		return str(name) if name else None

	def _error_logs(self) -> set[str]:
		return set(frappe.get_all("Error Log", pluck="name"))

	# --- queueing (R7)

	def test_enqueue_after_commit(self):
		self._device(EMPLOYEE_USER)
		name = self._apply()
		with FakeRelay(), _enqueue_spy() as calls:
			self._approve(name)
			self.assertEqual(calls, [])  # nothing before the commit
			self.assertEqual(len(_pending_push()), 1)
		nid = self._notification(name, EMPLOYEE_USER)
		self.assertTrue(nid)
		self.assertEqual(
			calls,
			[
				{
					"method": DELIVER,
					"queue": "default",
					"enqueue_after_commit": False,
					"job_id": f"hr_api_push_{nid}",
					"deduplicate": True,
					"notification": nid,
				}
			],
		)

	def test_enqueue_is_queued_after_commit(self):
		# The real frappe.enqueue, called by our after-commit callback: nothing is queued before.
		self._device(EMPLOYEE_USER)
		jobs = "frappe.utils.background_jobs"
		with (
			FakeRelay(),
			patch(f"{jobs}.get_queue") as get_queue,
			patch(f"{jobs}.get_job", return_value=None) as get_job,
			patch(f"{jobs}._check_queue_size"),
		):
			nid = self._row(EMPLOYEE_USER)
			get_queue.assert_not_called()
			self.assertEqual(_commit_push(), 1)
		get_job.assert_called_once()  # deduplicated by job id
		kwargs = get_queue.return_value.enqueue_call.call_args.kwargs
		self.assertTrue(kwargs["job_id"].endswith(f"hr_api_push_{nid}"))
		self.assertEqual(kwargs["kwargs"]["method"], DELIVER)
		self.assertEqual(kwargs["kwargs"]["kwargs"], {"notification": nid})
		self.assertEqual(get_queue.call_args.args[0], "default")  # `short` stays Frappe's

	def test_enqueue_failure_at_commit_never_raises(self):
		# Redis down when the commit runs the callback: logged, never raised (the decision has
		# committed; an exception here would turn it into an error response), no Error Log.
		self._device(EMPLOYEE_USER)
		with FakeRelay():
			nid = self._row(EMPLOYEE_USER)
		before = self._error_logs()
		logger = MagicMock()
		with (
			patch.object(frappe, "enqueue", side_effect=ConnectionError(f"redis down {MARKER}")),
			patch.object(sender.frappe, "logger", return_value=logger) as get_logger,
		):
			self.assertEqual(_commit_push(), 1)
		get_logger.assert_called_with("future.mobile")
		logger.error.assert_called_once_with(f"Push {nid} not queued: ConnectionError")
		self.assertEqual(self._error_logs(), before)

	def test_unconfigured_never_enqueues(self):
		self._device(EMPLOYEE_USER)
		self._device(MANAGER_USER)
		before = self._error_logs()
		with _enqueue_spy() as calls:
			self._approve(self._apply())
		self.assertEqual(calls, [])
		self.assertEqual(self._error_logs(), before)

	def test_no_device_no_enqueue(self):
		# salim's device does not make fatma's notification deliverable; nor does her revoked session.
		self._device(MANAGER_USER)
		revoked = self._session(EMPLOYEE_USER)
		self._device(EMPLOYEE_USER, session=revoked)
		frappe.db.set_value(TOKEN, revoked.name, "status", "Revoked")
		name = self._apply()
		with FakeRelay() as relay, _enqueue_spy() as calls:
			self._approve(name)
		self.assertEqual(calls, [])
		self.assertEqual(relay.sends, [])

	# --- delivery

	def test_push_text_in_recipient_language(self):
		self._set_language(EMPLOYEE_USER, "ar")
		self._device(EMPLOYEE_USER)
		self._device(MANAGER_USER)
		frappe.local.lang = "en"
		with FakeRelay() as relay, _enqueue_spy(run_now=True):
			name = self._apply()
			_commit_push()
			self.assertEqual(
				[(s["tokens"], s["title"], s["body"]) for s in relay.sends],
				[([f"sealed:{MANAGER_USER}:1"], "New leave request", "Tap to see the details.")],
			)
			relay.sends.clear()
			self._approve(name)
		self.assertEqual(
			[(s["tokens"], s["title"], s["body"]) for s in relay.sends],
			[([f"sealed:{EMPLOYEE_USER}:1"], "تمت الموافقة على طلب الإجازة", "اضغط لعرض التفاصيل.")],
		)
		self.assertEqual(frappe.local.lang, "en")  # the request's own language is untouched

	def test_payload_has_only_ids(self):
		self._device(EMPLOYEE_USER)
		name = self._apply()
		with FakeRelay() as relay, _enqueue_spy(run_now=True):
			self._approve(name)
		nid = self._notification(name, EMPLOYEE_USER)
		(send,) = relay.sends
		self.assertEqual(
			send["data"],
			{
				"v": "1",
				"site": "site-a",
				"user": user_tag("site-a", EMPLOYEE_USER),
				"nid": nid,
				"event": "request_approved",
				"kind": "leave",
				"doc": name,
			},
		)
		self.assertEqual(set(send["data"]), DATA_KEYS)
		self.assertTrue(all(isinstance(v, str) for v in send["data"].values()))
		self.assertEqual(send["collapse_key"], f"leave:{name}")
		for text in (send["title"], send["body"]):
			self.assertNotIn(name, text)
			self.assertNotIn("Salim", text)
		# The same event and kind as the inbox shows for that row.
		row = frappe.db.get_value(PWA, nid, sender.ROW_FIELDS, as_dict=True)
		self.assertEqual(render.event_and_kind(row), ("request_approved", "leave"))

	def test_push_data_edge_cases(self):
		base = {"name": "abc123", "to_user": EMPLOYEE_USER, "hr_api_event": "other", "message": "Hi"}
		data = sender.push_data(base, "site-a")
		self.assertEqual(set(data), DATA_KEYS)
		self.assertEqual((data["event"], data["kind"], data["doc"]), ("other", "", ""))
		# Unclassified rows are classified from the message, as the inbox does.
		unclassified = {
			**base,
			"hr_api_event": None,
			"message": "<strong>Your</strong> <strong>Leave Application</strong> X has been "
			"<strong>Rejected</strong> by <strong>S</strong>",
			"reference_document_type": "Leave Application",
			"reference_document_name": "X",
		}
		self.assertEqual(
			{k: sender.push_data(unclassified, "s")[k] for k in ("event", "kind", "doc")},
			{"event": "request_rejected", "kind": "leave", "doc": "X"},
		)
		# A request event about a kind without copy reads as "other", with its kind kept.
		advance = {
			**base,
			"hr_api_event": "request_approved",
			"reference_document_type": "Employee Advance",
			"reference_document_name": "HR-EAD-1",
		}
		# ... and, like every row the app does not route to a request, carries no document name.
		self.assertEqual(
			{k: sender.push_data(advance, "s")[k] for k in ("event", "kind", "doc")},
			{"event": "other", "kind": "advance", "doc": ""},
		)
		self.assertIsNone(sender.collapse_key("other", "advance", ""))
		for event, doctype in (("announcement", "Company"), ("other", "Leave Application")):
			row = {
				**base,
				"hr_api_event": event,
				"reference_document_type": doctype,
				"reference_document_name": "Secret Name",
			}
			self.assertEqual(sender.push_data(row, "s")["doc"], "", event)
		# A name too long for a data value is left out, never truncated.
		huge = {**unclassified, "reference_document_name": "x" * 201}
		self.assertEqual(sender.push_data(huge, "s")["doc"], "")
		self.assertEqual(
			sender.push_data({**huge, "reference_document_name": "x" * 200}, "s")["doc"], "x" * 200
		)
		# Collapse keys fit the relay's pattern: plain names as they are, others hashed.
		self.assertEqual(
			sender.collapse_key("request_new", "leave", "HR-LAP-2026-00012"), "leave:HR-LAP-2026-00012"
		)
		for doc in ("Leave 12/2026", "x" * 140, "إجازة"):
			key = sender.collapse_key("request_new", "leave", doc)
			self.assertRegex(key, COLLAPSE_KEY_PATTERN)
			self.assertTrue(key.startswith("leave:"))
			self.assertEqual(key, sender.collapse_key("request_approved", "leave", doc))
		self.assertNotEqual(
			sender.collapse_key("request_new", "leave", "a b"),
			sender.collapse_key("request_new", "leave", "a c"),
		)
		self.assertIsNone(sender.collapse_key("request_new", "leave", ""))
		self.assertIsNone(sender.collapse_key("announcement", "", "Company"))

	def test_long_doc_name_request_fits_the_relay(self):
		"""The real client's /v1/send body for a 140-character name with "/" and spaces: data values
		and collapse key within the relay's limits, the message well under its 4000 bytes."""
		doc = ("Leave / " * 18)[:140]
		self.assertEqual(len(doc), 140)
		frappe.set_user("Administrator")
		nid = (
			frappe.get_doc(
				{
					"doctype": PWA,
					"to_user": EMPLOYEE_USER,
					"from_user": MANAGER_USER,
					"message": "<strong>Your</strong> <strong>Leave Application</strong> "
					f"{doc} has been <strong>Approved</strong> by <strong>Salim</strong> ({MARKER})",
					"reference_document_type": "Leave Application",
					"reference_document_name": doc,
				}
			)
			.insert(ignore_permissions=True)
			.name
		)
		self._set_language(EMPLOYEE_USER, "ar")
		self._device(EMPLOYEE_USER)
		client = RelayClient("https://relay.example", "s" * 64, "ab" * 32)
		response = MagicMock(status_code=200)
		response.json.return_value = {"results": ["ok"]}
		with (
			patch("future.mobile.push.relay.get_relay", return_value=client),
			patch("future.mobile.push.relay.requests.post", return_value=response) as post,
		):
			self.assertEqual(sender.deliver(nid), {"sent": 1, "pruned": 0, "failed": 0})
		body = json.loads(post.call_args.kwargs["data"])
		self.assertEqual(set(body["data"]), DATA_KEYS)
		self.assertEqual(body["data"]["doc"], doc)
		self.assertTrue(all(len(v) <= 200 for v in body["data"].values()))
		self.assertRegex(body["collapse_key"], COLLAPSE_KEY_PATTERN)
		self.assertEqual(body["title"], "تمت الموافقة على طلب الإجازة")
		self.assertLess(len(post.call_args.kwargs["data"]), 2000)

	def test_prunes_dead_devices(self):
		session = self._session(EMPLOYEE_USER)
		for i in range(3):  # deliverable_devices orders by last_seen desc: device 3, 2, 1
			self._device(EMPLOYEE_USER, i + 1, session=session, last_seen=f"2026-10-01 10:0{i}:00")
		nid = self._row(EMPLOYEE_USER)
		with FakeRelay(statuses=["unregistered", "ok", "invalid"]) as relay:
			self.assertEqual(sender.deliver(nid), {"sent": 1, "pruned": 2, "failed": 0})
		self.assertEqual(relay.sends[0]["tokens"], [f"sealed:{EMPLOYEE_USER}:{i}" for i in (3, 2, 1)])
		self.assertEqual(
			frappe.get_all(DEVICE, {"user": EMPLOYEE_USER}, pluck="sealed_token"),
			[f"sealed:{EMPLOYEE_USER}:2"],
		)
		with FakeRelay(statuses=["failed"]):
			self.assertEqual(sender.deliver(nid), {"sent": 0, "pruned": 0, "failed": 1})
		self.assertEqual(frappe.db.count(DEVICE, {"user": EMPLOYEE_USER}), 1)

	def test_all_failed_prunes_nothing(self):
		"""Final review I2: a batch the relay answers "failed" for every token (an unknown seal key
		id, a relay misconfiguration) deletes no device; only unregistered and invalid prune."""
		self.assertEqual(sender.PRUNED_STATUSES, ("unregistered", "invalid"))
		session = self._session(EMPLOYEE_USER)
		for i in range(3):
			self._device(EMPLOYEE_USER, i + 1, session=session)
		nid = self._row(EMPLOYEE_USER)
		with FakeRelay(statuses=["failed"] * 3):
			self.assertEqual(sender.deliver(nid), {"sent": 0, "pruned": 0, "failed": 3})
		self.assertEqual(frappe.db.count(DEVICE, {"user": EMPLOYEE_USER}), 3)

	def test_reseal_clears_the_seal_and_keeps_the_row(self):
		"""Final review B1: "reseal" (the relay cannot open the seal with its current keys or site id)
		clears that device's seal and token hash but keeps the row; it counts as failed, is not
		pruned, never opens the breaker, and later deliveries skip the device until it registers."""
		session = self._session(EMPLOYEE_USER)
		for i in range(3):  # deliverable_devices orders by last_seen desc: device 3, 2, 1
			self._device(EMPLOYEE_USER, i + 1, session=session, last_seen=f"2026-10-01 10:0{i}:00")
		nid = self._row(EMPLOYEE_USER)
		with FakeRelay(statuses=["ok", "reseal", "invalid"]):
			self.assertEqual(sender.deliver(nid), {"sent": 1, "pruned": 1, "failed": 1})
		self.assertFalse(relay_module.breaker_open())
		rows = frappe.get_all(
			DEVICE,
			{"user": EMPLOYEE_USER},
			["sealed_token", "token_sha256", "session_hash"],
			order_by="last_seen desc",
		)
		self.assertEqual(len(rows), 2)
		self.assertEqual(
			(rows[0].sealed_token, rows[0].token_sha256),
			(f"sealed:{EMPLOYEE_USER}:3", _sha(f"fcm-{EMPLOYEE_USER}-3")),
		)
		self.assertEqual((rows[1].sealed_token, rows[1].token_sha256), (None, None))
		self.assertEqual(rows[1].session_hash, _sha(session.access_token))
		with FakeRelay() as relay:
			self.assertEqual(sender.deliver(nid), {"sent": 1, "pruned": 0, "failed": 0})
		self.assertEqual(relay.sends[0]["tokens"], [f"sealed:{EMPLOYEE_USER}:3"])

	def test_reseal_spares_a_device_sealed_again_meanwhile(self):
		self._device(EMPLOYEE_USER)
		nid = self._row(EMPLOYEE_USER)

		class Resealing(FakeRelay):
			def send(self, tokens, title, body, data, collapse_key):
				frappe.db.set_value(DEVICE, {"user": EMPLOYEE_USER}, "sealed_token", "sealed:fresh")
				return super().send(tokens, title, body, data, collapse_key)

		with Resealing(statuses=["reseal"]):
			self.assertEqual(sender.deliver(nid), {"sent": 0, "pruned": 0, "failed": 1})
		self.assertEqual(frappe.db.get_value(DEVICE, {"user": EMPLOYEE_USER}, "sealed_token"), "sealed:fresh")

	# --- retries, breaker and Error Log flood (final review I3)

	def _sleeps(self):
		return patch.object(sender.time, "sleep")

	def test_retry_honours_retry_after(self):
		self._device(EMPLOYEE_USER)
		nid = self._row(EMPLOYEE_USER)
		before = self._error_logs()
		errors = [
			RelayError("relay /v1/send: rate limited", 429, 3),
			RelayError("relay /v1/send: HTTP 503", 503),
		]
		with FakeRelay(send_errors=errors) as relay, self._sleeps() as sleep:
			self.assertEqual(sender.deliver(nid), {"sent": 1, "pruned": 0, "failed": 0})
			self.assertFalse(relay_module.breaker_open())
		self.assertEqual(relay.attempts, 3)
		self.assertEqual([c.args[0] for c in sleep.call_args_list], [3, sender.RETRY_BACKOFF[1]])
		self.assertEqual(self._error_logs(), before)

	def test_retry_is_bounded(self):
		self._device(EMPLOYEE_USER)
		nid = self._row(EMPLOYEE_USER)
		before = self._error_logs()
		limited = RelayError("relay /v1/send: rate limited, Retry-After 120", 429, 120)
		with FakeRelay(error=limited) as relay, self._sleeps() as sleep:
			self.assertEqual(sender.deliver(nid), {"sent": 0, "pruned": 0, "failed": 1})
			self.assertFalse(relay_module.breaker_open())  # a rate limit never opens it
		self.assertEqual(relay.attempts, sender.MAX_ATTEMPTS)
		self.assertEqual([c.args[0] for c in sleep.call_args_list], [sender.MAX_RETRY_WAIT] * 2)
		self.assertEqual(len(self._error_logs() - before), 1)
		# Never past the job's budget: a wait that would overrun it is not taken.
		with (
			FakeRelay(error=limited) as relay,
			self._sleeps() as sleep,
			patch.object(sender, "RETRY_BUDGET", 5),
		):
			sender.deliver(nid)
		self.assertEqual((relay.attempts, sleep.call_count), (1, 0))
		# Not retried: a 4xx other than 429, or an unreachable relay (the breaker handles it).
		for error in (
			RelayError("relay /v1/send: HTTP 401", 401),
			RelayError("relay /v1/send: ConnectTimeout"),
		):
			with FakeRelay(error=error) as relay, self._sleeps() as sleep:
				sender.deliver(nid)
				self.assertTrue(relay_module.breaker_open())
			self.assertEqual((relay.attempts, sleep.call_count), (1, 0))

	def test_outage_writes_one_error_log_and_skips_sends(self):
		"""100 notifications during an outage: one relay call, one Error Log, every push failed."""
		self._device(EMPLOYEE_USER)
		nids = [self._row(EMPLOYEE_USER) for _ in range(100)]
		before = self._error_logs()
		with FakeRelay(error=RelayError("relay /v1/send: ConnectionError")) as relay, self._sleeps():
			results = [sender.deliver(nid) for nid in nids]
			self.assertEqual(relay.attempts, 1)
			self.assertTrue(relay_module.breaker_open())
		self.assertEqual(results, [{"sent": 0, "pruned": 0, "failed": 1}] * 100)
		self.assertEqual(len(self._error_logs() - before), 1)
		self.assertEqual(frappe.db.count(DEVICE, {"user": EMPLOYEE_USER}), 1)
		# Once the breaker closes (its key expires), sends resume.
		reset_relay_guards()
		with FakeRelay() as relay:
			self.assertEqual(sender.deliver(nids[0]), {"sent": 1, "pruned": 0, "failed": 0})

	def test_rate_limited_flood_bounded(self):
		"""The review's scenario: a relay that answers 429 after 5 sends. At most one Error Log,
		at most MAX_ATTEMPTS sends and MAX_ATTEMPTS - 1 bounded waits per notification."""
		self._device(EMPLOYEE_USER)
		nids = [self._row(EMPLOYEE_USER) for _ in range(100)]
		before = self._error_logs()

		class Limited(FakeRelay):
			def send(self, tokens, title, body, data, collapse_key):
				if self.attempts >= 5:
					self.attempts += 1
					raise RelayError("relay /v1/send: rate limited, Retry-After 2", 429, 2)
				return super().send(tokens, title, body, data, collapse_key)

		with Limited() as relay, self._sleeps() as sleep:
			results = [sender.deliver(nid) for nid in nids]
		self.assertEqual(sum(r["sent"] for r in results), 5)
		self.assertEqual(sum(r["failed"] for r in results), 95)
		self.assertEqual(relay.attempts, 5 + 95 * sender.MAX_ATTEMPTS)
		self.assertEqual(sleep.call_count, 95 * (sender.MAX_ATTEMPTS - 1))
		self.assertTrue(all(c.args[0] <= sender.MAX_RETRY_WAIT for c in sleep.call_args_list))
		self.assertLessEqual(len(self._error_logs() - before), 1)

	def test_prune_spares_a_device_registered_again_meanwhile(self):
		self._device(EMPLOYEE_USER)
		nid = self._row(EMPLOYEE_USER)

		class Reregistering(FakeRelay):
			def send(self, tokens, title, body, data, collapse_key):
				frappe.db.set_value(DEVICE, {"user": EMPLOYEE_USER}, "token_sha256", _sha("fcm-new"))
				return super().send(tokens, title, body, data, collapse_key)

		with Reregistering(statuses=["unregistered"]):
			self.assertEqual(sender.deliver(nid), {"sent": 0, "pruned": 0, "failed": 0})
		self.assertEqual(frappe.db.count(DEVICE, {"user": EMPLOYEE_USER}), 1)

	def test_deliver_skips_unbound_devices(self):
		self._device(EMPLOYEE_USER, 1)
		revoked = self._session(EMPLOYEE_USER)
		self._device(EMPLOYEE_USER, 2, session=revoked)
		frappe.db.set_value(TOKEN, revoked.name, "status", "Revoked")
		other_client = self._session(EMPLOYEE_USER, client=self._other_client())
		self._device(EMPLOYEE_USER, 3, session=other_client)
		nid = self._row(EMPLOYEE_USER)
		with FakeRelay() as relay:
			self.assertEqual(sender.deliver(nid), {"sent": 1, "pruned": 0, "failed": 0})
		self.assertEqual([s["tokens"] for s in relay.sends], [[f"sealed:{EMPLOYEE_USER}:1"]])

	def test_deliver_batches_and_missing_rows(self):
		self.assertEqual(sender.deliver("no-such-notification"), {"sent": 0, "pruned": 0, "failed": 0})
		nid = self._row(EMPLOYEE_USER)
		with FakeRelay() as relay:  # no device
			self.assertEqual(sender.deliver(nid), {"sent": 0, "pruned": 0, "failed": 0})
			self.assertEqual(relay.sends, [])
		self._device(EMPLOYEE_USER)
		self.assertEqual(sender.deliver(nid), {"sent": 0, "pruned": 0, "failed": 0})  # unconfigured
		devices = [frappe._dict(name=f"d{i}", sealed_token=f"s{i}", token_sha256="x") for i in range(150)]
		with FakeRelay() as relay, patch.object(sender, "deliverable_devices", return_value=devices):
			self.assertEqual(sender.deliver(nid), {"sent": 150, "pruned": 0, "failed": 0})
		self.assertEqual([len(s["tokens"]) for s in relay.sends], [100, 50])

	def test_relay_down_does_not_block_approval(self):
		self._device(EMPLOYEE_USER)
		name = self._apply()
		before = self._error_logs()
		with FakeRelay(error="relay /v1/send: HTTP 503") as relay, _enqueue_spy(run_now=True) as calls:
			result = self._approve(name)
		self.assertEqual((result["status"], result["docstatus"]), ("Approved", 1))
		self.assertEqual(frappe.db.get_value("Leave Application", name, "docstatus"), 1)
		self.assertEqual(len(calls), 1)
		self.assertEqual(relay.sends, [])
		new = self._error_logs() - before
		self.assertEqual(len(new), 1)
		log = frappe.get_doc("Error Log", new.pop())
		self.assertEqual(log.method, "Future Connect push delivery")
		self.assertEqual(log.error, "relay /v1/send: HTTP 503")
		self.assertEqual((log.reference_doctype, log.reference_name), (PWA, calls[0]["notification"]))
		# The device stays: a relay outage says nothing about it.
		self.assertEqual(frappe.db.count(DEVICE, {"user": EMPLOYEE_USER}), 1)
		with FakeRelay(error="relay /v1/send: HTTP 503"):
			self.assertEqual(sender.deliver(calls[0]["notification"]), {"sent": 0, "pruned": 0, "failed": 1})

	def test_queue_failure_does_not_block_approval(self):
		self._device(EMPLOYEE_USER)
		name = self._apply()
		before = self._error_logs()
		with FakeRelay(), patch.object(sender, "deliverable_devices", side_effect=RuntimeError("boom")):
			result = self._approve(name)
		self.assertEqual((result["status"], result["docstatus"]), ("Approved", 1))
		self.assertEqual(_pending_push(), [])
		new = self._error_logs() - before
		self.assertEqual(len(new), 1)
		log = frappe.get_doc("Error Log", new.pop())
		self.assertEqual(log.method, "Future Connect push not queued")
		self.assertEqual(log.reference_name, self._notification(name, EMPLOYEE_USER))

	def test_announcement_push(self):
		self._device(EMPLOYEE_USER)
		with FakeRelay() as relay, _enqueue_spy(run_now=True) as calls:
			frappe.get_doc(
				{
					"doctype": LOG,
					"type": "Alert",
					"for_user": EMPLOYEE_USER,
					"from_user": "Administrator",
					"subject": f"<b>Office closed</b> Thursday ({MARKER})",
					"document_type": "Leave Type",
					"document_name": COMPANY,
				}
			).insert(ignore_permissions=True)
		self.assertEqual(len(calls), 1)
		(send,) = relay.sends
		self.assertEqual(
			(send["title"], send["body"]), ("New announcement", "Open Future Connect to read it.")
		)
		self.assertEqual(
			{k: send["data"][k] for k in ("event", "kind", "doc")},
			{"event": "announcement", "kind": "", "doc": ""},
		)
		self.assertIsNone(send["collapse_key"])
		# Neither the Alert's text nor its document's name leaves the site.
		self.assertEqual(frappe.db.get_value(PWA, send["data"]["nid"], "reference_document_name"), COMPANY)
		sent = json.dumps(send, ensure_ascii=False)
		self.assertNotIn("Office", sent)
		self.assertNotIn(COMPANY, sent)

	# --- helpers

	def _row(self, to_user) -> str:
		return str(
			frappe.get_doc(
				{
					"doctype": PWA,
					"to_user": to_user,
					"from_user": "Administrator",
					"message": f"Hello ({MARKER})",
				}
			)
			.insert(ignore_permissions=True)
			.name
		)

	def _other_client(self) -> str:
		from future.mobile.tests.test_auth import _other_client

		return _other_client()
