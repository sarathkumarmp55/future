from datetime import date

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, add_months, get_first_day

from future.future.doctype.consultant_fee_run.consultant_fee_run import ConsultantFeeRun
from future.hr.consultant import policy
from future.hr.tenure.policy import milestones
from future.hr.tenure.tests.utils import TenureTestCase
from future.mobile.connect import rules
from future.mobile.tests import seed

HR_SETTINGS = "Future HR Settings"
CONNECT_SETTINGS = "Future Connect Settings"
HR_FIELDS = ("consultant_payroll_group", "consultant_leaves_per_month")
# a month long past, so that no real fee run or attendance of the site is in the way
MONTH = date(2019, 5, 1)
DAY = date(2019, 5, 15)


def _stored(doctype, fields):
	return {
		f: frappe.db.sql("select value from tabSingles where doctype=%s and field=%s", (doctype, f))
		for f in fields
	}


def _put_back(doctype, before):
	for field, rows in before.items():
		frappe.db.sql("delete from tabSingles where doctype=%s and field=%s", (doctype, field))
		for (value,) in rows:
			frappe.db.sql(
				"insert into tabSingles (doctype, field, value) values (%s, %s, %s)", (doctype, field, value)
			)
	frappe.clear_document_cache(doctype, doctype)


class TestConsultantPolicy(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		self.addCleanup(self._cleanup)
		self.hr_before = _stored(HR_SETTINGS, HR_FIELDS)
		self.connect_before = _stored(CONNECT_SETTINGS, ("mco_leave_type",))
		self.employees = []
		self.runs = []
		frappe.db.set_single_value(HR_SETTINGS, "consultant_payroll_group", "Consultant")
		frappe.db.set_single_value(HR_SETTINGS, "consultant_leaves_per_month", 4)
		from future.patches.mobile.connect_consultant_setup import setup

		setup()
		frappe.db.set_single_value(CONNECT_SETTINGS, "mco_leave_type", "Monthly Consultant Off")
		frappe.clear_document_cache(CONNECT_SETTINGS, CONNECT_SETTINGS)

	def _cleanup(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()
		for name in self.runs:
			frappe.db.delete("Consultant Fee Run Item", {"parent": name})
			frappe.db.delete("Consultant Fee Run", {"name": name})
		for name in self.employees:
			frappe.db.delete("Attendance", {"employee": name})
			frappe.delete_doc("Employee", name, force=True, ignore_permissions=True)
		_put_back(HR_SETTINGS, self.hr_before)
		_put_back(CONNECT_SETTINGS, self.connect_before)
		frappe.db.commit()

	def _employee(self, group, joined=MONTH, **fields):
		doc = frappe.get_doc(
			{
				"doctype": "Employee",
				"first_name": "Consult Test",
				"gender": "Male",
				"date_of_birth": "1990-01-01",
				"date_of_joining": joined,
				"company": seed.COMPANY,
				"status": "Active",
				"custom_payroll_group": group
				if group in ("Staff", "Consultant", "Apprentice")
				else "Consultant",
				**fields,
			}
		).insert(ignore_permissions=True)
		if group not in ("Staff", "Consultant", "Apprentice"):
			# a Select would refuse a group of another name; a renamed setting is what is tested
			frappe.db.set_value("Employee", doc.name, "custom_payroll_group", group)
		self.employees.append(doc.name)
		return doc.name

	def _attend(self, employee, day, status="Present"):
		frappe.get_doc(
			{
				"doctype": "Attendance",
				"employee": employee,
				"attendance_date": day,
				"status": status,
				"company": seed.COMPANY,
			}
		).insert(ignore_permissions=True).submit()

	def _run(self, month, closing_off, opening, submitted):
		"""A fee run for `month` whose one row ends with leave_closing = opening + 4 - closing_off."""
		employee = self.cid
		run = frappe.get_doc(
			{
				"doctype": "Consultant Fee Run",
				"fee_month": month,
				"company": seed.COMPANY,
				"items": [
					{
						"employee": employee,
						"monthly_fee": 1000,
						"off_days": closing_off,
						"leave_opening": opening,
					}
				],
			}
		).insert(ignore_permissions=True)
		self.runs.append(run.name)
		if submitted:
			frappe.db.set_value("Consultant Fee Run", run.name, "docstatus", 1)
		return run

	@property
	def cid(self):
		if not hasattr(self, "_cid"):
			self._cid = self._employee("Consultant")
		return self._cid

	def test_is_consultant_follows_setting(self):
		consultant = self._employee("Consultant")
		staff = self._employee("Staff")
		self.assertTrue(policy.is_consultant(consultant))
		self.assertFalse(policy.is_consultant(staff))
		frappe.db.set_single_value(HR_SETTINGS, "consultant_payroll_group", "CST")
		self.assertEqual(policy.consultant_group(), "CST")
		self.assertFalse(policy.is_consultant(consultant))

	def test_balance_no_fee_run_mid_month_joiner(self):
		# ruling S4b: counted from the 1st like the fee run, not from the joining date
		emp = self._employee("Consultant", joined=date(2019, 5, 10))
		for day in (10, 11, 12):
			self._attend(emp, date(2019, 5, day))
		balance = policy.mco_balance(emp, DAY)  # counted 1..14 = 14 days, worked 3
		self.assertEqual(balance["off_days"], 11)
		self.assertEqual(balance["carry_in"], 0)
		self.assertEqual(balance["per_month"], 4)
		self.assertEqual(balance["available"], -7)

	def test_no_attendance_means_no_off_days(self):
		# the fee run pays a consultant with no submitted attendance in full (off_days 0)
		emp = self._employee("Consultant", joined=date(2019, 5, 1))
		balance = policy.mco_balance(emp, DAY)
		self.assertEqual(balance["off_days"], 0)
		self.assertEqual(balance["available"], 4)

	def test_mid_month_joiner_matches_fee_run(self):
		emp = self._employee("Consultant", joined=date(2019, 5, 10), custom_monthly_gross=1000)
		for day in range(10, 32):
			if day not in (20, 21):
				self._attend(emp, date(2019, 5, day))
		# the balance on the last day counts the 1st..30th; the 31st is worked, so the off days of the
		# whole month are the same as the fee run's
		balance = policy.mco_balance(emp, date(2019, 5, 31))
		run = frappe.get_doc({"doctype": "Consultant Fee Run", "fee_month": MONTH, "company": seed.COMPANY})
		ConsultantFeeRun.get_consultants(run)
		row = next(r for r in run.items if r.employee == emp)
		self.assertEqual(balance["off_days"], row.off_days)
		self.assertEqual(balance["off_days"], 11)
		self.assertEqual(balance["carry_in"] + balance["per_month"], row.leave_allowed)
		self.assertEqual(max(balance["available"], 0), row.leave_closing)

	def test_balance_uses_last_submitted_run_only(self):
		emp = self.cid
		self._run(date(2019, 3, 1), closing_off=2.5, opening=0, submitted=True)  # closing 1.5
		self._run(date(2019, 4, 1), closing_off=0, opening=5, submitted=False)  # closing 9
		self.assertEqual(policy.mco_balance(emp, DAY)["carry_in"], 1.5)

	def test_half_day_counts_half(self):
		emp = self._employee("Consultant", joined=date(2019, 5, 10))
		self._attend(emp, date(2019, 5, 10), "Half Day")
		self._attend(emp, date(2019, 5, 11), "Work From Home")
		balance = policy.mco_balance(emp, DAY)  # counted 1..14 = 14 days, worked 1.5
		self.assertEqual(balance["off_days"], 12.5)
		self.assertEqual(balance["available"], -8.5)

	def test_balance_may_go_negative(self):
		emp = self._employee("Consultant", joined=date(2019, 5, 1))
		self._attend(emp, date(2019, 5, 1))
		self.assertEqual(policy.mco_balance(emp, DAY)["available"], 4 - 13)

	def test_consultant_may_apply_only_mco_or_lwp(self):
		emp = self.cid
		from_date = "2019-05-20"

		def apply(leave_type):
			doc = frappe.new_doc("Leave Application")
			doc.update(
				{"employee": emp, "leave_type": leave_type, "from_date": from_date, "to_date": from_date}
			)
			return doc

		with self.assertRaises(frappe.ValidationError):
			policy.validate_consultant_leave(apply("Casual Leave"))
		with self.assertRaises(frappe.ValidationError):
			rules.validate_leave_application(apply("Casual Leave"))
		policy.validate_consultant_leave(apply("Monthly Consultant Off"))
		policy.validate_consultant_leave(apply("Leave Without Pay"))

	def test_existing_consultant_request_can_still_be_decided(self):
		# spec 5.6: re-grouping takes effect from the next request; open requests are not touched
		emp = self.cid
		doc = frappe.new_doc("Leave Application")
		doc.update(
			{
				"employee": emp,
				"leave_type": "Casual Leave",
				"from_date": "2019-05-20",
				"to_date": "2019-05-20",
				"total_leave_days": 1,
				"company": seed.COMPANY,
				"posting_date": "2019-05-01",
				"status": "Open",
			}
		)
		doc.set_new_name()
		doc.db_insert()
		self.addCleanup(frappe.db.delete, "Leave Application", {"name": doc.name})
		# what a reject (status + submit) runs: the validate hook on the stored, unchanged request
		saved = frappe.get_doc("Leave Application", doc.name)
		saved.load_doc_before_save()
		saved.status = "Rejected"
		rules.validate_leave_application(saved)
		# changing the type of an existing request is checked again
		other = frappe.get_doc("Leave Application", doc.name)
		other.load_doc_before_save()
		other.leave_type = "Sick Leave"
		with self.assertRaises(frappe.ValidationError):
			policy.validate_consultant_leave(other)

	def test_staff_cannot_apply_mco(self):
		staff = self._employee("Staff")
		doc = frappe.new_doc("Leave Application")
		doc.update({"employee": staff, "leave_type": "Monthly Consultant Off"})
		with self.assertRaises(frappe.ValidationError):
			policy.validate_consultant_leave(doc)
		doc.leave_type = "Casual Leave"
		policy.validate_consultant_leave(doc)

	def test_leave_type_is_negative_allowed_and_not_lwp(self):
		leave_type = frappe.get_doc("Leave Type", "Monthly Consultant Off")
		self.assertEqual((leave_type.allow_negative, leave_type.is_lwp), (1, 0))

	def test_latest_of_several_submitted_runs_wins(self):
		emp = self.cid
		self._run(date(2019, 2, 1), closing_off=0, opening=0, submitted=True)  # closing 4
		self._run(date(2019, 3, 1), closing_off=2.5, opening=0, submitted=True)  # closing 1.5
		self._run(date(2019, 1, 1), closing_off=0, opening=5, submitted=True)  # closing 9, older
		self.assertEqual(policy.mco_balance(emp, DAY)["carry_in"], 1.5)

	def test_submitted_run_of_current_month_is_excluded(self):
		emp = self.cid
		self._run(date(2019, 4, 1), closing_off=2.5, opening=0, submitted=True)  # closing 1.5
		self._run(date(2019, 5, 1), closing_off=0, opening=5, submitted=True)  # this month
		self.assertEqual(policy.mco_balance(emp, DAY)["carry_in"], 1.5)

	def test_saved_zero_paid_days_means_zero(self):
		emp = self._employee("Consultant", joined=date(2019, 5, 10))
		self._attend(emp, date(2019, 5, 10))
		frappe.db.set_single_value(HR_SETTINGS, "consultant_leaves_per_month", 0)
		balance = policy.mco_balance(emp, DAY)
		self.assertEqual(balance["per_month"], 0)
		self.assertEqual(balance["available"], -13)

	def test_group_setting_must_be_a_group_option(self):
		settings = frappe.get_single(HR_SETTINGS)
		settings.consultant_payroll_group = "Consultent"
		with self.assertRaises(frappe.ValidationError):
			settings.save(ignore_permissions=True)
		settings = frappe.get_doc(HR_SETTINGS)
		settings.consultant_payroll_group = "Consultant"
		settings.save(ignore_permissions=True)

	def test_consultant_with_mco_unset_still_limited(self):
		frappe.db.set_single_value(CONNECT_SETTINGS, "mco_leave_type", "")
		emp = self.cid
		doc = frappe.new_doc("Leave Application")
		doc.update({"employee": emp, "leave_type": "Casual Leave"})
		with self.assertRaises(frappe.ValidationError):
			policy.validate_consultant_leave(doc)
		doc.leave_type = None  # the mandatory check reports a blank type
		policy.validate_consultant_leave(doc)
		staff = frappe.new_doc("Leave Application")
		staff.update({"employee": self._employee("Staff"), "leave_type": None})
		policy.validate_consultant_leave(staff)

	def test_fee_run_reads_consultant_group(self):
		frappe.db.set_single_value(HR_SETTINGS, "consultant_payroll_group", "CST")
		emp = self._employee("CST", custom_monthly_gross=1000)
		run = frappe.get_doc({"doctype": "Consultant Fee Run", "fee_month": MONTH, "company": seed.COMPANY})
		ConsultantFeeRun.get_consultants(run)
		self.assertIn(emp, [row.employee for row in run.items])
		# an employee of the old group name is no longer listed under the new setting
		plain = self._employee("Consultant", custom_monthly_gross=1000)
		ConsultantFeeRun.get_consultants(run)
		self.assertNotIn(plain, [row.employee for row in run.items])


class TestConsultantTenure(TenureTestCase):
	def test_tenure_skips_consultant_probation_keeps_contract(self):
		end = add_days(frappe.utils.today(), 200)
		consultant = self._emp(
			"Cons", custom_payroll_group="Consultant", employment_type="Employee", contract_end_date=end
		)
		trainee = self._emp("Cons2", custom_payroll_group="Consultant", employment_type="Trainee")
		staff = self._emp("Staff2", employment_type="Employee")
		kinds = lambda name: [m.review_type for m in milestones(name)]
		self.assertEqual(kinds(consultant), ["Contract"])
		self.assertEqual(kinds(trainee), [])
		self.assertEqual(kinds(staff), ["Probation"])

	def test_consultant_of_a_probation_type_gets_no_probation(self):
		consultant = self._emp("Cons3", custom_payroll_group="Consultant", employment_type="Faculty")
		self.assertEqual(milestones(consultant), [])
