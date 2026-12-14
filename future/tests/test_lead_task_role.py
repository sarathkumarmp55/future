import random

import frappe
from frappe.tests import IntegrationTestCase

from future.lead_management import (
	apply_task_role,
	closable_todos,
	hand_over_lead,
	stale_lead_assignments,
)

HEAD = "tr-head@future.test"
A = "tr-a@future.test"
B = "tr-b@future.test"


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


class TestLeadTaskRole(IntegrationTestCase):
	"""Lead > Activities > New Task with a Role (lead.js) hands the lead over; checkboxes only on own tasks."""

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
		self.lead = frappe.get_doc(
			{"doctype": "Lead", "first_name": "Task Role", "mobile_no": "9" + str(random.randint(10**8, 10**9 - 1))}
		).insert(ignore_permissions=True).name
		hand_over_lead(self.lead, A, "Lead User")
		self.addCleanup(frappe.set_user, "Administrator")

	def _new_task(self, to_user, role="Lead User", date=None):
		"""What the New Task dialog inserts (frappe.client.insert) as the session user."""
		return frappe.get_doc(
			{
				"doctype": "ToDo",
				"description": "Call back",
				"reference_type": "Lead",
				"reference_name": self.lead,
				"allocated_to": to_user,
				"assigned_by": frappe.session.user,
				"custom_lead_role": role,
				"date": date or frappe.utils.nowdate(),
			}
		).insert()

	def test_new_task_to_someone_else_hands_the_lead_over(self):
		handed = _open(self.lead, A)
		frappe.set_user(HEAD)
		todo = self._new_task(B)
		result = apply_task_role(todo.name)
		frappe.set_user("Administrator")
		self.assertTrue(result["handed_over"])
		self.assertEqual(result["previous"], [A])
		self.assertEqual(_open(self.lead, A), [])
		# like any hand-over: A's dated assignment moves to B (an undated one would be cancelled)
		self.assertEqual(frappe.db.get_value("ToDo", handed[0], "allocated_to"), B)
		self.assertEqual(frappe.db.get_value("Lead", self.lead, "custom_lead_user"), B)
		self.assertIn(todo.name, _open(self.lead, B))

	def test_own_follow_up_task_is_not_a_hand_over(self):
		frappe.set_user(A)
		todo = self._new_task(A)
		self.assertEqual(apply_task_role(todo.name), {"handed_over": False})
		frappe.set_user("Administrator")
		self.assertEqual(len(_open(self.lead, A)), 2)
		self.assertEqual(frappe.db.get_value("Lead", self.lead, "custom_lead_user"), A)

	def test_only_the_tasks_creator_may_apply_it(self):
		frappe.set_user(HEAD)
		todo = self._new_task(B)
		frappe.set_user(B)
		with self.assertRaises(frappe.PermissionError):
			apply_task_role(todo.name)

	def test_closable_todos_are_only_the_users_own(self):
		frappe.set_user(HEAD)
		mine = self._new_task(HEAD, role="Team Lead").name
		frappe.set_user(B)
		theirs = _open(self.lead, A)[0]
		self.assertEqual(closable_todos([theirs, mine]), [])
		frappe.set_user(HEAD)
		self.assertEqual(closable_todos(frappe.as_json([theirs, mine])), [mine])

	def test_stale_assignment_left_by_the_old_flow_is_found_and_cancelled(self):
		handed = _open(self.lead, A)[0]
		# the old lead.js: insert B's task, then set the lead field directly
		frappe.set_user(HEAD)
		self._new_task(B)
		frappe.set_user("Administrator")
		frappe.db.set_value("Lead", self.lead, "custom_lead_user", B)

		found = [r for r in stale_lead_assignments() if r["lead"] == self.lead]
		self.assertEqual([(r["name"], r["allocated_to"], r["holder"]) for r in found], [(handed, A, B)])
		self.assertEqual(frappe.db.get_value("ToDo", handed, "status"), "Open")  # dry run

		stale_lead_assignments(fix=1)
		self.assertEqual(frappe.db.get_value("ToDo", handed, "status"), "Cancelled")
		self.assertEqual(frappe.db.get_value("Lead", self.lead, "custom_lead_user"), B)
		self.assertEqual([r for r in stale_lead_assignments() if r["lead"] == self.lead], [])
