from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from werkzeug.test import Client, EnvironBuilder
from werkzeug.wrappers import Request, Response

from future.mobile.connect import gate, policies
from future.mobile.connect.context import clear_settings_cache
from future.mobile.tests import seed

LEAVE_CALL = "future.mobile.api.v1.leave.balances"


def _request(path):
	"""A werkzeug request for `path` on the real router, so the gate resolves it like Frappe does."""
	frappe.local.request = Request(EnvironBuilder(path=path).get_environ())
	frappe.form_dict.pop("cmd", None)
	gate.clear_pending_cache()


def _call(method, prefix="/api/method/"):
	_request(prefix + method)
	gate.before_request()


class TestConnectPolicies(seed.RestoreConnectSettings, IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = seed.run()

	def setUp(self):
		frappe.set_user("Administrator")
		self._clean()
		self.policy = self._policy("Code of Conduct Test", mandatory=1)

	def tearDown(self):
		frappe.set_user("Administrator")
		self._clean()
		frappe.db.set_single_value("Future Connect Settings", "policy_gate", 1)
		clear_settings_cache()
		frappe.local.request = None
		gate.clear_pending_cache()

	def _clean(self):
		for dt in ("Policy Acknowledgement", "HR Policy"):
			frappe.db.delete(dt)
		gate.clear_pending_cache()

	def _policy(self, title, mandatory=1, published=1):
		return frappe.get_doc(
			{
				"doctype": "HR Policy",
				"title": title,
				"category": "Other",
				"mandatory": mandatory,
				"published": published,
			}
		).insert(ignore_permissions=True)

	def test_gate_blocks_until_acknowledged(self):
		frappe.set_user(seed.EMPLOYEE_USER)
		with self.assertRaises(gate.PoliciesPending) as ctx:
			_call(LEAVE_CALL)
		self.assertEqual(ctx.exception.http_status_code, 403)
		self.assertEqual(type(ctx.exception).__name__, "PoliciesPending")
		self.assertEqual(policies.pending(), [self.policy.name])
		self.assertEqual(policies.acknowledge(self.policy.name, "1.0.0"), {"pending": 0})
		_call(LEAVE_CALL)  # no error now
		ack = frappe.get_doc("Policy Acknowledgement", {"policy": self.policy.name})
		self.assertEqual(ack.user, seed.EMPLOYEE_USER)
		self.assertEqual(ack.employee, self.seed["employee"])
		self.assertEqual(ack.version, 1)
		self.assertTrue(policies.list()[0]["acknowledged"])
		# acknowledging twice is harmless
		self.assertEqual(policies.acknowledge(self.policy.name), {"pending": 0})
		self.assertEqual(frappe.db.count("Policy Acknowledgement"), 1)

	def test_duplicate_acknowledgement_row_counts_as_done(self):
		frappe.set_user(seed.EMPLOYEE_USER)
		policies.acknowledge(self.policy.name)
		real_exists = frappe.db.exists

		def blind_exists(dt, *args, **kwargs):
			# hide the existing row from the pre-check, as a concurrent request would see it
			return None if dt == "Policy Acknowledgement" else real_exists(dt, *args, **kwargs)

		with patch.object(frappe.db, "exists", side_effect=blind_exists):
			self.assertEqual(policies.acknowledge(self.policy.name), {"pending": 0})
		self.assertEqual(frappe.db.count("Policy Acknowledgement"), 1)

	def test_v2_path_and_cmd_resolved(self):
		frappe.set_user(seed.EMPLOYEE_USER)
		with self.assertRaises(gate.PoliciesPending):
			_call(LEAVE_CALL, "/api/v2/method/")
		_request("/")
		frappe.form_dict["cmd"] = LEAVE_CALL
		try:
			with self.assertRaises(gate.PoliciesPending):
				gate.before_request()
		finally:
			frappe.form_dict.pop("cmd", None)

	def test_exempt_endpoints_open(self):
		frappe.set_user(seed.EMPLOYEE_USER)
		for method in (
			"future.mobile.api.v1.auth.login",
			"future.mobile.api.v1.profile.set_language",
			"future.mobile.api.v1.public.config",
			"future.mobile.connect.policies.list",
			"future.mobile.connect.policies.acknowledge",
			"future.mobile.api.v1.push.register_device",
		):
			_call(method)

	def test_new_version_regates(self):
		frappe.set_user(seed.EMPLOYEE_USER)
		policies.acknowledge(self.policy.name)
		_call(LEAVE_CALL)
		frappe.set_user("Administrator")
		doc = frappe.get_doc("HR Policy", self.policy.name)
		doc.version = 2
		doc.save()
		frappe.set_user(seed.EMPLOYEE_USER)
		gate.clear_pending_cache()
		with self.assertRaises(gate.PoliciesPending):
			_call(LEAVE_CALL)
		self.assertFalse(policies.list()[0]["acknowledged"])
		policies.acknowledge(self.policy.name)
		_call(LEAVE_CALL)
		self.assertEqual(frappe.db.count("Policy Acknowledgement", {"policy": self.policy.name}), 2)

	def test_changed_file_bumps_version(self):
		doc = frappe.get_doc("HR Policy", self.policy.name)
		doc.policy_file = "/files/a.pdf"
		doc.save()
		self.assertEqual(doc.version, 2)  # any change to the document re-gates, the first file included
		doc.policy_file = "/files/b.pdf"
		doc.save()
		self.assertEqual(doc.version, 3)

	def test_non_mandatory_and_unpublished_never_block(self):
		frappe.db.delete("HR Policy")
		self._policy("Optional", mandatory=0)
		self._policy("Draft", mandatory=1, published=0)
		frappe.set_user(seed.EMPLOYEE_USER)
		_call(LEAVE_CALL)
		self.assertEqual(policies.pending(), [])
		self.assertEqual([p["title"] for p in policies.list()], ["Optional"])

	def test_desk_requests_not_gated(self):
		frappe.set_user(seed.EMPLOYEE_USER)
		_call("frappe.desk.search.search_link")
		_request("/app/todo")
		gate.before_request()
		_call("erpnext.some.module.method")
		_call("future.mobile.connect.chain.decide_from_desk")

	def test_users_without_employee_and_guest_pass(self):
		frappe.set_user("Administrator")
		_call(LEAVE_CALL)
		frappe.set_user("Guest")
		_call(LEAVE_CALL)

	def test_gate_off_in_settings(self):
		frappe.db.set_single_value("Future Connect Settings", "policy_gate", 0)
		clear_settings_cache()
		frappe.set_user(seed.EMPLOYEE_USER)
		_call(LEAVE_CALL)
		# the app reads these lists to show its gate, so they must be empty too
		gate.clear_pending_cache()
		self.assertEqual(policies.pending(), [])
		gate.clear_pending_cache()
		self.assertEqual(gate.pending_policies(), [])

	def test_pending_computed_once_per_request(self):
		frappe.set_user(seed.EMPLOYEE_USER)
		gate.clear_pending_cache()
		gate.pending_policies()
		with self.assertQueryCount(0) if hasattr(self, "assertQueryCount") else _noop():
			gate.pending_policies()

	def test_employee_cannot_edit_or_read_unpublished(self):
		draft = self._policy("Draft2", published=0)
		frappe.set_user(seed.EMPLOYEE_USER)
		self.assertFalse(frappe.has_permission("HR Policy", "read", draft.name))
		self.assertFalse(frappe.has_permission("HR Policy", "write", self.policy.name))
		self.assertTrue(frappe.has_permission("HR Policy", "read", self.policy.name))
		policies.acknowledge(self.policy.name)
		ack = frappe.get_all("Policy Acknowledgement", pluck="name", ignore_permissions=True)[0]
		self.assertFalse(frappe.has_permission("Policy Acknowledgement", "write", ack))
		self.assertFalse(frappe.has_permission("Policy Acknowledgement", "delete", ack))
		self.assertFalse(frappe.has_permission("Policy Acknowledgement", "create"))


class TestGateThroughRealRequests(seed.RestoreConnectSettings, IntegrationTestCase):
	"""The full pipeline (frappe.app.application: init_request, validate_auth, auth hooks)."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = seed.run()
		frappe.db.commit()

	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.delete("Policy Acknowledgement")
		frappe.db.delete("HR Policy")
		self.secret = frappe.generate_hash(length=20)
		user = frappe.get_doc("User", seed.EMPLOYEE_USER)
		user.api_key = user.api_key or frappe.generate_hash(length=15)
		user.api_secret = self.secret
		user.save(ignore_permissions=True)
		self.auth = f"token {user.api_key}:{self.secret}"
		self.policy = frappe.get_doc(
			{"doctype": "HR Policy", "title": "E2E", "category": "Other", "mandatory": 1, "published": 1}
		).insert(ignore_permissions=True)
		frappe.db.commit()

	def tearDown(self):
		self._reconnect()
		frappe.set_user("Administrator")
		frappe.db.delete("Policy Acknowledgement")
		frappe.db.delete("HR Policy")
		frappe.db.commit()

	def _reconnect(self):
		site = self.site if hasattr(self, "site") else frappe.local.site
		frappe.init(site, force=True)
		frappe.connect()

	def _get(self, path, method="GET"):
		import frappe.app

		site = frappe.local.site
		frappe.app._site = site
		client = Client(frappe.app.application, Response)
		response = client.open(path, method=method, headers={"Authorization": self.auth})
		self._reconnect()
		return response

	def test_gate_through_all_api_versions(self):
		for prefix in ("/api/method/", "/api/v1/method/", "/api/v2/method/"):
			res = self._get(prefix + LEAVE_CALL)
			self.assertEqual(res.status_code, 403, prefix)
			self.assertIn("PoliciesPending", res.get_data(as_text=True), prefix)

	def test_exempt_endpoint_open_and_ack_unblocks(self):
		res = self._get("/api/method/future.mobile.connect.policies.pending")
		self.assertEqual(res.status_code, 200)
		self.assertIn(self.policy.name, res.get_data(as_text=True))
		res = self._get("/api/method/future.mobile.connect.policies.acknowledge?policy=" + self.policy.name, "POST")
		self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
		for prefix in ("/api/method/", "/api/v1/method/", "/api/v2/method/"):
			res = self._get(prefix + LEAVE_CALL)
			self.assertNotIn("PoliciesPending", res.get_data(as_text=True), prefix)
			self.assertNotEqual(res.status_code, 403, prefix)

	def test_desk_and_other_apps_not_gated(self):
		res = self._get("/api/method/future.mobile.connect.chain.decide_from_desk")
		self.assertNotIn("PoliciesPending", res.get_data(as_text=True))
		res = self._get("/api/method/frappe.auth.get_logged_user")
		self.assertEqual(res.status_code, 200)


class _noop:
	def __enter__(self):
		pass

	def __exit__(self, *a):
		pass
