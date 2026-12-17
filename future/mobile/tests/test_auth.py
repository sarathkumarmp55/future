from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, now_datetime

from future.mobile.auth import (
	CLIENT_APP_NAME,
	DEFAULT_REDIRECT_URI,
	ESS_REDIRECT_URI,
	LEGACY_REDIRECT_URIS,
	ensure_oauth_client,
	ensure_refresh_token_index,
	expire_idle_mobile_tokens,
	get_oauth_client_id,
	social_login_enabled,
)
from future.mobile.tests import seed

OTHER_APP_NAME = "hr_api test: other OAuth client"


def _make_token(client: str) -> "frappe.model.document.Document":
	return frappe.get_doc(
		{
			"doctype": "OAuth Bearer Token",
			"client": client,
			"user": seed.EMPLOYEE_USER,
			"scopes": "all",
			"access_token": frappe.generate_hash(length=30),
			"refresh_token": frappe.generate_hash(length=30),
			"expires_in": 3600,
		}
	).insert(ignore_permissions=True)


def _social_key(provider_name: str, enabled: int) -> "frappe.model.document.Document":
	return frappe.get_doc(
		{
			"doctype": "Social Login Key",
			"provider_name": provider_name,
			"social_login_provider": "Custom",
			"enable_social_login": enabled,
			"client_id": "test-client-id",
			"client_secret": "test-client-secret",
			"authorize_url": "https://idp.example/authorize",
			"access_token_url": "https://idp.example/token",
			"redirect_url": "/api/method/frappe.integrations.oauth2_logins.custom/" + provider_name,
		}
	).insert(ignore_permissions=True)


def _status(token) -> str:
	return frappe.db.get_value("OAuth Bearer Token", token.name, "status")


def _other_client() -> str:
	if name := frappe.db.get_value("OAuth Client", {"app_name": OTHER_APP_NAME}):
		return name
	return (
		frappe.get_doc(
			{
				"doctype": "OAuth Client",
				"app_name": OTHER_APP_NAME,
				"scopes": "all",
				"default_redirect_uri": "com.example.other://oauth",
				"grant_type": "Authorization Code",
				"response_type": "Code",
			}
		)
		.insert(ignore_permissions=True)
		.name
	)


