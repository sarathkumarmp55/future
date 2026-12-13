"""Plan 5 Task 8: hr_api's RelayClient and sender against the real relay (~/crenya-push-relay) and
its fake FCM server, both on this machine. Skipped unless HR_API_RELAY_CONTRACT_URL is set:

    HR_API_RELAY_CONTRACT_URL=http://127.0.0.1:8787      # the relay
    HR_API_RELAY_CONTRACT_SITE=hr.local                  # a site id in RELAY_SITES_JSON
    HR_API_RELAY_CONTRACT_KEY=<64 hex>                   # that site's key
    HR_API_RELAY_CONTRACT_JSONL=/scratch/fake_fcm.jsonl  # the fake FCM server's --out file

The relay's README ("Run locally") starts both servers. The JSON-lines file holds raw device tokens:
keep it in a scratch folder."""

import hashlib
import json
import os
import unittest
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from future.mobile.auth import ensure_oauth_client
from future.mobile.push import sender
from future.mobile.push.devices import DEVICE
from future.mobile.push.relay import RelayClient
from future.mobile.tests.seed import EMPLOYEE_USER, MANAGER_USER, run

URL = os.environ.get("HR_API_RELAY_CONTRACT_URL")
PWA = "PWA Notification"
MARKER = "hr_api relay contract test"


def _sha(value: str) -> str:
	return hashlib.sha256(value.encode()).hexdigest()


@unittest.skipUnless(URL, "HR_API_RELAY_CONTRACT_URL is not set (needs the local relay and fake FCM)")
class TestRelayContract(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		run()
		cls.client_id = ensure_oauth_client()

	def setUp(self):
		frappe.set_user("Administrator")
		self.language = frappe.db.get_value("User", EMPLOYEE_USER, "language")
		frappe.db.set_value("User", EMPLOYEE_USER, "language", "ar")
		frappe.clear_document_cache("User", EMPLOYEE_USER)
		frappe.db.delete(DEVICE)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.set_value("User", EMPLOYEE_USER, "language", self.language)
		frappe.clear_document_cache("User", EMPLOYEE_USER)
		frappe.db.delete(DEVICE)
		frappe.db.delete(PWA, {"message": ("like", f"%{MARKER}%")})

	def test_relay_contract(self):
		with patch.dict(frappe.conf, {"developer_mode": 1}):  # the local relay is plain HTTP on 127.0.0.1
			client = RelayClient(
				URL, os.environ["HR_API_RELAY_CONTRACT_SITE"], os.environ["HR_API_RELAY_CONTRACT_KEY"]
			)
		session = frappe.get_doc(
			{
				"doctype": "OAuth Bearer Token",
				"client": self.client_id,
				"user": EMPLOYEE_USER,
				"scopes": "all",
				"access_token": frappe.generate_hash(length=30),
				"refresh_token": frappe.generate_hash(length=30),
				"expires_in": 3600,
			}
		).insert(ignore_permissions=True)
		suffix = frappe.generate_hash(length=12)
		live = f"contract-{suffix}"
		dead = [f"unregistered-{suffix}", f"invalid-{suffix}"]
		for i, fcm in enumerate([live, *dead]):
			sealed = client.seal(fcm)
			self.assertTrue(sealed.startswith("s1."))
			self.assertNotIn(fcm, sealed)
			frappe.get_doc(
				{
					"doctype": DEVICE,
					"device_id": f"{i + 1:032x}",
					"user": EMPLOYEE_USER,
					"platform": "android",
					"sealed_token": sealed,
					"token_sha256": _sha(fcm),
					"session_hash": _sha(session.access_token),
					"last_seen": f"2026-10-01 10:0{9 - i}:00",
				}
			).insert(ignore_permissions=True)
		# Sealed under a seal key id the relay does not have (a retired kid): "reseal", so the row is
		# kept with its seal cleared for the next register to seal again (final review B1).
		retired = "s1.k9." + "A" * 60
		frappe.get_doc(
			{
				"doctype": DEVICE,
				"device_id": f"{9:032x}",
				"user": EMPLOYEE_USER,
				"platform": "ios",
				"sealed_token": retired,
				"token_sha256": _sha(f"retired-{suffix}"),
				"session_hash": _sha(session.access_token),
				"last_seen": "2026-10-01 09:00:00",
			}
		).insert(ignore_permissions=True)

		# A 140-character name the collapse-key pattern refuses (spaces and "/"): hashed, and the
		# whole message stays inside the relay's validation.
		doc = ("Leave / " * 18)[:140]
		nid = str(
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
		with patch("future.mobile.push.relay.get_relay", return_value=client):
			self.assertEqual(sender.deliver(nid), {"sent": 1, "pruned": 2, "failed": 1})
		rows = frappe.get_all(
			DEVICE,
			{"user": EMPLOYEE_USER},
			["device_id", "sealed_token", "token_sha256"],
			order_by="device_id",
		)
		self.assertEqual(
			[(r.device_id, r.token_sha256, bool(r.sealed_token)) for r in rows],
			[(f"{1:032x}", _sha(live), True), (f"{9:032x}", None, False)],
		)

		with open(os.environ["HR_API_RELAY_CONTRACT_JSONL"], encoding="utf-8") as f:
			records = [json.loads(line) for line in f if line.strip()]
		(record,) = [r for r in records if r["body"]["message"]["token"] == live]
		message = record["body"]["message"]
		self.assertEqual(record["status"], 200)
		self.assertEqual(
			message["notification"],
			{"title": "تمت الموافقة على طلب الإجازة", "body": "اضغط لعرض التفاصيل."},
		)
		row = frappe.db.get_value(PWA, nid, sender.ROW_FIELDS, as_dict=True)
		self.assertEqual(message["data"], sender.push_data(row, client.site_id))
		key = sender.collapse_key("request_approved", "leave", doc)
		self.assertEqual(message["apns"]["headers"]["apns-collapse-id"], key)
		self.assertEqual(message["android"]["notification"]["tag"], key)
		self.assertNotIn(doc, json.dumps(message["notification"], ensure_ascii=False))
