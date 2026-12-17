import frappe

from future.hr.mrf import flow
from future.hr.mrf.tests.utils import EXECUTIVE, JD, LOCATION, MANAGER, MrfTestCase
from future.mobile.connect import mrf as api


class TestConnectMrf(MrfTestCase):
	def setUp(self):
		super().setUp()
		self._emp("Hrmgr", self.hr_manager, department=self.other_dept)

	def test_options_only_allowed_departments(self):
		hod = self.as_user(self.hod_user, api.options)
		self.assertEqual({d["name"] for d in hod["departments"]}, {self.parent_dept, self.child_dept})
		self.assertEqual(hod["types"], ["New Position", "Replacement"])
		self.assertIn(LOCATION, hod["work_locations"])
		designations = {d["name"]: d for d in hod["designations"]}
		self.assertEqual(
			(designations[MANAGER]["tat_category"], designations[MANAGER]["tat_days"]), ("Managerial", 90)
		)
		self.assertEqual(
			(designations[EXECUTIVE]["tat_category"], designations[EXECUTIVE]["tat_days"]), ("Executive", 30)
		)
		# the employees a Replacement may name: those of the allowed departments
		self.assertEqual({e["name"] for e in hod["employees"]}, {self.emp, self.hod_emp})
		# the requester role and management: any department
		requester = {d["name"] for d in self.as_user(self.requester_user, api.options)["departments"]}
		self.assertTrue({self.parent_dept, self.child_dept, self.other_dept} <= requester)
		self.assertNotIn("All Departments", requester)
		# anyone else: none
		other = self.as_user(self.other_user, api.options)
		self.assertEqual(other["departments"], [])
		self.assertEqual(other["employees"], [])
		# a disabled work location is not offered
		frappe.db.set_value("Work Location", LOCATION, "enabled", 0)
		self.assertNotIn(LOCATION, self.as_user(self.hod_user, api.options)["work_locations"])

	def test_jd_and_tat(self):
		self.assertEqual(
			self.as_user(self.hod_user, api.jd, MANAGER),
			{"designation": MANAGER, "job_description": JD, "tat_category": "Managerial", "tat_days": 90},
		)
		self.assertEqual(
			self.as_user(self.hod_user, api.jd, EXECUTIVE),
			{"designation": EXECUTIVE, "job_description": None, "tat_category": "Executive", "tat_days": 30},
		)
		with self.assertRaises(frappe.DoesNotExistError):
			self.as_user(self.hod_user, api.jd, "Mrftest No Such Designation")

	def test_create_mine_answer(self):
		out = self.as_user(self.hod_user, api.create, self.values())
		name = out["name"]
		self.assertEqual(out["mrf_status"], "Pending")
		self.assertEqual(out["designation"], MANAGER)
		self.assertEqual(out["tat_category"], "Managerial")
		self.assertEqual(out["job_description"], JD)
		self.assertEqual(out["clarifications"], [])
		self.assertFalse(out["can_answer"])
		mine = self.as_user(self.hod_user, api.mine)
		self.assertEqual([m["name"] for m in mine], [name])
		self.assertEqual(mine[0]["mrf_status"], "Pending")
		self.assertEqual(self.as_user(self.requester_user, api.mine), [])
		# HR asks; the requester sees the question and answers
		self.as_user(self.hr_manager, flow.ask_clarification, name, "Why two?")
		asked = self.as_user(self.hod_user, api.get, name)
		self.assertEqual(asked["mrf_status"], "Clarification Requested")
		self.assertTrue(asked["can_answer"])
		self.assertEqual(asked["clarifications"][0]["question"], "Why two?")
		self.assertIsNone(asked["clarifications"][0]["answer"])
		self.assertTrue(self.as_user(self.hod_user, api.mine)[0]["open_clarification"])
		answered = self.as_user(self.hod_user, api.answer, name, "Two campuses")
		self.assertEqual(answered["mrf_status"], "Pending")
		self.assertEqual(answered["clarifications"][0]["answer"], "Two campuses")
		self.assertFalse(answered["can_answer"])
		# others cannot read or answer it
		with self.assertRaises(frappe.PermissionError):
			self.as_user(self.other_user, api.get, name)
		with self.assertRaises(frappe.PermissionError):
			self.as_user(self.other_user, api.answer, name, "x")
		# HR reads it
		self.assertEqual(self.as_user(self.hr_manager, api.get, name)["name"], name)
		# a department the user may not raise for: 403
		with self.assertRaises(frappe.PermissionError):
			self.as_user(self.hod_user, api.create, self.values(department=self.other_dept))
		# off: 403
		self.set_settings(mrf_enabled=0)
		for fn, args in ((api.options, ()), (api.mine, ()), (api.get, (name,)), (api.jd, (MANAGER,))):
			with self.assertRaises(frappe.PermissionError, msg=fn.__name__):
				self.as_user(self.hod_user, fn, *args)
