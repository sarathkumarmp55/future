import frappe

from future.hr.resignation import desk, flow
from future.hr.resignation.tests.utils import ResignationTestCase


class TestResignationFormState(ResignationTestCase):
	def _state(self, user, name):
		frappe.set_user(user)
		try:
			return desk.form_state(name)
		finally:
			frappe.set_user("Administrator")

	def test_form_state_by_role(self):
		doc = self._chain()
		flow_name = doc.name
		frappe.set_user(self.hr_user)
		flow.start_review(flow_name)
		frappe.set_user("Administrator")

		hr_user = self._state(self.hr_user, flow_name)
		self.assertTrue(hr_user["can_hr"])
		self.assertFalse(hr_user["can_manager"])
		self.assertEqual(hr_user["clearance_tasks"], [])
		self.assertEqual(hr_user["preview"]["policy_notice_days"], 30)

		manager = self._state(self.hr_manager, flow_name)
		self.assertTrue(manager["can_hr"] and manager["can_manager"])
		self.assertTrue(manager["preview"])

		own = self._state(self.emp_user, flow_name)
		self.assertTrue(own["is_own"])
		self.assertFalse(own["can_hr"] or own["can_manager"])
		self.assertIsNone(own["preview"])
		self.assertEqual(own["clearance_tasks"], [])

		# an unrelated employee has no read
		stranger = self._user("Stranger")
		frappe.set_user(stranger)
		try:
			with self.assertRaises(frappe.PermissionError):
				desk.form_state(flow_name)
		finally:
			frappe.set_user("Administrator")

	def test_own_resignation_blocks_hr_manager(self):
		self._chain()
		mgr_emp = self._emp("Mgrself", self.hr_manager)
		own = self._resignation(mgr_emp)
		state = self._state(self.hr_manager, own.name)
		self.assertTrue(state["is_own"])
		self.assertFalse(state["can_hr"])
		self.assertFalse(state["can_manager"])
