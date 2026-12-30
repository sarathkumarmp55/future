import random

import frappe
from frappe.tests import IntegrationTestCase

from future.lead_management import hand_over_lead
from future.patches import assign_lead_users_set_directly

HEAD = "lfa-head@future.test"
A = "lfa-a@future.test"
B = "lfa-b@future.test"


def _user(email):
	if not frappe.db.exists("User", email):
		user = frappe.get_doc(
			{"doctype": "User", "email": email, "first_name": email.split("@")[0], "send_welcome_email": 0}
		).insert(ignore_permissions=True)
		user.add_roles("Sales User")


def _open(lead, user):
	return frappe.get_all(
		"ToDo",
		filters={"reference_type": "Lead", "reference_name": lead, "allocated_to": user, "status": "Open"},
		fields=["name", "custom_lead_role"],
	)


def _mobile():
	return "9" + str(random.randint(10**8, 10**9 - 1))


class TestLeadFieldsAssign(IntegrationTestCase):
	"""A Lead User / Team Lead / Lead Manager written into the lead (import, API, MCP) is assigned."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		for email in (HEAD, A, B):
			_user(email)

	def setUp(self):
		frappe.set_user("Administrator")

	def _lead(self, **values):
		return frappe.get_doc(
			{"doctype": "Lead", "first_name": "Field Assign", "mobile_no": _mobile(), **values}
		).insert(ignore_permissions=True)

	def test_lead_user_given_on_insert_gets_the_assignment(self):
		lead = self._lead(custom_lead_user=A)
		todos = _open(lead.name, A)
		self.assertEqual(len(todos), 1)
		self.assertEqual(todos[0].custom_lead_role, "Lead User")
		row = frappe.db.get_value(
			"Lead", lead.name, ["lead_owner", "custom_assigned_on", "_assign"], as_dict=True
		)
		self.assertEqual(row.lead_owner, A)
		self.assertTrue(row.custom_assigned_on)
		self.assertIn(A, frappe.parse_json(row._assign))

	def test_lead_user_set_later_moves_the_task(self):
		lead = self._lead()
		hand_over_lead(lead.name, A, "Lead User")
		doc = frappe.get_doc("Lead", lead.name)
		doc.custom_lead_user = B
		doc.save(ignore_permissions=True)
		self.assertFalse(_open(lead.name, A))
		self.assertEqual(len(_open(lead.name, B)), 1)

	def test_saving_again_does_not_duplicate(self):
		lead = self._lead(custom_lead_user=A)
		doc = frappe.get_doc("Lead", lead.name)
		doc.city = "Kozhikode"
		doc.save(ignore_permissions=True)
		self.assertEqual(len(_open(lead.name, A)), 1)

	def test_lead_manager_set_directly_is_assigned_in_that_role(self):
		lead = self._lead()
		frappe.get_doc("Lead", lead.name).update({"custom_lead_manager_name": HEAD}).save(
			ignore_permissions=True
		)
		todos = _open(lead.name, HEAD)
		self.assertEqual([t.custom_lead_role for t in todos], ["Lead Manager"])

	def test_disabled_user_is_not_assigned(self):
		frappe.db.set_value("User", B, "enabled", 0)
		self.addCleanup(frappe.db.set_value, "User", B, "enabled", 1)
		lead = self._lead(custom_lead_user=B)
		self.assertFalse(_open(lead.name, B))

	def test_patch_assigns_leads_whose_user_never_got_a_task(self):
		lead = self._lead()
		frappe.db.set_value("Lead", lead.name, "custom_lead_user", A)  # like a direct DB write, no hooks
		worked = self._lead()
		hand_over_lead(worked.name, A, "Lead User")
		frappe.db.set_value(
			"ToDo", {"reference_name": worked.name, "allocated_to": A}, "status", "Closed"
		)  # A already worked it
		assign_lead_users_set_directly.execute()
		self.assertEqual(len(_open(lead.name, A)), 1)
		self.assertFalse(_open(worked.name, A))
