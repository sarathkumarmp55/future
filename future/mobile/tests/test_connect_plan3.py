import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, getdate, nowdate

from future.mobile.connect import chain, compoff, gate
from future.mobile.connect import leave as connect_leave
from future.mobile.connect import profile
from future.mobile.connect.context import clear_settings_cache
from future.mobile.tests import seed
from future.mobile.tests.test_connect_policies import _call

EL_TYPE = "P3 Privilege"
DOT_TYPE = "P3 Dot"
COMP_TYPE = "P3 Comp Off"
FILE_CONTENT = b"offer letter"


def _leave_type(name, **fields):
	if not frappe.db.exists("Leave Type", name):
		frappe.get_doc({"doctype": "Leave Type", "leave_type_name": name, **fields}).insert(
			ignore_permissions=True
		)


class TestConnectPlan3(seed.RestoreConnectSettings, IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = seed.run()
		# is_lwp types are listed without an allocation
		_leave_type(EL_TYPE, is_lwp=1)
		_leave_type(DOT_TYPE, is_lwp=1)
		_leave_type(COMP_TYPE, is_compensatory=1, is_carry_forward=1)

	def setUp(self):
		frappe.set_user("Administrator")
		self.emp = self.seed["employee"]
		self.files = []
		self.holiday = None
		frappe.db.set_single_value(
			"Future Connect Settings",
			{
				"cl_leave_type": "Annual Leave",
				"sl_leave_type": "Sick Leave",
				"el_leave_type": EL_TYPE,
				"dot_leave_type": DOT_TYPE,
				"comp_off_leave_type": COMP_TYPE,
				"cl_days_per_month": 1,
				"sl_days_per_month": 1,
				"el_min_days": 3,
				"el_max_days": 7,
				"dot_max_per_month": 1,
				"comp_off_valid_days": 60,
				"policy_gate": 1,
			},
		)
		clear_settings_cache()
		frappe.db.delete("Compensatory Leave Request", {"employee": ("in", self._both())})

	def tearDown(self):
		frappe.set_user("Administrator")
		for name in self.files:
			frappe.delete_doc("File", name, force=True, ignore_permissions=True)
		frappe.db.delete("Compensatory Leave Request", {"employee": ("in", self._both())})
		if self.holiday:
			frappe.db.delete(
				"Attendance", {"employee": ("in", self._both()), "attendance_date": self.holiday}
			)
			frappe.db.delete("Holiday", {"holiday_date": self.holiday, "description": "P3 comp-off"})
		for dt in ("Policy Acknowledgement", "HR Policy"):
			frappe.db.delete(dt)
		gate.clear_pending_cache()
		frappe.local.request = None
		clear_settings_cache()

	def _both(self):
		return [self.emp, self.seed["manager"]]

	def _file(self, employee, name, show=True):
		doc = frappe.get_doc(
			{
				"doctype": "File",
				"file_name": name,
				"content": FILE_CONTENT,
				"is_private": 1,
				"show_in_app": 1 if show else 0,
				"attached_to_doctype": "Employee",
				"attached_to_name": employee,
			}
		).insert(ignore_permissions=True)
		self.files.append(doc.name)
		return doc.name

	def _types(self):
		frappe.set_user(seed.EMPLOYEE_USER)
		return {r["leave_type"]: r for r in connect_leave.types()}

	# --- leave types

	def test_types_roles_and_hints(self):
		rows = self._types()
		self.assertEqual(rows["Annual Leave"]["role"], "CL")
		self.assertEqual(rows["Annual Leave"]["hint"], "1 per month")
		self.assertEqual(rows["Sick Leave"]["role"], "SL")
		self.assertEqual(rows[EL_TYPE]["role"], "EL")
		self.assertEqual(rows[EL_TYPE]["hint"], "3–7 days")
		self.assertEqual(rows[DOT_TYPE]["role"], "DOT")
		self.assertEqual(rows[DOT_TYPE]["hint"], "up to 1 day a month")  # dot_max_per_month
		self.assertIn("balance", rows["Annual Leave"])

	def test_types_same_order_as_api_leave_types(self):
		from future.mobile.api.v1 import leave as leave_api

		frappe.set_user(seed.EMPLOYEE_USER)
		self.assertEqual(
			[r["leave_type"] for r in connect_leave.types()],
			[r["leave_type"] for r in leave_api.types()],
		)

	def test_types_hint_follows_settings(self):
		frappe.db.set_single_value("Future Connect Settings", {"cl_days_per_month": 2, "el_max_days": 7.5})
		clear_settings_cache()
		rows = self._types()
		self.assertEqual(rows["Annual Leave"]["hint"], "2 per month")
		self.assertEqual(rows[EL_TYPE]["hint"], "3–7.5 days")

	def test_comp_off_hint(self):
		settings = connect_leave.get_settings()
		self.assertEqual(connect_leave.hint_for(COMP_TYPE, "COFF", settings), "Valid 60 days")

	# --- hints from the Leave Type rules (ruling LP-13)

	def _rules(self, name, **values):
		before = frappe.db.get_value("Leave Type", name, list(values), as_dict=True)
		frappe.db.set_value("Leave Type", name, values)
		self.addCleanup(frappe.db.set_value, "Leave Type", name, before)

	def _hint(self, name, role=None):
		return connect_leave.hint_for(name, role, connect_leave.get_settings())

	def test_el_hint_without_maximum_is_at_least(self):
		"""Regression: el_max_days 0 (no maximum, ruling LP-5) read "3–0 days"."""
		frappe.db.set_single_value("Future Connect Settings", "el_max_days", 0)
		clear_settings_cache()
		self.assertEqual(self._hint(EL_TYPE, "EL"), "at least 3 days")
		self.assertEqual(self._types()[EL_TYPE]["hint"], "at least 3 days")

	def test_el_hint_from_leave_type_rule(self):
		self._rules(EL_TYPE, custom_min_days_per_application=2, custom_max_days_per_application=5)
		self.assertEqual(self._hint(EL_TYPE, "EL"), "2–5 days")

	def test_cl_hint_is_the_monthly_cap(self):
		self._rules("Annual Leave", custom_max_days_per_month=2)
		self.assertEqual(self._hint("Annual Leave", "CL"), "up to 2 days a month")
		self.assertEqual(self._types()["Annual Leave"]["hint"], "up to 2 days a month")

	def test_dot_hint_is_the_monthly_cap(self):
		frappe.db.set_single_value("Future Connect Settings", "dot_max_per_month", 1)
		clear_settings_cache()
		self.assertEqual(self._hint(DOT_TYPE, "DOT"), "up to 1 day a month")
		self._rules(DOT_TYPE, custom_max_days_per_month=2)
		self.assertEqual(self._hint(DOT_TYPE, "DOT"), "up to 2 days a month")

	def test_per_application_maximum_hint(self):
		self._rules(COMP_TYPE, custom_max_days_per_application=10)
		self.assertEqual(self._hint(COMP_TYPE, None), "up to 10 days at a time")
		self._rules(COMP_TYPE, custom_max_days_per_month=4)
		self.assertEqual(self._hint(COMP_TYPE, None), "up to 10 days at a time, up to 4 days a month")

	def test_no_rule_falls_back_to_the_settings_text(self):
		self._rules("Annual Leave", custom_max_days_per_month=0)
		self.assertEqual(self._hint("Annual Leave", "CL"), "1 per month")
		self.assertEqual(self._hint("Sick Leave", "SL"), "1 per month")
		self.assertIsNone(self._hint("Sick Leave", None))

	# --- documents

	def test_documents_own_only(self):
		own = self._file(self.emp, "p3-own.txt")
		other = self._file(self.seed["manager"], "p3-other.txt")
		frappe.set_user(seed.EMPLOYEE_USER)
		names = [r["name"] for r in profile.documents()]
		self.assertIn(own, names)
		self.assertNotIn(other, names)
		row = next(r for r in profile.documents() if r["name"] == own)
		self.assertEqual(set(row), {"name", "file_name", "file_type", "file_size", "creation"})

	def test_documents_hides_unflagged_file(self):
		hidden = self._file(self.emp, "p3-hidden.txt", show=False)
		shown = self._file(self.emp, "p3-shown.txt")
		frappe.set_user(seed.EMPLOYEE_USER)
		names = [r["name"] for r in profile.documents()]
		self.assertIn(shown, names)
		self.assertNotIn(hidden, names)

	def test_document_refuses_unflagged_own_file(self):
		hidden = self._file(self.emp, "p3-hidden.txt", show=False)
		frappe.set_user(seed.EMPLOYEE_USER)
		with self.assertRaises(frappe.PermissionError) as hid:
			profile.document(hidden)
		with self.assertRaises(frappe.PermissionError) as missing:
			profile.document("no-such-file")
		self.assertEqual(str(hid.exception), str(missing.exception))

	def test_document_streams_own_file(self):
		own = self._file(self.emp, "p3-own.txt")
		frappe.set_user(seed.EMPLOYEE_USER)
		profile.document(own)
		self.assertEqual(frappe.local.response.filecontent, FILE_CONTENT)
		self.assertEqual(frappe.local.response.filename, "p3-own.txt")
		self.assertEqual(frappe.local.response.type, "download")

	def test_document_refuses_other_employee_file(self):
		other = self._file(self.seed["manager"], "p3-other.txt")
		frappe.set_user(seed.EMPLOYEE_USER)
		with self.assertRaises(frappe.PermissionError):
			profile.document(other)
		with self.assertRaises(frappe.PermissionError):
			profile.document("no-such-file")

	# --- comp-off

	def _free_day(self, offset=10):
		"""A past working day with no attendance."""
		day = getdate(add_days(nowdate(), -offset))
		while day.weekday() in (4, 5):
			day = getdate(add_days(day, -1))
		return day

	def _worked(self, holiday):
		day = self._free_day()
		self.holiday = day
		frappe.db.delete("Attendance", {"employee": self.emp, "attendance_date": day})
		if holiday:
			hl = frappe.get_doc("Holiday List", seed.holiday_list_name(day.year))
			if str(day) not in {str(h.holiday_date) for h in hl.holidays}:
				hl.append("holidays", {"holiday_date": day, "description": "P3 comp-off"})
				hl.save(ignore_permissions=True)
		frappe.get_doc(
			{
				"doctype": "Attendance",
				"employee": self.emp,
				"attendance_date": day,
				"status": "Present",
				"company": seed.COMPANY,
			}
		).submit()
		return day

	def test_compoff_request_creates_draft(self):
		day = self._worked(holiday=True)
		frappe.set_user(seed.EMPLOYEE_USER)
		result = compoff.request(str(day), reason="Covered the stock count")
		self.assertEqual(result["status"], "Pending")
		doc = frappe.get_doc("Compensatory Leave Request", result["name"])
		self.assertEqual(doc.employee, self.emp)
		self.assertEqual(doc.docstatus, 0)
		self.assertEqual(doc.leave_type, COMP_TYPE)
		self.assertEqual(getdate(doc.work_from_date), day)
		self.assertEqual(getdate(doc.work_end_date), day)
		self.assertEqual(doc.reason, "Covered the stock count")

	def test_compoff_request_refused_on_working_day(self):
		day = self._worked(holiday=False)
		frappe.db.delete("Holiday", {"holiday_date": day})
		frappe.set_user(seed.EMPLOYEE_USER)
		with self.assertRaises(frappe.ValidationError):
			compoff.request(str(day))
		self.assertEqual(frappe.db.count("Compensatory Leave Request", {"employee": self.emp}), 0)

	def test_compoff_requests_lists_own_only(self):
		day = self._worked(holiday=True)
		frappe.set_user(seed.EMPLOYEE_USER)
		name = compoff.request(str(day))["name"]
		frappe.set_user("Administrator")
		frappe.db.delete("Attendance", {"employee": self.seed["manager"], "attendance_date": day})
		frappe.get_doc(
			{
				"doctype": "Attendance",
				"employee": self.seed["manager"],
				"attendance_date": day,
				"status": "Present",
				"company": seed.COMPANY,
			}
		).submit()
		frappe.get_doc(
			{
				"doctype": "Compensatory Leave Request",
				"employee": self.seed["manager"],
				"leave_type": COMP_TYPE,
				"work_from_date": day,
				"work_end_date": day,
				"reason": "x",
			}
		).insert(ignore_permissions=True)
		frappe.set_user(seed.EMPLOYEE_USER)
		rows = compoff.requests()
		self.assertEqual([r["name"] for r in rows], [name])
		self.assertEqual(rows[0]["work_date"], str(day))
		self.assertEqual(rows[0]["status"], "Pending")
		frappe.db.set_value("Compensatory Leave Request", name, chain.CLR_REJECTED_FIELD, 1)
		self.assertEqual(compoff.requests()[0]["status"], "Rejected")
		frappe.db.set_value("Compensatory Leave Request", name, "docstatus", 2)
		self.assertEqual(compoff.requests()[0]["status"], "Cancelled")
		frappe.db.set_value("Compensatory Leave Request", name, "docstatus", 1)
		self.assertEqual(compoff.requests()[0]["status"], "Approved")

	# --- gate

	def test_endpoints_gated_by_policies(self):
		frappe.get_doc(
			{"doctype": "HR Policy", "title": "P3 Policy", "category": "Other", "mandatory": 1, "published": 1}
		).insert(ignore_permissions=True)
		gate.clear_pending_cache()
		frappe.set_user(seed.EMPLOYEE_USER)
		with self.assertRaises(gate.PoliciesPending):
			_call("future.mobile.connect.leave.types")
