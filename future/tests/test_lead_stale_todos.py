import random

import frappe
from frappe.tests import IntegrationTestCase

from future.lead_management import hand_over_lead
from future.patches import cancel_unreadable_lead_todos

HEAD = "st-head@future.test"
A = "st-a@future.test"
B = "st-b@future.test"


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
		pluck="name",
	)


class TestLeadStaleTodos(IntegrationTestCase):
	"""A salesperson must not keep an open task on a lead they can no longer open."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		for email in (HEAD, A, B):
			_user(email)
		if not frappe.db.exists("Team Heirarchy", HEAD):
			frappe.get_doc(
				{
					"doctype": "Team Heirarchy",
					"user": HEAD,
					"role": "Team Lead",
					"team_heirarchy_table": [{"user": A, "active": 1}, {"user": B, "active": 1}],
				}
			).insert(ignore_permissions=True)

	def setUp(self):
		frappe.set_user("Administrator")
		self.lead = (
			frappe.get_doc(
				{
					"doctype": "Lead",
					"first_name": "Stale Task",
					"mobile_no": "9" + str(random.randint(10**8, 10**9 - 1)),
				}
			)
			.insert(ignore_permissions=True)
			.name
		)
		hand_over_lead(self.lead, A, "Lead User")

	def _moved_to_b_with_a_task_left(self):
		# The state live data is in (old assign flow): lead moved to B, A's task still open.
		frappe.db.set_value("Lead", self.lead, "custom_lead_user", B, update_modified=False)
		self.assertTrue(_open(self.lead, A))

	def test_patch_cancels_a_task_the_person_cannot_open(self):
		self._moved_to_b_with_a_task_left()
		cancel_unreadable_lead_todos.execute()
		self.assertFalse(_open(self.lead, A))
		self.assertTrue(
			frappe.db.exists(
				"Comment",
				{
					"reference_doctype": "Lead",
					"reference_name": self.lead,
					"content": ("like", "%no longer handle%"),
				},
			)
		)

	def test_patch_keeps_tasks_of_people_who_still_see_the_lead(self):
		self._moved_to_b_with_a_task_left()
		head_task = (
			frappe.get_doc(
				{
					"doctype": "ToDo",
					"description": "Check in",
					"reference_type": "Lead",
					"reference_name": self.lead,
					"allocated_to": HEAD,
					"custom_lead_role": "Team Lead",
				}
			)
			.insert(ignore_permissions=True)
			.name
		)
		# HEAD is a Team Heirarchy head: never touched, even if the lead left their team.
		frappe.db.set_value("Team Heirarchy Table", {"parent": HEAD, "user": B}, "active", 0)
		self.addCleanup(frappe.db.set_value, "Team Heirarchy Table", {"parent": HEAD, "user": B}, "active", 1)
		cancel_unreadable_lead_todos.execute()
		self.assertEqual(frappe.db.get_value("ToDo", head_task, "status"), "Open")
		self.assertEqual(frappe.db.get_value("Lead", self.lead, "custom_lead_user"), B)