class TestOAuthClient(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		seed.run()
		cls.client_id = ensure_oauth_client()

	def tearDown(self):
		frappe.form_dict.clear()
		frappe.set_user("Administrator")

	def test_ensure_is_idempotent(self):
		first = ensure_oauth_client()
		second = ensure_oauth_client()
		self.assertTrue(first)
		self.assertEqual(first, second)
		self.assertEqual(get_oauth_client_id(), first)
		self.assertEqual(frappe.db.count("OAuth Client", {"app_name": CLIENT_APP_NAME}), 1)

		client = frappe.get_doc("OAuth Client", first)
		self.assertEqual(client.client_id, first)
		self.assertEqual(client.scopes, "all")
		self.assertEqual(client.default_redirect_uri, "in.edfuture.hr://oauth")
		self.assertEqual(client.grant_type, "Authorization Code")
		self.assertEqual(client.response_type, "Code")
		self.assertEqual(client.skip_authorization, int(social_login_enabled()))

	def test_ensure_oauth_client_creates_code_flow_client(self):
		# Delete the site's client inside a savepoint, so the real one is back after the test.
		frappe.db.savepoint("code_flow_client")
		self.addCleanup(frappe.db.rollback, save_point="code_flow_client")
		frappe.delete_doc("OAuth Client", self.client_id, force=True, ignore_permissions=True)
		client_id = ensure_oauth_client()
		self.assertNotEqual(client_id, self.client_id)
		client = frappe.get_doc("OAuth Client", client_id)
		self.assertEqual(client.grant_type, "Authorization Code")
		self.assertEqual(client.response_type, "Code")
		self.assertEqual(client.skip_authorization, int(social_login_enabled()))
		self.assertEqual(client.default_redirect_uri, DEFAULT_REDIRECT_URI)
		self.assertEqual(client.redirect_uris, f"{DEFAULT_REDIRECT_URI} {ESS_REDIRECT_URI}")

	def test_ensure_oauth_client_updates_existing(self):
		frappe.db.savepoint("updates_existing")
		self.addCleanup(frappe.db.rollback, save_point="updates_existing")
		_social_key("Test IdP Update", 1)
		frappe.db.set_value(
			"OAuth Client",
			self.client_id,
			{
				"skip_authorization": 0,
				"redirect_uris": "https://x.example/cb",
				"grant_type": "Implicit",
				"response_type": "Token",
			},
		)
		self.assertEqual(ensure_oauth_client(), self.client_id)
		client = frappe.get_doc("OAuth Client", self.client_id)
		self.assertEqual(client.skip_authorization, 1)
		self.assertEqual(client.grant_type, "Authorization Code")
		self.assertEqual(client.response_type, "Code")
		# Space-joined: Frappe's OAuth validator splits redirect_uris on get_url_delimiter() (" ").
		self.assertEqual(
			client.redirect_uris, f"https://x.example/cb {DEFAULT_REDIRECT_URI} {ESS_REDIRECT_URI}"
		)

	def test_ensure_oauth_client_drops_the_legacy_redirect_uri(self):
		"""The ported app's old scheme goes; an admin's own URI stays."""
		frappe.db.savepoint("legacy_uri")
		self.addCleanup(frappe.db.rollback, save_point="legacy_uri")
		frappe.db.set_value(
			"OAuth Client",
			self.client_id,
			"redirect_uris",
			f"{LEGACY_REDIRECT_URIS[0]} https://x.example/cb",
		)
		ensure_oauth_client()
		client = frappe.get_doc("OAuth Client", self.client_id)
		self.assertEqual(
			client.redirect_uris, f"https://x.example/cb {DEFAULT_REDIRECT_URI} {ESS_REDIRECT_URI}"
		)
		self.assertEqual(client.default_redirect_uri, "in.edfuture.hr://oauth")

	def test_ensure_oauth_client_normalises_newline_joined_uris(self):
		"""A value joined with newlines (as an earlier hr_api wrote it) is rewritten space-joined."""
		frappe.db.set_value(
			"OAuth Client",
			self.client_id,
			"redirect_uris",
			f"https://x.example/cb\n{DEFAULT_REDIRECT_URI}\r\n https://y.example/cb \n",
		)
		ensure_oauth_client()
		self.assertEqual(
			frappe.db.get_value("OAuth Client", self.client_id, "redirect_uris"),
			f"https://x.example/cb {DEFAULT_REDIRECT_URI} https://y.example/cb {ESS_REDIRECT_URI}",
		)

	def test_ensure_oauth_client_adds_ess_uri_idempotent_keeps_admin_uris(self):
		frappe.db.savepoint("ess_uri")
		self.addCleanup(frappe.db.rollback, save_point="ess_uri")
		frappe.db.set_value(
			"OAuth Client",
			self.client_id,
			"redirect_uris",
			f"https://x.example/cb {DEFAULT_REDIRECT_URI}",
		)
		ensure_oauth_client()
		expected = f"https://x.example/cb {DEFAULT_REDIRECT_URI} {ESS_REDIRECT_URI}"
		client = frappe.get_doc("OAuth Client", self.client_id)
		self.assertEqual(client.redirect_uris, expected)
		self.assertEqual(client.default_redirect_uri, DEFAULT_REDIRECT_URI)
		self.assertEqual(frappe.db.count("OAuth Client", {"app_name": CLIENT_APP_NAME}), 1)
		before = client.modified
		ensure_oauth_client()
		client.reload()
		self.assertEqual(client.redirect_uris, expected)
		self.assertEqual(client.modified, before)

	def test_ensure_oauth_client_idempotent(self):
		ensure_oauth_client()
		before = frappe.db.get_value("OAuth Client", self.client_id, "modified")
		ensure_oauth_client()
		self.assertEqual(frappe.db.get_value("OAuth Client", self.client_id, "modified"), before)

	# --- Skip Authorization follows the site's enabled social logins

	def _consent_skipped(self) -> int:
		return frappe.db.get_value("OAuth Client", self.client_id, "skip_authorization")

	def _without_enabled_keys(self):
		"""Inside a savepoint rolled back after the test: no enabled Social Login Key."""
		frappe.db.savepoint("consent_skip")
		self.addCleanup(frappe.db.rollback, save_point="consent_skip")
		frappe.db.set_value("Social Login Key", {"enable_social_login": 1}, "enable_social_login", 0)
		ensure_oauth_client()

	def test_consent_page_shown_without_social_login(self):
		self._without_enabled_keys()
		self.assertFalse(social_login_enabled())
		self.assertEqual(self._consent_skipped(), 0)
		_social_key("Test IdP Disabled", 0)
		self.assertEqual(self._consent_skipped(), 0)

	def test_enabling_a_key_skips_consent_and_disabling_the_last_restores_it(self):
		self._without_enabled_keys()
		first = _social_key("Test IdP One", 1)
		self.assertEqual(self._consent_skipped(), 1)
		second = _social_key("Test IdP Two", 1)
		first.enable_social_login = 0
		first.save(ignore_permissions=True)
		self.assertEqual(self._consent_skipped(), 1)  # the second is still enabled
		second.enable_social_login = 0
		second.save(ignore_permissions=True)
		self.assertEqual(self._consent_skipped(), 0)
		first.enable_social_login = 1
		first.save(ignore_permissions=True)
		self.assertEqual(self._consent_skipped(), 1)

	def test_deleting_the_last_enabled_key_restores_consent(self):
		self._without_enabled_keys()
		key = _social_key("Test IdP Gone", 1)
		self.assertEqual(self._consent_skipped(), 1)
		frappe.delete_doc("Social Login Key", key.name, force=True, ignore_permissions=True)
		self.assertEqual(self._consent_skipped(), 0)

	def test_ensure_oauth_client_resyncs_consent_skip(self):
		"""install/migrate bring a hand-edited flag back in line with the keys."""
		self._without_enabled_keys()
		frappe.db.set_value("OAuth Client", self.client_id, "skip_authorization", 1)
		ensure_oauth_client()
		self.assertEqual(self._consent_skipped(), 0)
		_social_key("Test IdP Sync", 1)
		frappe.db.set_value("OAuth Client", self.client_id, "skip_authorization", 0)
		ensure_oauth_client()
		self.assertEqual(self._consent_skipped(), 1)

	def test_refresh_revokes_previous(self):
		a = _make_token(self.client_id)
		frappe.form_dict.update(grant_type="refresh_token", refresh_token=a.refresh_token)
		b = _make_token(self.client_id)
		self.assertEqual(_status(a), "Revoked")
		self.assertEqual(_status(b), "Active")

	def test_password_grant_revokes_nothing(self):
		a = _make_token(self.client_id)
		frappe.form_dict.update(grant_type="password", refresh_token=a.refresh_token)
		b = _make_token(self.client_id)
		self.assertEqual(_status(a), "Active")
		self.assertEqual(_status(b), "Active")

	def test_other_client_untouched(self):
		other = _other_client()
		a = _make_token(other)
		frappe.form_dict.update(grant_type="refresh_token", refresh_token=a.refresh_token)
		b = _make_token(other)
		self.assertEqual(_status(a), "Active")
		self.assertEqual(_status(b), "Active")

	def test_our_token_refreshed_via_other_client_is_revoked(self):
		# Frappe does not bind a refresh token to its client: rotation must not be
		# bypassable by presenting our refresh token with another client_id.
		a = _make_token(self.client_id)
		frappe.form_dict.update(grant_type="refresh_token", refresh_token=a.refresh_token)
		b = _make_token(_other_client())
		self.assertEqual(_status(a), "Revoked")
		self.assertEqual(_status(b), "Active")

	def test_other_clients_token_refreshed_via_our_client_is_untouched(self):
		a = _make_token(_other_client())
		frappe.form_dict.update(grant_type="refresh_token", refresh_token=a.refresh_token)
		b = _make_token(self.client_id)
		self.assertEqual(_status(a), "Active")
		self.assertEqual(_status(b), "Active")

	def test_refresh_without_refresh_token_is_noop(self):
		a = _make_token(self.client_id)
		for form in ({"grant_type": "refresh_token"}, {"grant_type": "refresh_token", "refresh_token": ""}):
			frappe.form_dict.clear()
			frappe.form_dict.update(form)
			b = _make_token(self.client_id)
			self.assertEqual(_status(b), "Active")
		self.assertEqual(_status(a), "Active")

	def test_superseded_token_already_revoked_raises(self):
		# Simulates losing a concurrent-refresh race: the other request already
		# revoked the row this refresh is superseding.
		a = _make_token(self.client_id)
		frappe.db.set_value("OAuth Bearer Token", a.name, "status", "Revoked")
		frappe.form_dict.update(grant_type="refresh_token", refresh_token=a.refresh_token)
		with self.assertRaises(frappe.AuthenticationError):
			_make_token(self.client_id)


class TestHardeningPatches(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.client_id = ensure_oauth_client()

	def test_patch_clears_skip_authorization(self):
		from future.patches.mobile import oauth_client_no_skip_auth

		frappe.db.set_value("OAuth Client", self.client_id, "skip_authorization", 1)
		oauth_client_no_skip_auth.execute()
		self.assertEqual(frappe.db.get_value("OAuth Client", self.client_id, "skip_authorization"), 0)

	def test_patch_without_client_is_noop(self):
		from future.patches.mobile import oauth_client_no_skip_auth

		# The client exists but under another app_name: the patch must not find or touch it.
		frappe.db.set_value("OAuth Client", self.client_id, {"app_name": "renamed", "skip_authorization": 1})
		try:
			self.assertIsNone(get_oauth_client_id())
			oauth_client_no_skip_auth.execute()  # no exception
			self.assertEqual(frappe.db.get_value("OAuth Client", self.client_id, "skip_authorization"), 1)
		finally:
			frappe.db.set_value(
				"OAuth Client", self.client_id, {"app_name": CLIENT_APP_NAME, "skip_authorization": 0}
			)

	def test_creating_client_logs_client_id_not_secret(self):
		frappe.db.set_value("OAuth Client", self.client_id, "app_name", "renamed")
		try:
			with patch("future.mobile.auth.frappe.logger") as logger:
				new_id = ensure_oauth_client()
			message = logger.return_value.info.call_args[0][0]
			self.assertIn(new_id, message)
			secret = frappe.db.get_value("OAuth Client", new_id, "client_secret")
			if secret:
				self.assertNotIn(secret, message)
		finally:
			frappe.delete_doc("OAuth Client", new_id, force=True, ignore_permissions=True)
			frappe.db.set_value("OAuth Client", self.client_id, "app_name", CLIENT_APP_NAME)


TOKEN_TABLE = "tabOAuth Bearer Token"
REFRESH_TOKEN_INDEX = "refresh_token_index"


def _has_refresh_token_index() -> bool:
	return bool(frappe.db.has_index(TOKEN_TABLE, REFRESH_TOKEN_INDEX))


def _ensure_index_as_after_migrate() -> None:
	# after_migrate runs with in_migrate set, so add_index creates no Property Setter.
	frappe.flags.in_migrate = True
	try:
		ensure_refresh_token_index()
	finally:
		frappe.flags.in_migrate = False


class TestRefreshTokenIndex(IntegrationTestCase):
	"""Own class on purpose: DROP/ADD INDEX are DDL and commit the open transaction, so this
	class creates no test data that a commit could leak."""

	def test_hooks_register_index(self):
		for hook in ("after_install", "after_migrate"):
			self.assertIn(
				"future.mobile.auth.ensure_refresh_token_index", frappe.get_hooks(hook, app_name="future")
			)

	def test_ensure_recreates_dropped_index(self):
		# Always leave the site with its index, whatever happens below.
		self.addCleanup(_ensure_index_as_after_migrate)

		frappe.db.sql_ddl(f"ALTER TABLE `{TOKEN_TABLE}` DROP INDEX IF EXISTS `{REFRESH_TOKEN_INDEX}`")
		self.assertFalse(_has_refresh_token_index())

		_ensure_index_as_after_migrate()
		self.assertTrue(_has_refresh_token_index())

		_ensure_index_as_after_migrate()  # idempotent when present
		self.assertTrue(_has_refresh_token_index())

	def test_index_patch_calls_ensure(self):
		from future.patches.mobile import index_oauth_refresh_token

		with patch("future.patches.mobile.index_oauth_refresh_token.ensure_refresh_token_index") as ensure:
			index_oauth_refresh_token.execute()
		ensure.assert_called_once_with()


def _age(token, days: int) -> None:
	frappe.db.set_value(
		"OAuth Bearer Token",
		token.name,
		"creation",
		add_to_date(now_datetime(), days=-days),
		update_modified=False,
	)


class TestIdleTokenExpiry(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		seed.run()
		cls.client_id = ensure_oauth_client()

	def tearDown(self):
		frappe.form_dict.clear()

	def _expected_count(self, days: int) -> int:
		return frappe.db.count(
			"OAuth Bearer Token",
			{
				"status": "Active",
				"client": self.client_id,
				"creation": ("<", add_to_date(now_datetime(), days=-days)),
			},
		)

	def test_scheduled_daily(self):
		self.assertIn(
			"future.mobile.auth.expire_idle_mobile_tokens",
			frappe.get_hooks("scheduler_events", app_name="future").get("daily", []),
		)

	def test_revokes_only_idle_active_mobile_tokens(self):
		idle = _make_token(self.client_id)
		_age(idle, 31)
		fresh = _make_token(self.client_id)
		other_idle = _make_token(_other_client())
		_age(other_idle, 31)
		revoked_idle = _make_token(self.client_id)
		frappe.db.set_value("OAuth Bearer Token", revoked_idle.name, "status", "Revoked")
		_age(revoked_idle, 31)

		expected = self._expected_count(30)
		self.assertGreaterEqual(expected, 1)
		self.assertEqual(expire_idle_mobile_tokens(), expected)

		self.assertEqual(_status(idle), "Revoked")
		self.assertEqual(_status(fresh), "Active")
		self.assertEqual(_status(other_idle), "Active")
		self.assertEqual(_status(revoked_idle), "Revoked")
		self.assertEqual(expire_idle_mobile_tokens(), 0)

	def test_days_sets_the_cutoff(self):
		token = _make_token(self.client_id)
		_age(token, 10)
		expire_idle_mobile_tokens()
		self.assertEqual(_status(token), "Active")
		expire_idle_mobile_tokens(days=7)
		self.assertEqual(_status(token), "Revoked")

	def test_logs_count_not_tokens(self):
		token = _make_token(self.client_id)
		_age(token, 31)
		with patch("future.mobile.auth.frappe.logger") as logger:
			count = expire_idle_mobile_tokens()
		message = logger.return_value.info.call_args[0][0]
		self.assertIn(str(count), message)
		self.assertNotIn(token.access_token, message)
		self.assertNotIn(token.refresh_token, message)
