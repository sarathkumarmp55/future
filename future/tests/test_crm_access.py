import random

import frappe
from frappe.tests import IntegrationTestCase

from future.future.doctype.discount_approval_log.discount_approval_log import (
	is_approver,
)
from future.permissions import visibility
from future.setup.crm_access import MODULES_FIELD, ensure_setup

LEAD_USER = "crm-lu@future.test"
ADMISSION = "crm-adm@future.test"
PLAIN = "crm-plain@future.test"
TL = "crm-tl@future.test"


def _user(email, profiles=(), roles=()):
	if frappe.db.exists("User", email):
		frappe.delete_doc("User", email, force=True, ignore_permissions=True)
	doc = frappe.get_doc(
		{
			"doctype": "User",
			"email": email,
			"first_name": email.split("@")[0],
			"send_welcome_email": 0,
			"role_profiles": [{"role_profile": p} for p in profiles],
			"roles": [{"role": r} for r in roles],
		}
	)
	return doc.insert(ignore_permissions=True)


def _blocked(email):
	return set(
		frappe.get_all("Block Module", filters={"parent": email, "parenttype": "User"}, pluck="module")
	)


def _modules(profile):
	return {m.module for m in frappe.get_doc("Role Profile", profile).get(MODULES_FIELD)}


def _reset_caches():
	for key in ("future_lead_settings", "future_visibility_cache"):
		if hasattr(frappe.local, key):
			delattr(frappe.local, key)


def _lead(status=None):
	doc = frappe.get_doc(
		{
			"doctype": "Lead",
			"first_name": "CRM Access",
			"mobile_no": "9" + str(random.randint(10**8, 10**9 - 1)),
		}
	).insert(ignore_permissions=True)
	if status:
		frappe.db.set_value("Lead", doc.name, "status", status, update_modified=False)
	return frappe.get_doc("Lead", doc.name)


