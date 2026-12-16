import frappe
from frappe.utils import add_days, add_months, today

from future.future.report.tenure_milestones import tenure_milestones as report
from future.hr.tenure import desk, flow
from future.hr.tenure.tests.utils import TenureTestCase

PAST_DUE = "Past due – no review"


class TestTenureDesk(TenureTestCase):
	def setUp(self):
		super().setUp()
		self._org()

	def _rows(self, employee, **filters):
		frappe.set_user("Administrator")
		_cols, data = report.execute(filters)[:2]
		return [r for r in data if r["employee"] == employee]

	def _backlog(self, first="Late", **fields):
		fields.setdefault("reports_to", self.rm_emp)
		fields.setdefault("department", frappe.db.get_value("Employee", self.emp, "department"))
		return self._emp(first, date_of_joining=add_months(today(), -7), **fields)

	# form_state

	def test_form_state_decisions_by_type(self):
		frappe.set_user(self.hr_manager)
		for review_type, decisions in (
			("Probation", ["Confirm", "Extend probation", "Not confirmed"]),
			("Trainee", ["Complete training", "Extend training", "Not continued"]),
			("Contract", ["Renew", "Do not renew"]),
		):
			emp = self._emp(f"Dec{review_type}")
			doc = self._review(emp, review_type)
			state = desk.form_state(doc.name)
			self.assertTrue(state["can_decide"])
			self.assertEqual(sorted(state["decisions"]), sorted(decisions))
			self.assertEqual(state["needs_new_date"], [flow.policy.EXTEND[review_type]])
			self.assertEqual(state["show_employment_type"], review_type == "Trainee")
		frappe.set_user(self.hr_user)
		self.assertFalse(desk.form_state(doc.name)["can_decide"])
		frappe.set_user(self.hr_manager)
		flow.cancel(doc.name, "test")
		state = desk.form_state(doc.name)
		self.assertFalse(state["can_decide"])
		self.assertEqual(state["decisions"], [])

	def test_form_state_labels_per_type(self):
		expected = {
			"Probation": ("Recommended confirmation", "Recommended extension"),
			"Trainee": ("Recommended completion", "Recommended extension"),
			"Contract": ("Recommended renewal", "Recommended not to renew"),
		}
		frappe.set_user(self.hr_manager)
		for review_type, (yes, no) in expected.items():
			emp = self._emp(f"Lab{review_type}")
			doc = self._review(
				emp,
				review_type,
				rm_user=self.rm_user,
				rm_recommendation="Recommended",
				rm_remark="fine",
				hod_user=self.hod_user,
				hod_recommendation="Not Recommended",
				hod_remark="no",
			)
			recs = desk.form_state(doc.name)["recommendations"]
			self.assertEqual([r["step"] for r in recs], ["rm", "hod"])
			self.assertEqual([r["value_label"] for r in recs], [yes, no])
			self.assertEqual([r["remark"] for r in recs], ["fine", "no"])
			self.assertEqual(recs[0]["user"], self.rm_user)

	def test_form_state_hides_remarks_from_rm(self):
		doc = self._review(
			self.emp,
			rm_user=self.rm_user,
			rm_recommendation="Pending",
			hod_user=self.hod_user,
			hod_recommendation="Recommended",
			hod_remark="secret",
		)
		frappe.set_user(self.rm_user)
		state = desk.form_state(doc.name)
		self.assertFalse(state["can_decide"])
		self.assertEqual(state["recommendations"], [])
		self.assertNotIn("secret", frappe.as_json(state))
		frappe.set_user(self.hr_user)
		self.assertEqual(desk.form_state(doc.name)["recommendations"][1]["remark"], "secret")

	def test_form_state_steps_visible_per_viewer(self):
		doc = self._review(
			self.emp,
			rm_user=self.rm_user,
			rm_recommendation="Recommended",
			rm_remark="r",
			hod_user=self.hod_user,
			hod_recommendation="Not Recommended",
			hod_remark="h",
		)
		frappe.set_user(self.rm_user)
		self.assertEqual(desk.form_state(doc.name)["recommendations"], [])
		frappe.set_user(self.hod_user)
		recs = desk.form_state(doc.name)["recommendations"]
		self.assertEqual([r["step"] for r in recs], ["rm"])
		self.assertNotIn("Recommended extension", frappe.as_json(recs))

	# report

	def test_report_flags_backlog(self):
		self.set_types(["Employee", "Faculty"], ["Trainee"], tenure_enabled=1, tenure_start_from=today())
		emp = self._backlog()
		rows = self._rows(emp)
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0]["review_type"], "Probation")
		self.assertIn(PAST_DUE, rows[0]["flags"])
		self.assertEqual(rows[0]["days_left"], -frappe.utils.date_diff(today(), add_months(today(), -1)))
		self.assertFalse(rows[0]["review"])
		self.assertIn(emp, [r["employee"] for r in report.execute({"only_flagged": 1})[1]])

	def test_report_flags_trainee_period_not_set(self):
		emp = self._emp(
			"Tr", employment_type="Trainee", date_of_joining=add_days(today(), -30), reports_to=self.rm_emp
		)
		rows = self._rows(emp)
		self.assertEqual([r["review_type"] for r in rows], ["Trainee"])
		self.assertIn("Trainee period not set", rows[0]["flags"])
		frappe.db.set_value("Employee", emp, "custom_trainee_period_months", "3")
		self.assertNotIn("Trainee period not set", self._rows(emp)[0]["flags"])

	def test_report_flags_no_rm_no_hod(self):
		emp = self._emp("Nobody", date_of_joining=add_days(today(), -30))
		flags = self._rows(emp)[0]["flags"]
		self.assertIn("No RM", flags)
		self.assertIn("No HOD", flags)
		ok = self._rows(self.emp)
		self.assertNotIn("No RM", ok[0]["flags"])
		self.assertNotIn("No HOD", ok[0]["flags"])

	def test_report_hod_flag_only_for_unusable_hod(self):
		# employee is their own HOD: no HOD flag
		dept = self._dept("Self")
		emp = self._emp(
			"Selfhod", date_of_joining=add_days(today(), -30), department=dept, reports_to=self.rm_emp
		)
		frappe.db.set_value("Department", dept, "custom_hod", emp)
		self.assertNotIn("No HOD", self._rows(emp)[0]["flags"])
		# HOD with an inactive user: flagged
		frappe.db.set_value("User", self.hod_user, "enabled", 0)
		self.assertIn("No HOD", self._rows(self.emp)[0]["flags"])

	def test_report_shows_closed_outcome_not_backlog(self):
		emp = self._backlog("Done")
		milestone = add_months(today(), -1)
		doc = self._review(emp, "Probation", milestone_date=milestone, status="Pending HR Decision")
		frappe.set_user(self.hr_manager)
		flow.hr_decide(doc.name, "Confirm")
		rows = self._rows(emp)
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0]["review"], doc.name)
		self.assertIn("Confirm", rows[0]["review_status"])
		self.assertNotIn(PAST_DUE, rows[0]["flags"] or "")

	def test_report_message_when_types_empty(self):
		self.set_types([], [])
		message = report.execute({})[2]
		self.assertIn("probation", message.lower())
		self.assertIn("trainee", message.lower())

	# I2: the boot carries the on/off flag the start buttons use
	def test_boot_carries_tenure_enabled_flag(self):
		boot = frappe._dict()
		frappe.db.set_single_value("Future HR Settings", "tenure_enabled", 0)
		frappe.clear_document_cache("Future HR Settings", "Future HR Settings")
		desk.boot_session(boot)
		self.assertEqual(boot.tenure_enabled, 0)
		frappe.db.set_single_value("Future HR Settings", "tenure_enabled", 1)
		frappe.clear_document_cache("Future HR Settings", "Future HR Settings")
		desk.boot_session(boot)
		self.assertEqual(boot.tenure_enabled, 1)

	def test_start_options_refused_when_switched_off(self):
		emp = self._backlog("Offopt")
		frappe.db.set_single_value("Future HR Settings", "tenure_enabled", 0)
		frappe.clear_document_cache("Future HR Settings", "Future HR Settings")
		frappe.set_user(self.hr_manager)
		with self.assertRaises(frappe.ValidationError):
			desk.start_options(emp)
