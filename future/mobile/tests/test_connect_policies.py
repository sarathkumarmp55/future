from types import SimpleNamespace

import frappe
from frappe.tests import IntegrationTestCase

from future.mobile.connect import gate, policies
from future.mobile.connect.context import clear_settings_cache
from future.mobile.tests import seed

LEAVE_CALL = "future.mobile.api.v1.leave.balances"


def _request(path):
	frappe.local.request = SimpleNamespace(path=path)
	frappe.form_dict.pop("cmd", None)
	gate.clear_pending_cache()


def _call(method, prefix="/api/method/"):
	_request(prefix + method)
	gate.before_request()


class TestConnectPolicies(IntegrationTestCase):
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
		self.assertEqual(doc.version, 1)  # first upload on a policy with no file
		doc.policy_file = "/files/b.pdf"
		doc.save()
		self.assertEqual(doc.version, 2)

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
		_call("future.other.thing".replace("future.", "erpnext."))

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


class _noop:
	def __enter__(self):
		pass

	def __exit__(self, *a):
		pass