class TestModulesFollowRoleProfile(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		ensure_setup()

	def test_profile_modules_are_the_only_open_ones(self):
		_user(LEAD_USER, profiles=["CRM Lead User"])
		allowed = _modules("CRM Lead User")
		blocked = _blocked(LEAD_USER)
		self.assertTrue(allowed)
		self.assertFalse(allowed & blocked)
		self.assertIn("Accounts", blocked)
		self.assertIn("HR", blocked)

	def test_two_profiles_open_both_module_lists(self):
		_user(LEAD_USER, profiles=["CRM Lead User", "CRM Accounts"])
		blocked = _blocked(LEAD_USER)
		self.assertNotIn("Accounts", blocked)
		self.assertNotIn("CRM", blocked)
		self.assertIn("HR", blocked)

	def test_user_without_module_profile_keeps_manual_blocks(self):
		user = _user(PLAIN, roles=["Sales User"])
		user.append("block_modules", {"module": "Stock"})
		user.save(ignore_permissions=True)
		self.assertEqual(_blocked(PLAIN), {"Stock"})

	def test_changing_profile_modules_updates_its_users(self):
		_user(LEAD_USER, profiles=["CRM Lead User"])
		profile = frappe.get_doc("Role Profile", "CRM Lead User")
		profile.append(MODULES_FIELD, {"module": "HR"})
		profile.save(ignore_permissions=True)
		try:
			self.assertNotIn("HR", _blocked(LEAD_USER))
		finally:
			profile.reload()
			profile.set(MODULES_FIELD, [m for m in profile.get(MODULES_FIELD) if m.module != "HR"])
			profile.save(ignore_permissions=True)

	def test_profile_gives_its_roles(self):
		user = _user(LEAD_USER, profiles=["CRM Lead User"])
		self.assertIn("CRM Lead User", frappe.get_roles(user.name))
		self.assertIn("Sales User", frappe.get_roles(user.name))


class TestCrmPermissions(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		ensure_setup()
		_user(LEAD_USER, profiles=["CRM Lead User"])
		_user(TL, profiles=["CRM Team Leader"])
		_user(ADMISSION, profiles=["CRM Admission"])
		_user("crm-acc@future.test", profiles=["CRM Accounts"])
		frappe.db.set_single_value(
			"Lead Settings",
			{
				"discount_approver_roles": "System Manager\nCRM Team Leader\nCRM Accounts\nCRM Admission",
				"converted_lead_roles": "CRM Admission",
				"converted_lead_statuses": "Converted Student",
			},
		)

	def setUp(self):
		frappe.set_user("Administrator")
		_reset_caches()
		frappe.clear_cache()

	def tearDown(self):
		frappe.set_user("Administrator")

	def _rule(self, doctype, role):
		return frappe.db.get_value(
			"Custom DocPerm", {"parent": doctype, "role": role, "permlevel": 0}, ["*"], as_dict=True
		)

	def test_lead_user_cannot_export_or_delete_leads(self):
		rule = self._rule("Lead", "CRM Lead User")
		self.assertTrue(rule.read and rule.write and rule.create)
		self.assertFalse(rule.export or rule.delete)

	def test_accounts_approves_payments_and_exports(self):
		rule = self._rule("Payment Approval Log", "CRM Accounts")
		self.assertTrue(rule.submit and rule.export)
		self.assertFalse(rule.delete)

	def test_rerun_keeps_rights_a_site_added(self):
		frappe.db.set_value("Custom DocPerm", self._rule("Program", "CRM Lead User").name, "export", 1)
		ensure_setup()
		self.assertTrue(self._rule("Program", "CRM Lead User").export)

	def test_discount_approvers_come_from_lead_settings(self):
		self.assertTrue(is_approver(TL))
		self.assertFalse(is_approver(LEAD_USER))
		frappe.db.set_single_value("Lead Settings", "discount_approver_roles", "System Manager")
		try:
			self.assertFalse(is_approver(TL))
		finally:
			frappe.db.set_single_value(
				"Lead Settings",
				"discount_approver_roles",
				"System Manager\nCRM Team Leader\nCRM Accounts\nCRM Admission",
			)

	def test_admission_reads_converted_leads_only(self):
		converted = _lead("Converted Student")
		open_lead = _lead()
		frappe.set_user(ADMISSION)
		_reset_caches()
		self.assertTrue(visibility.lead_has_permission(converted, "read", ADMISSION))
		self.assertFalse(visibility.lead_has_permission(converted, "write", ADMISSION))
		self.assertFalse(visibility.lead_has_permission(open_lead, "read", ADMISSION))
		names = frappe.get_list(
			"Lead", filters={"name": ["in", [converted.name, open_lead.name]]}, pluck="name"
		)
		self.assertEqual(names, [converted.name])

	def test_lead_user_does_not_see_converted_leads(self):
		converted = _lead("Converted Student")
		_reset_caches()
		self.assertFalse(visibility.lead_has_permission(converted, "read", LEAD_USER))

	def test_admission_sees_every_discount_log(self):
		_reset_caches()
		self.assertEqual(visibility.discount_log_query_conditions(ADMISSION), "")
		self.assertTrue(visibility.discount_log_query_conditions(LEAD_USER))

	def _opportunity(self, status=None):
		lead = _lead("Converted Student")
		opp = frappe.get_doc(
			{
				"doctype": "Opportunity",
				"opportunity_from": "Lead",
				"party_name": lead.name,
				"email_id": f"{lead.name.lower()}@future.test",
				"gender": "Female",
			}
		).insert(ignore_permissions=True)
		if status:
			frappe.db.set_value("Opportunity", opp.name, "status", status, update_modified=False)
		return frappe.get_doc("Opportunity", opp.name)

	def test_admission_reads_converted_opportunities_only(self):
		converted = self._opportunity("Converted Student")
		open_opp = self._opportunity()
		frappe.set_user(ADMISSION)
		_reset_caches()
		self.assertTrue(visibility.opportunity_has_permission(converted, "read", ADMISSION))
		self.assertFalse(visibility.opportunity_has_permission(converted, "write", ADMISSION))
		self.assertFalse(visibility.opportunity_has_permission(open_opp, "read", ADMISSION))
		names = frappe.get_list(
			"Opportunity", filters={"name": ["in", [converted.name, open_opp.name]]}, pluck="name"
		)
		self.assertEqual(names, [converted.name])

	def test_lead_user_does_not_see_converted_opportunities(self):
		converted = self._opportunity("Converted Student")
		_reset_caches()
		self.assertFalse(visibility.opportunity_has_permission(converted, "read", LEAD_USER))
