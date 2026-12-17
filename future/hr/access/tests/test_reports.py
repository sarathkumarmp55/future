"""Employee Access: the report guard (future.hr.access.reports) chained inside Salary Privacy's run_report /
export_report, and the access seeding (future.hr.access.seed.grant_access) it relies on."""

import json
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from future.hr import salary_privacy
from future.hr.access import reports, seed, settings
from future.hr.access.tests import test_scope as ts
from future.mobile.connect.context import clear_settings_cache
from future.mobile.tests import seed as test_seed

SETTINGS = "Future HR Settings"
ATTENDANCE_SHEET = "Monthly Attendance Sheet"
CTC = "Employee CTC Break-up"
TAX = "Income Tax Computation"
# the Desk sends the report's JS filter definitions with every run (validate_filters_permissions)
JS_EMPLOYEE_FILTER = [{"fieldname": "employee", "fieldtype": "Link", "options": "Employee"}]


class TestAccessReports(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		test_seed.run()
		frappe.db.commit()

	def setUp(self):
		frappe.set_user("Administrator")
		self.addCleanup(self._rollback)
		if not frappe.db.exists("Employee Access Report", {"parent": SETTINGS}):
			settings.seed_defaults()
		self.manager = ts._user("manager", ["Employee"])
		self.plain = ts._user("plain", ["Employee"])
		self.hr = ts._user("hr", ["Employee", "HR User"])
		self.users = (self.manager, self.plain, self.hr)
		self.manager_emp = ts._emp("Manager", user_id=self.manager)
		self.plain_emp = ts._emp("Plain", user_id=self.plain, reports_to=self.manager_emp)
		self.hr_emp = ts._emp("Hr", user_id=self.hr)
		self.outsider = ts._emp("Outsider")
		# ANDed with the hooks; Task 4's switch removes them for real
		frappe.db.delete("User Permission", {"user": ("in", self.users)})
		for user in self.users:
			frappe.cache.hdel("user_permissions", user)
			frappe.clear_cache(user=user)
		settings.clear_cache()

	def _rollback(self):
		frappe.set_user("Administrator")
		frappe.local.form_dict = frappe._dict()
		frappe.db.rollback()
		for doctype in ("Employee", "Salary Slip", "Leave Ledger Entry", "Attendance"):
			frappe.clear_cache(doctype=doctype)
		frappe.clear_cache(doctype=salary_privacy.SETTINGS)
		salary_privacy.clear_memo()
		settings.clear_cache()
		clear_settings_cache()

	def _enable(self, on=1):
		frappe.db.set_single_value(SETTINGS, "employee_access_enabled", on)
		settings.clear_cache()

	def _as(self, user):
		frappe.set_user(user)
		settings.clear_cache()

	def _privacy_on(self):
		salary_privacy.ensure_setup()
		frappe.db.set_single_value(salary_privacy.SETTINGS, "enabled", 1)
		frappe.clear_cache(doctype=salary_privacy.SETTINGS)
		salary_privacy.clear_memo()

	def _attendance_filters(self, **extra):
		return {
			"filter_based_on": "Month",
			"month": "1",
			"year": "2026",
			"company": test_seed.COMPANY,
			"summarized_view": 1,
			**extra,
		}

	def test_monthly_attendance_forced_to_own(self):
		self._enable(1)
		self._as(self.plain)
		# no team and one own employee: a missing filter is filled with it
		self.assertEqual(reports.guard(ATTENDANCE_SHEET, {})["employee"], self.plain_emp)
		self.assertEqual(
			reports.guard(ATTENDANCE_SHEET, {"employee": self.plain_emp})["employee"], self.plain_emp
		)
		with self.assertRaises(frappe.PermissionError):
			reports.guard(ATTENDANCE_SHEET, {"employee": self.outsider})
		with self.assertRaises(frappe.PermissionError):
			reports.guard(ATTENDANCE_SHEET, {"employee": [self.plain_emp, self.outsider]})
		# end to end through the Salary Privacy wrapper, with the role's rights seeded
		self._as("Administrator")
		seed.grant_access()
		self._as(self.plain)
		result = salary_privacy.run_report(
			ATTENDANCE_SHEET, filters=json.dumps(self._attendance_filters()), js_filters=JS_EMPLOYEE_FILTER
		)
		self.assertIn("columns", result)

	def test_rm_can_run_attendance_for_team_member(self):
		self._enable(1)
		seed.grant_access()
		self._as(self.manager)
		filters = self._attendance_filters(employee=self.plain_emp)
		self.assertEqual(reports.guard(ATTENDANCE_SHEET, dict(filters))["employee"], self.plain_emp)
		# the Employee link check would refuse a team member (Employee is own-only); the guard decided it
		result = salary_privacy.run_report(
			ATTENDANCE_SHEET, filters=json.dumps(filters), js_filters=JS_EMPLOYEE_FILTER
		)
		self.assertIn("columns", result)
		# a team: the filter is never guessed
		with self.assertRaisesRegex(frappe.PermissionError, "Choose an employee"):
			reports.guard(ATTENDANCE_SHEET, self._attendance_filters())
		with self.assertRaises(frappe.PermissionError):
			reports.guard(ATTENDANCE_SHEET, self._attendance_filters(employee=self.outsider))

	def test_ctc_breakup_own_only_even_for_rm(self):
		self._enable(1)
		self._as(self.manager)
		with self.assertRaises(frappe.PermissionError):
			reports.guard(CTC, {"employee": self.plain_emp})
		with self.assertRaises(frappe.PermissionError):
			reports.guard(TAX, {"employee": self.plain_emp})
		# own only: the own employee is filled in even though the RM has a team
		self.assertEqual(reports.guard(CTC, {})["employee"], self.manager_emp)
		self.assertEqual(reports.guard(TAX, {"employee": self.manager_emp})["employee"], self.manager_emp)

	def test_income_tax_deductions_refused(self):
		self._enable(1)
		self._as(self.plain)
		with self.assertRaisesRegex(frappe.PermissionError, "not available"):
			reports.guard("Income Tax Deductions", {"employee": self.plain_emp})
		with patch("frappe.desk.query_report.run") as run, self.assertRaises(frappe.PermissionError):
			salary_privacy.run_report("Income Tax Deductions", filters={})
		run.assert_not_called()

	def test_unlisted_hr_report_refused(self):
		self._enable(1)
		self._as(self.plain)
		for report in ("Employee Birthday", "Salary Register", "Employee Analytics"):
			with self.assertRaisesRegex(frappe.PermissionError, "not available", msg=report):
				reports.guard(report, {"employee": self.plain_emp})
		# not an HR report: left alone, prepared runs included; Goal Achievement (Goal is handled elsewhere) too
		for report in ("General Ledger", "Goal Achievement"):
			if frappe.db.exists("Report", report):
				self.assertEqual(reports.guard(report, {"x": 1}), {"x": 1}, report)
				self.assertFalse(reports.guard_run(report, '{"x": 1}', None, True)[2], report)

	def test_export_with_out_of_scope_employee_refused(self):
		self._enable(1)
		self._as(self.manager)
		frappe.local.form_dict = frappe._dict(
			report_name=ATTENDANCE_SHEET,
			filters=json.dumps(self._attendance_filters(employee=self.outsider)),
			file_format_type="CSV",
			export_in_background=1,
		)
		with patch("frappe.enqueue") as enqueue, self.assertRaises(frappe.PermissionError):
			salary_privacy.export_report()
		enqueue.assert_not_called()
		# no team: the own employee is filled in, and the guarded filters are what the job receives
		self._as(self.plain)
		frappe.local.form_dict = frappe._dict(
			report_name="Shift Attendance",
			filters=json.dumps({"company": test_seed.COMPANY}),
			export_in_background=1,
		)
		with patch("frappe.enqueue") as enqueue:
			salary_privacy.export_report()
		self.assertEqual(json.loads(frappe.local.form_dict.filters)["employee"], self.plain_emp)
		self.assertEqual(
			frappe.parse_json(enqueue.call_args.kwargs["form_params"].filters)["employee"], self.plain_emp
		)

	def test_prepared_report_refused_for_restricted_user(self):
		from frappe.core.doctype.prepared_report.prepared_report import make_prepared_report

		self._enable(1)
		seed.grant_access()
		self._as(self.manager)
		with patch("frappe.enqueue") as enqueue, self.assertRaisesRegex(frappe.PermissionError, "live"):
			make_prepared_report(ATTENDANCE_SHEET, {"employee": self.outsider})
		enqueue.assert_not_called()
		self._as(self.hr)  # unrestricted: unchanged
		with patch("frappe.enqueue"):
			self.assertTrue(make_prepared_report(ATTENDANCE_SHEET, {"employee": self.outsider})["name"])

	def test_hr_user_unaffected(self):
		self._enable(1)
		self._as(self.hr)
		filters = {"employee": self.outsider}
		self.assertIs(reports.guard(ATTENDANCE_SHEET, filters), filters)
		self.assertEqual(reports.guard("Salary Register", {}), {})
		self.assertEqual(reports.guard("Income Tax Deductions", {}), {})
		with patch("frappe.desk.query_report.run") as run:
			salary_privacy.run_report(ATTENDANCE_SHEET, filters='{"employee": "X"}', js_filters="[]")
		self.assertEqual(run.call_args.kwargs["filters"], '{"employee": "X"}')
		self.assertEqual(run.call_args.kwargs["js_filters"], "[]")
		self.assertFalse(run.call_args.kwargs["ignore_prepared_report"])

	def test_switch_off_identical(self):
		self._enable(0)
		self._as(self.plain)
		filters = {"employee": self.outsider}
		self.assertIs(reports.guard(ATTENDANCE_SHEET, filters), filters)
		self.assertEqual(reports.guard("Income Tax Deductions", {}), {})
		self.assertEqual(reports.guard("Employee Birthday", {}), {})
		with patch("frappe.desk.query_report.run") as run:
			salary_privacy.run_report(
				ATTENDANCE_SHEET, filters='{"employee": "X"}', js_filters=JS_EMPLOYEE_FILTER
			)
		self.assertEqual(run.call_args.kwargs["filters"], '{"employee": "X"}')
		self.assertEqual(run.call_args.kwargs["js_filters"], JS_EMPLOYEE_FILTER)
		self.assertFalse(run.call_args.kwargs["ignore_prepared_report"])
		form = frappe._dict(report_name=ATTENDANCE_SHEET, filters='{"employee": "X"}')
		frappe.local.form_dict = frappe._dict(form)
		with patch("frappe.desk.query_report.export_query") as export:
			salary_privacy.export_report()
		export.assert_called_once()
		self.assertEqual(frappe.local.form_dict, form)
		# nothing is widened while the switch is off
		self._as("Administrator")
		with self.assertRaises(frappe.ValidationError):
			seed.grant_access()

	def test_ctc_spelling_protected_for_non_custodian_when_privacy_on(self):
		self._privacy_on()
		self.assertIn(CTC, salary_privacy.get_settings().reports)
		self._as(self.hr)
		with patch("frappe.desk.query_report.run") as run:
			with self.assertRaisesRegex(frappe.PermissionError, "salary"):
				salary_privacy.run_report(CTC, filters={"employee": self.hr_emp})
			run.assert_not_called()
			# a restricted employee runs CTC Break-up / Income Tax Computation for their own employee
			self._enable(1)
			self._as(self.plain)
			for report in (CTC, TAX):
				salary_privacy.run_report(report, filters={"company": test_seed.COMPANY})
				self.assertEqual(run.call_args.kwargs["filters"]["employee"], self.plain_emp)
			# and never past the guard for anyone else's
			with self.assertRaises(frappe.PermissionError):
				salary_privacy.run_report(CTC, filters={"employee": self.outsider})
			# Salary Register stays a custodian report (and is unlisted)
			with self.assertRaises(frappe.PermissionError):
				salary_privacy.run_report("Salary Register", filters={})
		# switch off: the privacy block is today's, own employee or not
		self._enable(0)
		with self.assertRaisesRegex(frappe.PermissionError, "salary"):
			salary_privacy.run_report(CTC, filters={"employee": self.plain_emp})

	def _custom_report(self, reference, filters):
		"""A Custom Report saved by Administrator (unrestricted) with stored filters."""
		from frappe.desk.query_report import save_report

		name = f"Probe {frappe.generate_hash(length=6)}"
		self._as("Administrator")
		return save_report(reference, name, json.dumps([]), json.dumps(filters))

	def test_custom_report_saved_filters_cannot_widen(self):
		self._enable(1)
		seed.grant_access()
		custom = self._custom_report(ATTENDANCE_SHEET, self._attendance_filters(employee=self.outsider))
		self._as(self.manager)
		# the stored outsider filter sits under the client's: missing -> refused, never swapped back in
		with self.assertRaises(frappe.PermissionError):
			salary_privacy.run_report(custom, filters={})
		with patch("frappe.desk.query_report.run") as run:
			salary_privacy.run_report(custom, filters={"employee": self.manager_emp})
		self.assertEqual(run.call_args.kwargs["filters"]["employee"], self.manager_emp)
		self.assertEqual(run.call_args.kwargs["filters"]["company"], test_seed.COMPANY)
		self.assertFalse(run.call_args.kwargs["are_default_filters"])
		self.assertTrue(run.call_args.kwargs["ignore_prepared_report"])
		# end to end: frappe keeps the guarded filters (it reports custom_filters only when it swaps them in)
		result = salary_privacy.run_report(
			custom,
			filters=json.dumps(self._attendance_filters(employee=self.manager_emp)),
			js_filters=JS_EMPLOYEE_FILTER,
		)
		self.assertNotIn("custom_filters", result)
		# a team member is still team-allowed; the RM cannot reach the outsider through any filter
		with self.assertRaises(frappe.PermissionError):
			salary_privacy.run_report(custom, filters={"employee": self.outsider})

	def test_restricted_cannot_save_custom_report_on_governed(self):
		from frappe.desk import query_report

		self._enable(1)
		self._as(self.plain)
		for report in (ATTENDANCE_SHEET, CTC, "Income Tax Deductions", "Salary Register"):
			with (
				patch.object(query_report, "save_report") as original,
				self.assertRaises(frappe.PermissionError, msg=report),
			):
				reports.save_report(report, "Mine", "[]", {"employee": self.outsider})
			original.assert_not_called()
		with patch.object(query_report, "save_report", return_value="ok") as original:
			self.assertEqual(reports.save_report("General Ledger", "Mine", "[]", {}), "ok")
		original.assert_called_once()
		self.assertIn(
			"future.hr.access.reports.save_report",
			frappe.get_hooks("override_whitelisted_methods")["frappe.desk.query_report.save_report"],
		)

	def test_salary_privacy_blocks_custom_report_of_protected(self):
		custom = self._custom_report(CTC, {"company": test_seed.COMPANY})
		self._privacy_on()
		self._as(self.hr)
		with patch("frappe.desk.query_report.run") as run:
			with self.assertRaisesRegex(frappe.PermissionError, "salary"):
				salary_privacy.run_report(custom, filters={"employee": self.hr_emp})
			run.assert_not_called()
			# a restricted employee still reaches their own figures through it, never another's
			self._enable(1)
			self._as(self.plain)
			salary_privacy.run_report(custom, filters={})
			self.assertEqual(run.call_args.kwargs["filters"]["employee"], self.plain_emp)
			with self.assertRaises(frappe.PermissionError):
				salary_privacy.run_report(custom, filters={"employee": self.outsider})

	def test_salary_privacy_blocks_nested_custom_report(self):
		inner = self._custom_report(CTC, {"company": test_seed.COMPANY})
		outer = self._custom_report(inner, {"company": test_seed.COMPANY})
		self.assertEqual(frappe.db.get_value("Report", outer, "reference_report"), inner)
		self.assertEqual([r.name for r in reports.report_chain(outer)], [outer, inner, CTC])
		self._privacy_on()
		self._as(self.hr)
		with patch("frappe.desk.query_report.run") as run:
			with self.assertRaisesRegex(frappe.PermissionError, "salary"):
				salary_privacy.run_report(outer, filters={"employee": self.hr_emp})
			run.assert_not_called()
		frappe.local.form_dict = frappe._dict(report_name=outer, filters="{}")
		with patch("frappe.desk.query_report.export_query") as export:
			with self.assertRaisesRegex(frappe.PermissionError, "salary"):
				salary_privacy.export_report()
			export.assert_not_called()

	def test_save_report_cannot_overwrite_existing_governed(self):
		from frappe.desk import query_report

		existing = self._custom_report(ATTENDANCE_SHEET, {"employee": self.outsider})
		self._enable(1)
		self._as(self.plain)
		# the reference named is harmless, but frappe would update the governed report of that name
		with (
			patch.object(query_report, "save_report") as original,
			self.assertRaises(frappe.PermissionError),
		):
			reports.save_report("General Ledger", existing, "[]", {})
		original.assert_not_called()

	def test_revoke_share_covers_employee_self_service(self):
		role = "Employee Self Service"
		if not frappe.db.exists("Role", role):
			self.skipTest(f"no {role} role")
		self._enable(1)
		# a governed doctype where the role can share (copied from the standard rows when needed)
		frappe.permissions.setup_custom_perms("Attendance")
		filters = {"parent": "Attendance", "role": role, "permlevel": 0}
		if not frappe.db.exists("Custom DocPerm", filters):
			frappe.permissions.add_permission("Attendance", role, 0)
		frappe.db.set_value("Custom DocPerm", frappe.db.get_value("Custom DocPerm", filters), "share", 1)
		self.assertIn("Attendance", seed.revoke_share())
		self.assertEqual(frappe.db.get_value("Custom DocPerm", filters, "share"), 0)
		self.assertFalse(
			frappe.db.exists("Custom DocPerm", {"parent": "Attendance", "role": role, "share": 1})
		)

	def test_prepared_report_name_stripped(self):
		self._enable(1)
		self._as(self.plain)
		filters = {"employee": self.plain_emp, "prepared_report_name": "PR-1"}
		guarded = reports.guard(ATTENDANCE_SHEET, filters)
		self.assertNotIn("prepared_report_name", guarded)
		# the caller's dict is never changed
		self.assertEqual(filters, {"employee": self.plain_emp, "prepared_report_name": "PR-1"})
		filled = {}
		self.assertEqual(reports.guard(ATTENDANCE_SHEET, filled)["employee"], self.plain_emp)
		self.assertEqual(filled, {})

	def test_switch_off_custom_reports_unchanged(self):
		from frappe.desk import query_report

		custom = self._custom_report(ATTENDANCE_SHEET, {"employee": self.outsider})
		self._enable(0)
		self._as(self.plain)
		with patch("frappe.desk.query_report.run") as run:
			salary_privacy.run_report(custom, filters='{"employee": "X"}', js_filters=JS_EMPLOYEE_FILTER)
		self.assertEqual(run.call_args.kwargs["filters"], '{"employee": "X"}')
		self.assertTrue(run.call_args.kwargs["are_default_filters"])
		self.assertEqual(run.call_args.kwargs["js_filters"], JS_EMPLOYEE_FILTER)
		self.assertFalse(run.call_args.kwargs["ignore_prepared_report"])
		with patch.object(query_report, "save_report", return_value="ok") as original:
			self.assertEqual(reports.save_report(ATTENDANCE_SHEET, "Mine", "[]", {}), "ok")
		original.assert_called_once_with(ATTENDANCE_SHEET, "Mine", "[]", {})

	def test_grant_access_seeds_rights_once(self):
		self._enable(1)
		changes = seed.grant_access()
		self.assertIn(ATTENDANCE_SHEET, changes.report_roles)
		allowed = frappe.get_doc("Report", ATTENDANCE_SHEET)
		frappe.set_user(self.plain)
		self.assertTrue(allowed.is_permitted())
		frappe.set_user(self.hr)  # the report's own roles are kept
		self.assertTrue(allowed.is_permitted())
		frappe.set_user("Administrator")
		self.assertNotIn("Income Tax Deductions", changes.report_roles)

		def perm(doctype, ptype):
			return frappe.db.get_value(
				"Custom DocPerm", {"parent": doctype, "role": "Employee", "permlevel": 0}, ptype
			)

		self.assertEqual(perm("Salary Slip", "report"), 1)
		self.assertEqual(perm("Leave Ledger Entry", "report"), 1)
		self.assertEqual(perm("Leave Ledger Entry", "read"), 1)
		self.assertEqual(perm("Employee", "write"), 1)
		self.assertEqual(perm("Attendance", "share"), 0)
		# the other roles' rows were kept, edited in place, never duplicated
		self.assertTrue(frappe.db.exists("Custom DocPerm", {"parent": "Salary Slip", "role": "HR Manager"}))
		self.assertEqual(
			frappe.db.count("Custom DocPerm", {"parent": "Salary Slip", "role": "Employee", "permlevel": 0}),
			1,
		)
		again = seed.grant_access()
		self.assertFalse(again.docperms or again.report_roles or again.share_revoked)
