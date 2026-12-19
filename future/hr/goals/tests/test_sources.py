import random

import frappe
from frappe.utils import add_days, getdate, today

from future.hr.goals import daily, sources
from future.hr.performance.tests.utils import PerformanceTestCase
from future.mobile.tests import seed

PAL = "Payment Approval Log"
REPORT = "future.future.report.goal_achievement.goal_achievement"
ITEM = "Goaltest Fee"
CUSTOMER = "Goaltest Customer"
ABBR = "ANT"


class TestGoalSources(PerformanceTestCase):
	def setUp(self):
		super().setUp()
		self._org()
		self.set_settings(goals_enabled=1)
		self.goals = []
		self.assignments = []

	def tearDown(self):
		frappe.set_user("Administrator")
		for name in self.goals:
			frappe.delete_doc("Goal", name, force=True, ignore_permissions=True)
		for name in self.assignments:
			frappe.delete_doc("Goal Assignment", name, force=True, ignore_permissions=True)
		super().tearDown()

	# fixtures

	def _lead(self, owner):
		return (
			frappe.get_doc(
				{
					"doctype": "Lead",
					"first_name": "Goaltest",
					"mobile_no": "9" + str(random.randint(10**8, 10**9 - 1)),
					"lead_owner": owner,
				}
			)
			.insert(ignore_permissions=True)
			.name
		)

	def _log(self, lead=None, status="Approved", submit=True, **fields):
		doc = frappe.get_doc(
			{
				"doctype": PAL,
				"lead_reference": lead,
				"payment_status": status,
				"date": today(),
				"student_name": "Goaltest",
				**fields,
			}
		)
		doc.insert(ignore_permissions=True)
		if submit:
			doc.submit()
		return doc

	def _old(self, log, day):
		"""A log approved before the stamp existed: no credited_to / approved_on, only its date."""
		frappe.db.set_value(PAL, log.name, {"credited_to": None, "approved_on": None, "date": day})

	def _goal(self, source, target, employee=None, start=None, end=None, **fields):
		doc = frappe.get_doc(
			{
				"doctype": "Goal",
				"goal_name": f"Goaltest {source}",
				"employee": employee or self.emp,
				"start_date": start or add_days(today(), -10),
				"end_date": end or add_days(today(), 20),
				"custom_source": source,
				"custom_target_value": target,
				"custom_unit": "Amount (₹)" if source == "Fee Revenue" else "Number",
				**fields,
			}
		).insert(ignore_permissions=True)
		self.goals.append(doc.name)
		return doc.name

	def _masters(self):
		if not frappe.db.exists("Item", ITEM):
			frappe.get_doc(
				{
					"doctype": "Item",
					"item_code": ITEM,
					"item_group": "All Item Groups",
					"stock_uom": "Nos",
					"is_stock_item": 0,
					# India Compliance asks every item for one (any existing code will do)
					"gst_hsn_code": frappe.get_all(
						"GST HSN Code", {"name": ("like", "______%")}, pluck="name", limit=1
					)[0],
				}
			).insert(ignore_permissions=True)
		if not frappe.db.exists("Customer", CUSTOMER):
			frappe.get_doc(
				{"doctype": "Customer", "customer_name": CUSTOMER, "customer_type": "Individual"}
			).insert(ignore_permissions=True)

	def _invoice(self, log, amount, submit=True, return_against=None):
		self._masters()
		qty = -1 if return_against else 1
		doc = frappe.get_doc(
			{
				"doctype": "Sales Invoice",
				"company": seed.COMPANY,
				"customer": CUSTOMER,
				"posting_date": today(),
				"due_date": today(),
				"debit_to": f"Debtors - {ABBR}",
				"custom_payment_approval_log": log,
				"is_return": 1 if return_against else 0,
				"return_against": return_against,
				"items": [
					{
						"item_code": ITEM,
						"qty": qty,
						"rate": amount,
						"income_account": f"Sales - {ABBR}",
						"cost_center": f"Main - {ABBR}",
					}
				],
			}
		)
		doc.insert(ignore_permissions=True)
		if submit:
			doc.submit()
		return doc.name

	# the stamp on the Payment Approval Log

	def test_stamps_credited_to_and_approved_on(self):
		lead = self._lead(self.emp_user)
		log = self._log(lead)
		row = frappe.db.get_value(PAL, log.name, ["credited_to", "approved_on"], as_dict=True)
		self.assertEqual(row.credited_to, self.emp_user)
		self.assertEqual(getdate(row.approved_on), getdate(today()))
		for fieldname in ("credited_to", "approved_on"):
			self.assertTrue(frappe.get_meta(PAL).get_field(fieldname).read_only)
		# a rejected log is not stamped
		rejected = self._log(self._lead(self.emp_user), status="Rejected")
		row = frappe.db.get_value(PAL, rejected.name, ["credited_to", "approved_on"], as_dict=True)
		self.assertFalse(row.credited_to)
		self.assertFalse(row.approved_on)

	# admissions

	def test_admissions_count_in_period_for_owner_at_approval(self):
		lead = self._lead(self.emp_user)
		log = self._log(lead)
		# the lead moves on after approval: the admission stays with whoever owned it then
		frappe.db.set_value("Lead", lead, "lead_owner", self.other_user)
		start, end = add_days(today(), -5), add_days(today(), 5)
		self.assertEqual(sources.admission_logs(self.emp_user, start, end), [log.name])
		self.assertEqual(sources.admission_logs(self.other_user, start, end), [])
		# outside the period
		self.assertEqual(sources.admission_logs(self.emp_user, add_days(today(), 1), end), [])
		self.assertEqual(sources.admission_logs(self.emp_user, start, add_days(today(), -1)), [])

	def test_old_logs_fall_back_to_lead_owner_and_date(self):
		lead = self._lead(self.emp_user)
		log = self._log(lead)
		self._old(log, add_days(today(), -40))
		frappe.db.set_value("Lead", lead, "lead_owner", self.other_user)
		around = (add_days(today(), -45), add_days(today(), -35))
		self.assertEqual(sources.admission_logs(self.other_user, *around), [log.name])
		self.assertEqual(sources.admission_logs(self.emp_user, *around), [])
		self.assertEqual(sources.admission_logs(self.other_user, add_days(today(), -5), today()), [])

	def test_student_service_logs_excluded(self):
		log = self._log(self._lead(self.emp_user))
		frappe.db.set_value(PAL, log.name, "from_student_service", 1)
		self.assertEqual(sources.admission_logs(self.emp_user, add_days(today(), -1), today()), [])

	def test_rejected_and_cancelled_logs_excluded(self):
		self._log(self._lead(self.emp_user), status="Rejected")
		self._log(self._lead(self.emp_user), submit=False)  # approved but still a draft
		cancelled = self._log(self._lead(self.emp_user))
		window = (add_days(today(), -1), today())
		self.assertEqual(sources.admission_logs(self.emp_user, *window), [cancelled.name])
		# cancelled after approval: stops counting on the next refresh (review focus 3)
		cancelled.cancel()
		self.assertEqual(sources.admission_logs(self.emp_user, *window), [])

	# revenue

	def test_revenue_sums_invoices_minus_returns(self):
		one = self._log(self._lead(self.emp_user)).name
		two = self._log(self._lead(self.emp_user)).name
		other = self._log(self._lead(self.other_user)).name
		inv1 = self._invoice(one, 50000)
		inv2 = self._invoice(two, 30000)
		self._invoice(two, 99999, submit=False)  # a draft does not count
		self._invoice(other, 70000)  # someone else's log
		ret = self._invoice(two, 10000, return_against=inv2)
		amount, invoices = sources.revenue([one, two])
		self.assertEqual(amount, 70000)
		self.assertEqual(set(invoices), {inv1, inv2, ret})
		self.assertEqual(sources.revenue([]), (0.0, []))

	# refresh, daily

	def test_refresh_sets_goal_value_and_progress(self):
		self.assertEqual(frappe.allowed_http_methods_for_whitelisted_func[sources.refresh], ["POST"])
		one = self._log(self._lead(self.emp_user)).name
		self._log(self._lead(self.emp_user))
		self._invoice(one, 150000)
		admissions = self._goal("Admissions", 4)
		revenue = self._goal("Fee Revenue", 300000)
		result = sources.refresh(admissions)
		self.assertEqual(result["value"], 2)
		self.assertEqual(result["count"], 2)
		self.assertEqual(len(result["logs"]), 2)
		doc = frappe.get_doc("Goal", admissions)
		self.assertEqual(doc.custom_achieved_value, 2)
		self.assertEqual(doc.progress, 50)
		self.assertEqual(doc.status, "In Progress")
		result = sources.refresh(revenue)
		self.assertEqual(result["value"], 150000)
		self.assertEqual(len(result["invoices"]), 1)
		doc = frappe.get_doc("Goal", revenue)
		self.assertEqual(doc.custom_achieved_value, 150000)
		self.assertEqual(doc.progress, 50)
		# a manual goal is not calculated
		manual = self._goal("Manual", 5)
		self.assertRaises(frappe.ValidationError, sources.refresh, manual)

	def test_daily_refreshes_only_open_auto_goals(self):
		self._log(self._lead(self.emp_user))
		open_goal = self._goal("Admissions", 2)
		manual = self._goal("Manual", 2)
		closed = self._goal("Admissions", 2)
		frappe.db.set_value("Goal", closed, "status", "Archived")
		ended = self._goal("Admissions", 2, start=add_days(today(), -30), end=add_days(today(), -2))
		future = self._goal("Admissions", 2, start=today())
		# off: nothing
		self.set_settings(goals_enabled=0)
		daily.run()
		self.assertEqual(frappe.db.get_value("Goal", open_goal, "custom_achieved_value"), 0)
		self.set_settings(goals_enabled=1)
		daily.run()
		value = lambda name: frappe.db.get_value("Goal", name, "custom_achieved_value")
		self.assertEqual(value(open_goal), 1)
		self.assertEqual(frappe.db.get_value("Goal", open_goal, "progress"), 50)
		for name in (manual, closed, ended, future):
			self.assertEqual(value(name), 0, name)

	# report, trace

	def test_report_rows_and_overdue(self):
		from future.future.report.goal_achievement import goal_achievement

		self._log(self._lead(self.emp_user))
		live = self._goal("Admissions", 4)
		late = self._goal("Manual", 10, start=add_days(today(), -30), end=add_days(today(), -1))
		sources.refresh(live)
		columns, data = goal_achievement.execute({"department": self.child_dept})[:2]
		labels = [c["label"] for c in columns]
		self.assertEqual(
			labels,
			[
				"Employee",
				"Department",
				"Designation",
				"Goal",
				"Source",
				"Unit",
				"Target",
				"Achieved",
				"% Achieved",
				"Deadline",
				"Status",
				"Overdue",
				"Weight",
				"Colour",
				"Result",
				"Next Step",
				"Employee Score",
			],
		)
		rows = {r["goal"]: r for r in data}
		self.assertEqual(set(rows), {live, late})
		self.assertEqual(rows[live]["achieved"], 1)
		self.assertEqual(rows[live]["percent"], 25)
		self.assertEqual(rows[live]["overdue"], "No")
		self.assertEqual(rows[late]["overdue"], "Yes")
		self.assertEqual(rows[late]["department"], self.child_dept)
		# status and period filters
		data = goal_achievement.execute({"department": self.child_dept, "status": "In Progress"})[1]
		self.assertEqual([r["goal"] for r in data], [live])
		data = goal_achievement.execute({"department": self.child_dept, "from_date": today()})[1]
		self.assertEqual([r["goal"] for r in data], [live])
		# a closed goal past its deadline is not overdue
		frappe.db.set_value("Goal", late, "status", "Completed")
		data = goal_achievement.execute({"department": self.child_dept})[1]
		self.assertEqual({r["goal"]: r["overdue"] for r in data}[late], "No")
		# rows follow the Goal permission rules: the HOD sees the department's goals, others none
		for user, expected in ((self.hod_user, {live, late}), (self.other_user, set())):
			frappe.set_user(user)
			try:
				data = goal_achievement.execute({})[1]
			finally:
				frappe.set_user("Administrator")
			self.assertEqual({r["goal"] for r in data} & {live, late}, expected, user)

	def test_trace_respects_permission(self):
		one = self._log(self._lead(self.emp_user)).name
		inv = self._invoice(one, 1000)
		goal = self._goal("Fee Revenue", 2000)
		for user in (self.emp_user, self.rm_user, self.hod_user, self.hr_user):
			frappe.set_user(user)
			try:
				result = sources.trace(goal)
			finally:
				frappe.set_user("Administrator")
			self.assertEqual([r["name"] for r in result["logs"]], [one], user)
			self.assertEqual([r["name"] for r in result["invoices"]], [inv], user)
		frappe.set_user(self.other_user)
		try:
			self.assertRaises(frappe.PermissionError, sources.trace, goal)
		finally:
			frappe.set_user("Administrator")
		# off: 403 for everyone
		self.set_settings(goals_enabled=0)
		self.assertRaises(frappe.PermissionError, sources.trace, goal)

	def test_refresh_endpoint_as_employee_saves_assigned_goal(self):
		"""The employee may refresh their own assigned goal, which they cannot write directly."""
		self._log(self._lead(self.emp_user))
		self.set_settings(goal_rm_hod_assign=1)  # an RM assigns only with the setting on (Task 1)
		frappe.set_user(self.rm_user)
		try:
			assignment = frappe.get_doc(
				{
					"doctype": "Goal Assignment",
					"goal_name": "Goaltest Admissions",
					"scope": "Individual",
					"employee": self.emp,
					"target_value": 2,
					"unit": "Number",
					"source": "Admissions",
					"start_date": add_days(today(), -5),
					"end_date": add_days(today(), 30),
				}
			).insert(ignore_permissions=True)
		finally:
			frappe.set_user("Administrator")
		self.assignments.append(assignment.name)
		goal = frappe.db.get_value("Goal", {"custom_assignment": assignment.name}, "name")
		self.goals.append(goal)
		frappe.set_user(self.emp_user)
		try:
			self.assertFalse(frappe.has_permission("Goal", "write", goal))
			result = sources.refresh(goal)
		finally:
			frappe.set_user("Administrator")
		self.assertEqual(result["value"], 1)
		self.assertEqual(frappe.db.get_value("Goal", goal, "custom_achieved_value"), 1)
		self.assertEqual(frappe.db.get_value("Goal", goal, "progress"), 50)
