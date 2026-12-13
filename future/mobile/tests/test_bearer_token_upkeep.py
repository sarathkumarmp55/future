"""Plan 5 final review I4: OAuth Bearer Token is indexed on (user, status) for push deliverability,
and the mobile app's long-revoked tokens are purged daily (only that client's, in batches), without
changing what a refresh does."""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, now_datetime

from future.mobile import auth
from future.mobile.auth import ensure_oauth_client, ensure_session_index, purge_revoked_mobile_tokens
from future.mobile.push.devices import active_session_hashes, sha256_hex
from future.mobile.tests.seed import EMPLOYEE_USER, run
from future.mobile.tests.test_auth import _other_client

TOKEN = "OAuth Bearer Token"
TABLE = f"tab{TOKEN}"


class TestBearerTokenUpkeep(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		run()
		cls.client_id = ensure_oauth_client()

	def setUp(self):
		frappe.set_user("Administrator")
		frappe.form_dict.clear()

	def tearDown(self):
		frappe.form_dict.clear()

	def _token(self, status="Active", days_old=0, client=None):
		doc = frappe.get_doc(
			{
				"doctype": TOKEN,
				"client": client or self.client_id,
				"user": EMPLOYEE_USER,
				"scopes": "all",
				"access_token": frappe.generate_hash(length=30),
				"refresh_token": frappe.generate_hash(length=30),
				"expires_in": 3600,
				"status": status,
			}
		).insert(ignore_permissions=True)
		if days_old:
			when = add_to_date(now_datetime(), days=-days_old)
			frappe.db.sql(
				f"update `{TABLE}` set creation=%s, modified=%s where name=%s", (when, when, doc.name)
			)
		return doc

	def test_session_index(self):
		ensure_session_index()
		ensure_session_index()  # idempotent
		self.assertTrue(frappe.db.has_index(TABLE, "user_status_index"))
		columns = [
			row.Column_name
			for row in frappe.db.sql(
				f"show index from `{TABLE}` where Key_name='user_status_index'", as_dict=True
			)
		]
		self.assertEqual(columns, ["user", "status"])
		# The deliverability query can use it.
		plan = frappe.db.sql(
			f"explain select name from `{TABLE}` where user=%s and status='Active' and client=%s",
			(EMPLOYEE_USER, self.client_id),
			as_dict=True,
		)
		self.assertIn("user_status_index", plan[0].possible_keys or "")

	def test_purge_only_old_revoked_mobile_rows(self):
		old_revoked = [self._token("Revoked", days_old=40) for _ in range(5)]
		recent_revoked = self._token("Revoked", days_old=5)
		old_active = self._token("Active", days_old=40)
		other_client = self._token("Revoked", days_old=40, client=_other_client())
		with patch.object(auth, "PURGE_BATCH", 2):  # several batches
			deleted = purge_revoked_mobile_tokens()
		self.assertGreaterEqual(deleted, 5)
		for doc in old_revoked:
			self.assertFalse(frappe.db.exists(TOKEN, doc.name))
		for doc in (recent_revoked, old_active, other_client):
			self.assertTrue(frappe.db.exists(TOKEN, doc.name), doc.status)
		self.assertEqual(purge_revoked_mobile_tokens(), 0)  # idempotent

	def test_refresh_with_a_purged_token_is_untouched(self):
		"""revoke_superseded_token finds no row for a purged refresh token and does nothing (Frappe
		has already refused it: it refreshes only an Active row); an Active session is unaffected."""
		purged = self._token("Revoked", days_old=40)
		active = self._token("Active")
		purge_revoked_mobile_tokens()
		self.assertFalse(frappe.db.exists(TOKEN, purged.name))
		new = self._token("Active")
		frappe.form_dict.update({"grant_type": "refresh_token", "refresh_token": purged.refresh_token})
		auth.revoke_superseded_token(new)
		self.assertEqual(frappe.db.get_value(TOKEN, active.name, "status"), "Active")
		self.assertIn(sha256_hex(active.name), active_session_hashes(EMPLOYEE_USER))
