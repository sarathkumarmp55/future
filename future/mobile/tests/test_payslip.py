"""Payslips (Plan 4 Task 6): own submitted list, detail and PDF (PD10, PD13), and the Salary Slip
isolation hooks on every desk, REST, print and HRMS path (PD9).

Seeded: fatma has 2 submitted slips (net 944.000) and a current-month draft; salim has 1
submitted slip. The seeded months follow today's date, so expectations are read from the seed."""

import json
from contextlib import contextmanager
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import getdate, nowdate

from future.hr import salary_privacy
from future.mobile.api.v1 import payslip
from future.mobile.tests.seed import EMPLOYEE_USER, HR_USER, MANAGER_USER, run
from future.mobile.utils import payslip_access

DOCTYPE = "Salary Slip"
DENIED = "You can only view your own payslips."
DENIED_AR = "يمكنك عرض قسائم راتبك فقط."
MISSING = "Sal Slip/X/00009"
SEED_USERS = (EMPLOYEE_USER, MANAGER_USER, HR_USER)


class TestPayslip(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = run()
		frappe.db.commit()
		cls.fatma, cls.salim = cls.seed["employee"], cls.seed["manager"]
		names = cls.seed["payslips"][cls.fatma]
		cls.submitted = frappe.get_all(
			DOCTYPE,
			filters={"name": ("in", names), "docstatus": 1},
			fields=["name", "start_date"],
			order_by="start_date desc",
		)
		cls.draft = frappe.get_all(DOCTYPE, {"name": ("in", names), "docstatus": 0}, pluck="name")[0]
		cls.salim_slip = cls.seed["payslips"][cls.salim][0]
		cls.roles = {user: set(frappe.get_roles(user)) for user in SEED_USERS}
		# These tests assume hr_api's default admin roles; Edfuture's after_migrate adds Salary Viewer.
		cls.saved_admin_roles = frappe.get_all(
			"HR App Routing Role",
			filters={"parenttype": "HR App Settings", "parentfield": "payslip_admin_roles"},
			pluck="role",
			order_by="idx",
		)
		set_payslip_admin_roles([])
		frappe.db.commit()

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		set_payslip_admin_roles(cls.saved_admin_roles)
		frappe.db.commit()
		super().tearDownClass()

	def setUp(self):
		# The hooks cache the user's employee and the admin roles per request; a test is not one.
		getattr(frappe.local, "request_cache", {}).clear()
		frappe.set_user(EMPLOYEE_USER)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.local.lang = "en"
		frappe.flags.via_payroll_entry = False
		for user, roles in self.roles.items():
			added = set(frappe.get_roles(user)) - roles
			if added:
				frappe.get_doc("User", user).remove_roles(*added)

	def _denied(self, regex=DENIED):
		return self.assertRaisesRegex(frappe.PermissionError, regex)

	# --- list, get, pdf

	def test_list_own_submitted(self):
		self.assertEqual(len(self.submitted), 2)
		years = sorted({getdate(s.start_date).year for s in self.submitted}, reverse=True)
		result = payslip.list()
		self.assertEqual(result["years"], years)
		self.assertEqual(result["year"], years[0])
		listed = []
		for year in years:
			slips = payslip.list(year=year)["slips"]
			self.assertEqual(slips, payslip.list(year=str(year))["slips"])
			listed += slips
		self.assertEqual([s["name"] for s in listed], [s.name for s in self.submitted])  # start_date desc
		self.assertNotIn(self.draft, [s["name"] for s in listed])
		for slip in listed:
			self.assertEqual(slip["net_pay"], 944.0)
			self.assertEqual(slip["gross_pay"], 1000.0)
			self.assertEqual(slip["total_deduction"], 56.0)
			self.assertEqual(slip["status"], "Submitted")
			self.assertEqual(slip["precision"], payslip._precision(slip["currency"]))
			self.assertEqual(
				set(slip),
				{
					"name",
					"start_date",
					"end_date",
					"posting_date",
					"currency",
					"precision",
					"gross_pay",
					"total_deduction",
					"net_pay",
					"rounded_total",
					"rounding_disabled",
					"status",
				},
			)
		self.assertEqual(result["slips"], [s for s in listed if getdate(s["start_date"]).year == years[0]])
		empty = payslip.list(year=2000)
		self.assertEqual((empty["year"], empty["slips"], empty["years"]), (2000, [], years))
		for bad in ("x", 1999, 2101, "2026.5", True, "-2026", [2026]):
			with self.subTest(bad), self.assertRaisesRegex(frappe.ValidationError, "Invalid year."):
				payslip.list(year=bad)

	def test_get_lines(self):
		result = payslip.get(self.submitted[0].name)
		self.assertEqual(
			[(r["component"], r["abbr"], r["amount"]) for r in result["earnings"]],
			[("Basic", "B", 800.0), ("Housing Allowance", "HA", 200.0)],
		)
		self.assertEqual(
			[(r["component"], r["abbr"], r["amount"]) for r in result["deductions"]],
			[("Social Security", "SS", 56.0)],
		)
		self.assertEqual(
			(result["gross_pay"], result["total_deduction"], result["net_pay"], result["precision"]),
			(1000.0, 56.0, 944.0, payslip._precision(result["currency"])),
		)
		self.assertEqual(result["status"], "Submitted")
		self.assertEqual(result["employee_name"], "Fatma Al-Balushi")
		text = json.dumps(result, default=str)
		self.assertNotIn("formula", text)
		self.assertNotIn("condition", text)

	def test_get_skips_statistical_and_not_in_total_rows(self):
		doc = frappe.get_doc(DOCTYPE, self.submitted[0].name)
		rows = [
			frappe._dict(salary_component="S", abbr="S", amount=5, idx=3, statistical_component=1),
			frappe._dict(salary_component="N", abbr="N", amount=6, idx=4, do_not_include_in_total=1),
			frappe._dict(salary_component="Z", abbr="Z", amount=7, idx=0),
		]
		lines = payslip._lines([*rows, *doc.earnings], 3)
		self.assertEqual([r["abbr"] for r in lines], ["Z", "B", "HA"])

	def test_other_or_draft_slip_is_403(self):
		for name in (self.salim_slip, self.draft, MISSING, ""):
			for endpoint in (payslip.get, payslip.pdf):
				with self.subTest(name=name, endpoint=endpoint.__name__), self._denied():
					endpoint(name)
		frappe.local.lang = "ar"
		with self._denied(DENIED_AR):
			payslip.get(self.salim_slip)

	def test_pdf_bytes(self):
		name = self.submitted[0].name
		start = getdate(self.submitted[0].start_date)
		for lang in ("en", "ar"):
			with self.subTest(lang):
				frappe.local.lang = lang
				frappe.local.response = frappe._dict()
				payslip.pdf(name)
				response = frappe.local.response
				self.assertEqual(response.type, "pdf")
				self.assertEqual(response.filecontent[:5], b"%PDF-")
				self.assertEqual(response.filename, f"Payslip-{start:%Y-%m}.pdf")

	def test_pdf_ignores_client_print_args(self):
		frappe.local.form_dict.update(
			{
				"format": "Salary Slip with Year to Date",
				"letterhead": "Evil",
				"no_letterhead": 1,
				"key": "abc",
				"pdf_generator": "chrome",
			}
		)
		frappe.local.lang = "ar"
		try:
			with patch("frappe.utils.print_format.download_pdf") as download:
				payslip.pdf(self.submitted[0].name)
		finally:
			for key in ("format", "letterhead", "no_letterhead", "key", "pdf_generator"):
				frappe.local.form_dict.pop(key, None)
		args, kwargs = download.call_args
		self.assertEqual(args, (DOCTYPE, self.submitted[0].name))
		self.assertEqual(kwargs["format"], frappe.get_meta(DOCTYPE).default_print_format or "Standard")
		self.assertEqual(kwargs["format"], "Standard")
		self.assertIsNone(kwargs["letterhead"])
		self.assertEqual(kwargs["no_letterhead"], 0)
		self.assertEqual(kwargs["language"], "ar")
		self.assertNotIn("pdf_generator", kwargs)
		self.assertNotIn("key", frappe.local.form_dict)

	def test_no_employee(self):
		frappe.set_user("Administrator")
		for call in (payslip.list, lambda: payslip.get(self.salim_slip)):
			with self.assertRaisesRegex(frappe.PermissionError, "No active employee"):
				call()

	# --- hooks

	def test_hooks_isolate_slips(self):
		"""Every path, as fatma, with and without her Employee User Permission (R3: a client site
		may have none, so the hooks alone must isolate)."""
		own = sorted(s.name for s in self.submitted)
		frappe.set_user("Administrator")
		rows = self._slip_child_rows([self.salim_slip, self.draft, own[0]])
		try:
			self._assert_isolated(own)
			with without_employee_user_permission(EMPLOYEE_USER):
				self._assert_isolated(own)
		finally:
			frappe.set_user("Administrator")
			for doctype, name in rows:
				frappe.db.delete(doctype, name)

	def _slip_child_rows(self, slips):
		"""A leave-balance, timesheet and loan row on each of `slips` (none are seeded: leave
		balances show on slips only with Payroll Settings show_leave_balances_in_salary_slip)."""
		rows = []
		tables = {
			"Salary Slip Leave": ("leave_details", {"leave_type": "Casual Leave", "available_leaves": 9}),
			"Salary Slip Timesheet": ("timesheets", {"working_hours": 8}),
			"Salary Slip Loan": ("loans", {"total_payment": 25}),
		}
		for doctype, (parentfield, values) in tables.items():
			for slip in slips:
				row = frappe.get_doc(
					{
						"doctype": doctype,
						"parent": slip,
						"parenttype": DOCTYPE,
						"parentfield": parentfield,
						"idx": 99,
						**values,
					}
				)
				row.db_insert()
				rows.append((doctype, row.name))
		return rows

	def _assert_isolated(self, own):
		from frappe import client
		from frappe.desk import reportview
		from frappe.desk.form.load import getdoc
		from frappe.utils.print_format import download_pdf
		from frappe.www.printview import get_html_and_style

		frappe.set_user(EMPLOYEE_USER)
		salim_doc = frappe.get_doc(DOCTYPE, self.salim_slip)
		draft_doc = frappe.get_doc(DOCTYPE, self.draft)
		for doc in (salim_doc, draft_doc):
			for ptype in ("read", "print", "write", "cancel"):
				self.assertFalse(frappe.has_permission(DOCTYPE, ptype, doc), (doc.name, ptype))
		self.assertTrue(frappe.has_permission(DOCTYPE, "read", own[0]))
		self.assertTrue(frappe.has_permission(DOCTYPE, "print", own[0]))

		self.assertEqual(sorted(frappe.get_list(DOCTYPE, pluck="name")), own)
		self.assertEqual(sorted(r.name for r in client.get_list(DOCTYPE, limit_page_length=0)), own)
		self.assertEqual(client.get_count(DOCTYPE), 2)
		self.assertEqual(client.get_value(DOCTYPE, "name", {"name": self.salim_slip}), {})
		self.assertEqual(client.get_value(DOCTYPE, "net_pay", {"employee": self.salim}), {})
		frappe.local.form_dict = frappe._dict(doctype=DOCTYPE, fields=json.dumps(["name"]))
		try:
			data = reportview.get()
			self.assertEqual(sorted(v[0] for v in data["values"]), own)
			self.assertEqual(reportview.get_count(), 2)
		finally:
			frappe.local.form_dict = frappe._dict()
		# The child rows: only her submitted slips' lines, no Salary Structure (formula) rows.
		lines = client.get_list(
			"Salary Detail", fields=["parent", "parenttype"], parent=DOCTYPE, limit_page_length=0
		)
		self.assertEqual(sorted({r.parent for r in lines}), own)
		self.assertEqual({r.parenttype for r in lines}, {DOCTYPE})
		# The other child tables (rows on salim's slip, her draft and her first slip).
		# Salary Slip Loan has a field on the slip only with the Lending app; without it, frappe
		# refuses the child query outright.
		meta = frappe.get_meta(DOCTYPE)
		for table in ("Salary Slip Leave", "Salary Slip Timesheet", "Salary Slip Loan"):
			with self.subTest(table=table):
				if table not in {f.options for f in meta.get_table_fields()}:
					with self.assertRaises(frappe.PermissionError):
						client.get_list(table, fields=["parent"], parent=DOCTYPE)
					continue
				rows = client.get_list(table, fields=["parent"], parent=DOCTYPE, limit_page_length=0)
				self.assertEqual({r.parent for r in rows}, {own[0]})
		self.assertTrue(
			{"Salary Slip Leave", "Salary Slip Timesheet"} <= {f.options for f in meta.get_table_fields()}
		)

		for name in (self.salim_slip, self.draft):
			with self.subTest(name=name):
				with self.assertRaises(frappe.PermissionError):
					client.get(DOCTYPE, name)
				with self.assertRaises(frappe.PermissionError):
					getdoc(DOCTYPE, name)
				with self.assertRaises(frappe.PermissionError):
					get_html_and_style(DOCTYPE, name, "Standard")
				with self.assertRaises(frappe.PermissionError):
					download_pdf(DOCTYPE, name)
				# (HRMS 16 has no hrms.api.download_salary_slip any more; download_pdf is its path.)
				frappe.clear_messages()
				frappe.local.response = frappe._dict()

	def test_hooks_leave_hr_and_finance_alone(self):
		"""HR keeps stock permissions; finance only when HR App Settings lists its role. The finance
		user is fatma with Accounts User added and her Employee User Permission removed (frappe
		strips Employee roles from a user without an Employee, so a fresh finance user could not
		read slips at all)."""
		frappe.set_user("Administrator")
		every = sorted(frappe.get_all(DOCTYPE, pluck="name"))
		self.assertTrue({self.salim_slip, self.draft, *[s.name for s in self.submitted]} <= set(every))
		own = sorted(s.name for s in self.submitted)
		frappe.set_user(HR_USER)
		self._assert_sees_all(HR_USER, every)

		frappe.set_user("Administrator")
		self.assertFalse(payslip_access.is_payslip_admin(EMPLOYEE_USER))
		self.assertFalse(payslip_access.is_payslip_admin(MANAGER_USER))
		self.assertEqual(payslip_access.payslip_admin_roles(), frozenset({"HR User", "HR Manager"}))
		with without_employee_user_permission(EMPLOYEE_USER):
			frappe.get_doc("User", EMPLOYEE_USER).add_roles("Accounts User", "System Manager")
			frappe.set_user(EMPLOYEE_USER)
			# Default: finance and System Manager are not payslip admins.
			self.assertFalse(payslip_access.is_payslip_admin(EMPLOYEE_USER))
			self.assertEqual(sorted(frappe.get_list(DOCTYPE, pluck="name")), own)
			self.assertFalse(frappe.has_permission(DOCTYPE, "read", self.salim_slip))
			frappe.set_user("Administrator")
			frappe.get_doc("User", EMPLOYEE_USER).remove_roles("System Manager")
			set_payslip_admin_roles(["Accounts User"])
			try:
				frappe.set_user(EMPLOYEE_USER)
				self._assert_sees_all(EMPLOYEE_USER, every)
			finally:
				frappe.set_user("Administrator")
				set_payslip_admin_roles([])
			frappe.set_user(EMPLOYEE_USER)
			self.assertEqual(sorted(frappe.get_list(DOCTYPE, pluck="name")), own)
			frappe.set_user("Administrator")

		self.assertEqual(payslip_access.query_conditions("Guest"), "1=0")
		self.assertEqual(payslip_access.child_query_conditions("Guest", "Salary Detail"), "1=0")
		self.assertFalse(
			payslip_access.has_permission(
				frappe._dict(employee=self.salim, docstatus=1), "read", EMPLOYEE_USER
			)
		)

	def test_payslip_admin_roles_refuse_everyone_roles(self):
		frappe.set_user("Administrator")
		for role in ("Employee", "Employee Self Service", "Leave Approver", "All"):
			with (
				self.subTest(role),
				self.assertRaisesRegex(frappe.ValidationError, f"{role} cannot be a payslip admin role"),
			):
				set_payslip_admin_roles([role])
		self.assertEqual(payslip_access.payslip_admin_roles(), frozenset({"HR User", "HR Manager"}))

	def _assert_sees_all(self, user, every):
		self.assertTrue(payslip_access.is_payslip_admin(user))
		self.assertEqual(sorted(frappe.get_list(DOCTYPE, pluck="name")), every)
		self.assertTrue(frappe.has_permission(DOCTYPE, "read", self.salim_slip))
		self.assertTrue(frappe.has_permission(DOCTYPE, "read", self.draft))
		self.assertIs(payslip_access.has_permission(frappe._dict(employee="x"), "read", user), True)
		self.assertEqual(payslip_access.query_conditions(user), "")
		for table in payslip_access.SLIP_CHILD_TABLES:
			self.assertEqual(payslip_access.child_query_conditions(user, table), "")

	# --- with Edfuture salary privacy on (future.hr.salary_privacy decides who sees others' pay)

	@contextmanager
	def _salary_privacy(self, viewer=None, unlocked=False):
		"""Salary Privacy Settings enabled, inside a web request. `viewer`: a user given the Salary
		Viewer role and an approved PIN record, unlocked or not."""
		frappe.set_user("Administrator")
		salary_privacy.ensure_setup()
		if viewer:
			frappe.get_doc("User", viewer).add_roles(salary_privacy.DEFAULT_VIEWER_ROLE)
			pin = frappe.get_doc({"doctype": salary_privacy.PIN_DT, "user": viewer}).insert()
			pin.db_set("pin_set_on", frappe.utils.now_datetime())
			if unlocked:
				now = frappe.utils.now_datetime()
				salary_privacy._save_unlock(viewer, now, frappe.utils.add_to_date(now, minutes=15))
		frappe.db.set_single_value(salary_privacy.SETTINGS, "enabled", 1)
		frappe.clear_cache(doctype=salary_privacy.SETTINGS)
		request = frappe._dict(path="/api/method/x", headers={}, host=None, method="GET")
		try:
			with patch.object(frappe.local, "request", request, create=True):
				salary_privacy.clear_memo()
				getattr(frappe.local, "request_cache", {}).clear()
				yield
		finally:
			frappe.set_user("Administrator")
			frappe.db.set_single_value(salary_privacy.SETTINGS, "enabled", 0)
			frappe.clear_cache(doctype=salary_privacy.SETTINGS)
			salary_privacy.clear_memo()
			getattr(frappe.local, "request_cache", {}).clear()
			if viewer:
				frappe.cache.delete_value(salary_privacy._unlock_key(viewer))
				frappe.db.delete(salary_privacy.PIN_DT, {"user": viewer})

	def _salim_detail_rows(self):
		return {
			r.parent
			for r in frappe.get_list(
				"Salary Detail",
				filters={"parent": self.salim_slip},
				fields=["parent"],
				parent_doctype=DOCTYPE,
				limit=0,
			)
		}

	def test_salary_privacy_unlocked_viewer_reads_others_slips(self):
		"""(a) An unlocked Salary Viewer with no HR role (fatma, Employee role, her Employee User
		Permission removed) reads salim's slip and its earnings rows."""
		with without_employee_user_permission(EMPLOYEE_USER):
			with self._salary_privacy(viewer=EMPLOYEE_USER, unlocked=True):
				frappe.set_user(EMPLOYEE_USER)
				self.assertFalse(payslip_access.is_payslip_admin(EMPLOYEE_USER))
				self.assertTrue(payslip_access.sees_every_slip(EMPLOYEE_USER))
				self.assertTrue(frappe.has_permission(DOCTYPE, "read", self.salim_slip))
				self.assertIn(self.salim_slip, frappe.get_list(DOCTYPE, pluck="name", limit=0))
				self.assertEqual(self._salim_detail_rows(), {self.salim_slip})

	def test_salary_privacy_locked_viewer_sees_only_own(self):
		"""(b) The same viewer without an unlock: only her own slips."""
		with without_employee_user_permission(EMPLOYEE_USER):
			with self._salary_privacy(viewer=EMPLOYEE_USER, unlocked=False):
				frappe.set_user(EMPLOYEE_USER)
				self.assertFalse(payslip_access.sees_every_slip(EMPLOYEE_USER))
				self.assertFalse(frappe.has_permission(DOCTYPE, "read", self.salim_slip))
				self.assertNotIn(self.salim_slip, frappe.get_list(DOCTYPE, pluck="name", limit=0))
				self.assertEqual(self._salim_detail_rows(), set())
				own = sorted(s.name for s in self.submitted)
				self.assertEqual(sorted(frappe.get_list(DOCTYPE, pluck="name", limit=0)), own)

	def test_salary_privacy_hr_manager_cannot_read_others(self):
		"""(c) Salary privacy never lets HR roles through; payslip_access agrees instead of
		answering with its own HR list."""
		frappe.set_user("Administrator")
		frappe.get_doc("User", HR_USER).add_roles("HR Manager")
		with self._salary_privacy():
			frappe.set_user(HR_USER)
			self.assertTrue(payslip_access.is_payslip_admin(HR_USER))
			self.assertFalse(payslip_access.sees_every_slip(HR_USER))
			self.assertFalse(frappe.has_permission(DOCTYPE, "read", self.salim_slip))
			self.assertNotIn(self.salim_slip, frappe.get_list(DOCTYPE, pluck="name", limit=0))
			self.assertEqual(self._salim_detail_rows(), set())
		# Privacy off again: HR sees every slip, as before.
		frappe.set_user(HR_USER)
		self.assertTrue(frappe.has_permission(DOCTYPE, "read", self.salim_slip))

	def test_salary_privacy_outside_a_request_keeps_payslip_admins(self):
		"""Salary privacy does not apply outside web requests (payroll jobs); nor does its rule here."""
		frappe.set_user("Administrator")
		frappe.get_doc("User", HR_USER).add_roles("HR Manager")
		frappe.db.set_single_value(salary_privacy.SETTINGS, "enabled", 1)
		frappe.clear_cache(doctype=salary_privacy.SETTINGS)
		salary_privacy.clear_memo()
		try:
			self.assertTrue(salary_privacy.active())
			self.assertTrue(payslip_access.sees_every_slip(HR_USER))
		finally:
			frappe.db.set_single_value(salary_privacy.SETTINGS, "enabled", 0)
			frappe.clear_cache(doctype=salary_privacy.SETTINGS)
			salary_privacy.clear_memo()

	def test_ensure_salary_viewer_payslip_admin(self):
		frappe.set_user("Administrator")
		salary_privacy.ensure_setup()
		try:
			payslip_access.ensure_salary_viewer_payslip_admin()
			payslip_access.ensure_salary_viewer_payslip_admin()  # idempotent
			roles = frappe.get_all(
				"HR App Routing Role",
				filters={"parenttype": "HR App Settings", "parentfield": "payslip_admin_roles"},
				pluck="role",
			)
			self.assertEqual(roles, [salary_privacy.DEFAULT_VIEWER_ROLE])
		finally:
			set_payslip_admin_roles([])
		for hook in ("after_install", "after_migrate"):
			self.assertIn(
				"future.mobile.utils.payslip_access.ensure_salary_viewer_payslip_admin",
				frappe.get_hooks(hook, app_name="future"),
			)

	def test_payroll_by_hr_manager_still_works(self):
		"""A Payroll Entry-style run (frappe.flags.via_payroll_entry) by an HR Manager creates,
		submits, prints and cancels a slip under the hooks; the cancelled slip is then refused to
		its own employee with the same message."""
		frappe.set_user("Administrator")
		frappe.get_doc("User", HR_USER).add_roles("HR Manager")
		month = frappe.utils.get_first_day(nowdate())
		self.assertFalse(
			frappe.db.exists(DOCTYPE, {"employee": self.salim, "start_date": month, "docstatus": ["!=", 2]})
		)
		frappe.set_user(HR_USER)
		frappe.flags.via_payroll_entry = True
		name = None
		try:
			doc = frappe.get_doc(
				{
					"doctype": DOCTYPE,
					"employee": self.salim,
					"company": self.seed["company"],
					"payroll_frequency": "Monthly",
					"start_date": month,
					"end_date": frappe.utils.get_last_day(month),
					"posting_date": nowdate(),
				}
			).insert()
			name = doc.name
			doc.submit()
			self.assertEqual(doc.net_pay, 1888.0)
			self.assertIn(name, frappe.get_list(DOCTYPE, pluck="name"))
			frappe.local.response = frappe._dict()
			from frappe.utils.print_format import download_pdf

			download_pdf(DOCTYPE, name, format="Standard")
			self.assertEqual(frappe.local.response.filecontent[:5], b"%PDF-")
			doc.reload()
			doc.cancel()
			frappe.flags.via_payroll_entry = False

			frappe.set_user(MANAGER_USER)  # salim, on his own cancelled slip
			for endpoint in (payslip.get, payslip.pdf):
				with self._denied():
					endpoint(name)
			self.assertNotIn(name, frappe.get_list(DOCTYPE, pluck="name"))
		finally:
			frappe.flags.via_payroll_entry = False
			frappe.set_user("Administrator")
			if name:
				if frappe.db.get_value(DOCTYPE, name, "docstatus") == 1:
					frappe.get_doc(DOCTYPE, name).cancel()
				frappe.delete_doc(DOCTYPE, name, force=1, ignore_permissions=True)
				frappe.db.delete("Deleted Document", {"deleted_doctype": DOCTYPE, "deleted_name": name})
			frappe.local.response = frappe._dict()


@contextmanager
def without_employee_user_permission(user):
	"""`user`'s Employee User Permissions removed for the block, restored after it."""
	current = frappe.session.user
	frappe.set_user("Administrator")
	saved = frappe.get_all("User Permission", {"user": user, "allow": "Employee"}, ["*"], limit=0)
	assert saved, user
	frappe.db.delete("User Permission", {"user": user, "allow": "Employee"})
	frappe.clear_cache(user=user)
	frappe.set_user(current)
	try:
		yield
	finally:
		frappe.set_user("Administrator")
		for row in saved:
			frappe.get_doc({**row, "doctype": "User Permission"}).db_insert()
		frappe.clear_cache(user=user)
		frappe.set_user(current)


def set_payslip_admin_roles(roles):
	settings = frappe.get_single("HR App Settings")
	settings.set("payslip_admin_roles", [{"role": role} for role in roles])
	settings.save()
