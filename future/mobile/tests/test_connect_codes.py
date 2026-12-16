from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, flt, getdate, nowdate

from future.hr.consultant import policy
from future.mobile.api.v1 import leave
from future.mobile.connect import calendar as cal
from future.mobile.connect import codes, compoff, home
from future.mobile.connect import leave as connect_leave
from future.mobile.connect.context import clear_settings_cache
from future.mobile.kinds import leave as leave_kind
from future.mobile.kinds.leave import LeaveKind
from future.mobile.notifications import render
from future.mobile.tests import seed
from future.patches.mobile import connect_leave_codes

SETTINGS = "Future Connect Settings"
MCO = "Monthly Consultant Off"
SAVEPOINT = "test_connect_codes"


class TestConnectCodes(seed.RestoreConnectSettings, IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		seed.run()

	def setUp(self):
		frappe.set_user("Administrator")
		self.employee = frappe.db.get_value("Employee", {"user_id": seed.EMPLOYEE_USER}, "name")
		from future.patches.mobile.connect_consultant_setup import setup

		frappe.db.savepoint(SAVEPOINT)
		self.addCleanup(self._rollback)
		setup()
		frappe.db.set_single_value("Future HR Settings", "consultant_payroll_group", "Consultant")
		self._refresh()

	def _rollback(self):
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point=SAVEPOINT)
		self._refresh()

	def _refresh(self):
		frappe.clear_document_cache(SETTINGS, SETTINGS)
		clear_settings_cache()

	def _leave_type(self, name, **kw):
		if not frappe.db.exists("Leave Type", name):
			frappe.get_doc({"doctype": "Leave Type", "leave_type_name": name, **kw}).insert(
				ignore_permissions=True
			)

	def _set_rows(self, rows):
		doc = frappe.get_doc(SETTINGS)
		doc.set("leave_codes", [])
		for leave_type, code in rows:
			doc.append("leave_codes", {"leave_type": leave_type, "code": code})
		doc.flags.ignore_links = True
		doc.save(ignore_permissions=True)
		self._refresh()

	def _as_consultant(self):
		frappe.db.set_value("Employee", self.employee, "custom_payroll_group", "Consultant")

	# --- codes

	def test_initials_and_clash(self):
		self.assertEqual(codes.initials("Maternity Leave", set()), "ML")
		self.assertEqual(codes.initials("Paternity Leave", {"PL"}), "PAT")
		self.assertEqual(codes.initials("Paternity Leave", {"PL", "PAT"}), "PAT2")
		self.assertEqual(codes.initials("Bereavement", set()), "BER")

	def test_unmapped_type_never_lv(self):
		self._leave_type("Test Codes Unmapped")
		self._set_rows([])
		self.assertNotEqual(codes.code_for("Test Codes Unmapped", set()), "LV")
		self.assertEqual(codes.code_for("Test Codes Unmapped", set()), "TCU")
		self.assertEqual(cal.leave_code("Test Codes Unmapped", set()), "TCU")

	def test_late_type_clashing_with_seeded_code_is_distinct(self):
		self._leave_type("Test Codes Paternity Leave")
		self._set_rows([("Casual Leave", "TCP")])
		self.assertEqual(codes.code_for("Test Codes Paternity Leave", set()), "TCPL")
		self._set_rows([("Casual Leave", "TCPL")])
		self.assertEqual(codes.code_for("Test Codes Paternity Leave", set()), "TES")

	def test_lwp_is_lop_and_table_wins(self):
		self._set_rows([("Casual Leave", "XX")])
		self.assertEqual(codes.code_for("Casual Leave", set()), "XX")
		self.assertEqual(codes.code_for("Casual Leave", {"Casual Leave"}), "LOP")
		self.assertEqual(codes.code_for(None, set()), "")

	def test_legend_items(self):
		doc = frappe.get_doc(SETTINGS)
		doc.set("leave_codes", [])
		doc.append(
			"leave_codes",
			{"leave_type": "Casual Leave", "code": "CL", "label": "Casual", "colour": "#2E7D32"},
		)
		doc.append("leave_codes", {"leave_type": "Sick Leave", "code": "SL"})
		doc.flags.ignore_links = True
		doc.save(ignore_permissions=True)
		self._refresh()
		self.assertEqual(
			codes.legend(),
			[
				{"code": "CL", "label": "Casual", "colour": "#2E7D32"},
				{"code": "SL", "label": "Sick Leave", "colour": ""},
			],
		)

	def test_patch_seeds_every_type_once(self):
		self._leave_type("Test Codes Lwp", is_lwp=1)
		self._set_rows([])
		connect_leave_codes.execute()
		connect_leave_codes.execute()
		self._refresh()
		rows = frappe.get_all(
			"Connect Leave Code", filters={"parent": SETTINGS}, fields=["leave_type", "code"]
		)
		by_type = {}
		for r in rows:
			by_type.setdefault(r.leave_type, []).append(r.code)
		expected = set(frappe.get_all("Leave Type", filters={"is_lwp": 0}, pluck="name")) - {
			"Leave Without Pay"
		}
		self.assertEqual(set(by_type), expected)
		self.assertTrue(all(len(v) == 1 for v in by_type.values()))
		self.assertEqual(len({r.code for r in rows}), len(rows))  # no two types share a code
		self.assertEqual(by_type[MCO], ["MCO"])
		self.assertNotIn("Test Codes Lwp", by_type)
		settings = frappe.get_doc(SETTINGS)
		for field, code in codes.SETTING_CODES.items():
			if settings.get(field) and settings.get(field) in by_type:
				self.assertEqual(by_type[settings.get(field)], [code])
		self.assertNotIn("LV", {r.code for r in rows})

	# --- types

	def test_types_consultant_only_mco_and_lwp(self):
		self._as_consultant()
		frappe.set_user(seed.EMPLOYEE_USER)
		out = leave.types()
		names = {t["leave_type"] for t in out}
		self.assertIn(MCO, names)
		self.assertTrue(all(t["leave_type"] == MCO or t["is_lwp"] for t in out), out)
		mco = next(t for t in out if t["leave_type"] == MCO)
		self.assertEqual((mco["code"], mco["label"]), ("MCO", "Consultant Off"))

	def test_types_staff_without_mco(self):
		frappe.set_user(seed.EMPLOYEE_USER)
		out = leave.types()
		self.assertTrue(out)
		self.assertNotIn(MCO, {t["leave_type"] for t in out})
		for t in out:
			self.assertTrue(t["code"])
			self.assertNotEqual(t["code"], "LV")
			self.assertIn("label", t)

	# --- comp-off availed

	def _comp_leave(self, frm, to, days, status="Approved", docstatus=1):
		doc = frappe.get_doc(
			{
				"doctype": "Leave Application",
				"employee": self.employee,
				"leave_type": "Compensatory Off",
				"from_date": frm,
				"to_date": to,
				"total_leave_days": days,
				"status": status,
				"docstatus": docstatus,
				"company": seed.COMPANY,
			}
		)
		doc.db_insert()
		return doc.name

	def test_availed_lists_only_approved_submitted_comp_off(self):
		self._leave_type("Compensatory Off")
		frappe.db.set_single_value(SETTINGS, "comp_off_leave_type", "Compensatory Off")
		self._refresh()
		frappe.db.delete("Leave Application", {"employee": self.employee})
		today = getdate(nowdate())
		old = self._comp_leave(add_days(today, -3), add_days(today, -3), 1)
		new = self._comp_leave(add_days(today, -1), add_days(today, -1), 0.5)
		self._comp_leave(today, today, 1, status="Open", docstatus=0)
		self._comp_leave(today, today, 1, status="Rejected", docstatus=1)
		self._comp_leave(today, today, 1, status="Cancelled", docstatus=2)
		frappe.set_user(seed.EMPLOYEE_USER)
		out = compoff.availed()
		self.assertEqual([r["name"] for r in out["rows"]], [new, old])
		self.assertEqual(out["total"], 1.5)
		self.assertEqual(set(out["rows"][0]), {"name", "from_date", "to_date", "days"})

	# --- the leave kind

	def test_leave_kind_mco_title_is_consultant_off(self):
		kind = LeaveKind()
		row = frappe._dict(
			name="X",
			leave_type=MCO,
			from_date="2026-12-01",
			to_date="2026-12-01",
			total_leave_days=1,
			status="Open",
			docstatus=0,
			posting_date="2026-12-01",
		)
		self.assertEqual(kind.summary(row)["title"], "Consultant Off")
		row.leave_type = "Sick Leave"
		self.assertEqual(kind.summary(row)["title"], "Sick Leave")

	# --- fix round 1

	def test_derived_codes_never_take_a_calendar_code(self):
		self.assertEqual(codes.initials("Paid Relief", set()), "PAI")
		self.assertEqual(codes.initials("Official Duty", set()), "OFF")
		self.assertEqual(codes.initials("Long Vacation", set()), "LON")

	def test_patch_never_takes_a_calendar_code(self):
		for name in ("Paid Relief", "Official Duty", "Long Vacation"):
			self._leave_type(name)
		self._set_rows([])
		connect_leave_codes.execute()
		self._refresh()
		seeded = codes.code_map()
		self.assertEqual(
			{seeded[n] for n in ("Paid Relief", "Official Duty", "Long Vacation")}, {"PAI", "OFF", "LON"}
		)
		self.assertFalse({"PR", "AB", "OD", "WO", "H", "RG", "LV"} & set(seeded.values()))

	def test_unmapped_types_with_same_initials_get_distinct_codes(self):
		self._leave_type("Test Codes Zeta Alpha One")
		self._leave_type("Test Codes Zeta Alpha Orange")
		self._set_rows([])
		a = codes.code_for("Test Codes Zeta Alpha One", set())
		b = codes.code_for("Test Codes Zeta Alpha Orange", set())
		self.assertNotEqual(a, b)
		self.assertEqual(
			(a, b),
			(
				codes.code_for("Test Codes Zeta Alpha One", set()),
				codes.code_for("Test Codes Zeta Alpha Orange", set()),
			),
		)

	def test_settings_mapped_type_outside_table_keeps_its_code(self):
		self._leave_type("Test Codes Mapped")
		frappe.db.set_single_value(SETTINGS, "cl_leave_type", "Test Codes Mapped")
		self._set_rows([])
		self.assertEqual(codes.code_for("Test Codes Mapped", set()), "CL")

	def test_balances_skip_lwp_and_sum_shared_codes(self):
		self._leave_type("Test Codes Lwp Bal", is_lwp=1)
		self._set_rows([("Test Codes Lwp Bal", "ZZ"), ("Sick Leave", "XX"), ("Casual Leave", "XX")])
		rows = [
			{"leave_type": "Sick Leave", "balance": 2.0},
			{"leave_type": "Casual Leave", "balance": 3.5},
			{"leave_type": "Test Codes Lwp Bal", "balance": 9},
		]
		with patch.object(home.leave, "balances", lambda: rows):
			out, labels = home._balances()
		self.assertEqual(out, {"XX": 5.5})
		self.assertEqual(set(labels), {"XX"})

	def test_availed_total_is_float_when_empty(self):
		self._leave_type("Compensatory Off")
		frappe.db.set_single_value(SETTINGS, "comp_off_leave_type", "Compensatory Off")
		self._refresh()
		frappe.db.delete("Leave Application", {"employee": self.employee})
		frappe.set_user(seed.EMPLOYEE_USER)
		out = compoff.availed()
		self.assertEqual(out, {"rows": [], "total": 0.0})
		self.assertIsInstance(out["total"], float)

	def _mco_leave(self, leave_type):
		doc = frappe.get_doc(
			{
				"doctype": "Leave Application",
				"employee": self.employee,
				"leave_type": leave_type,
				"from_date": "2026-12-01",
				"to_date": "2026-12-01",
				"status": "Open",
				"docstatus": 0,
				"company": seed.COMPANY,
			}
		)
		doc.db_insert()
		return doc.name

	def test_mco_push_and_inbox_titles(self):
		mco, casual = self._mco_leave(MCO), self._mco_leave("Casual Leave")
		expect = {
			"request_new": ("New Consultant Off request", "New leave request"),
			"request_approved": ("Consultant Off approved", "Leave request approved"),
			"request_rejected": ("Consultant Off rejected", "Leave request rejected"),
		}
		for event, (mco_title, plain_title) in expect.items():
			for name, title in ((mco, mco_title), (casual, plain_title)):
				row = {
					"hr_api_event": event,
					"reference_document_type": "Leave Application",
					"reference_document_name": name,
				}
				self.assertEqual(render.lock_screen(row, "en")["title"], title)
				self.assertEqual(render.in_app(row, "en", {})["title"], title)
			gone = {
				"hr_api_event": event,
				"reference_document_type": "Leave Application",
				"reference_document_name": "NOPE-1",
			}
			self.assertEqual(render.lock_screen(gone, "en")["title"], plain_title)
			blank = {"hr_api_event": event, "reference_document_type": "Leave Application"}
			self.assertEqual(render.in_app(blank, "en", {})["title"], plain_title)

	# --- final fix wave

	def test_connect_types_consultant_has_code_label_lwp(self):
		self._as_consultant()
		frappe.set_user(seed.EMPLOYEE_USER)
		out = connect_leave.types()
		mco = next(t for t in out if t["leave_type"] == MCO)
		self.assertEqual((mco["code"], mco["label"], mco["is_lwp"]), ("MCO", "Consultant Off", False))
		for t in out:
			if t["leave_type"] != MCO:
				self.assertTrue(t["is_lwp"], t)
		self.assertEqual([t["leave_type"] for t in out], [t["leave_type"] for t in leave.types()])

	def test_connect_types_staff_have_codes(self):
		frappe.set_user(seed.EMPLOYEE_USER)
		out = connect_leave.types()
		self.assertTrue(out)
		for t in out:
			self.assertTrue(t["code"])
			self.assertNotEqual(t["code"], "LV")
			self.assertTrue(t["label"])
			self.assertIn("is_lwp", t)
			self.assertIn("role", t)

	def _with_comp_off_balance(self, flag):
		self._leave_type("Compensatory Off")
		frappe.db.set_single_value(SETTINGS, "comp_off_leave_type", "Compensatory Off")
		frappe.db.set_single_value(SETTINGS, "show_comp_off_on_dashboard", flag)
		self._set_rows([("Compensatory Off", "COFF"), ("Casual Leave", "CL")])
		rows = [
			{"leave_type": "Casual Leave", "balance": 2.0},
			{"leave_type": "Compensatory Off", "balance": 1.0},
		]
		with patch.object(home.leave, "balances", lambda: rows):
			return home._balances()

	def test_balances_hide_comp_off_when_flag_off(self):
		out, labels = self._with_comp_off_balance(0)
		self.assertEqual(out, {"CL": 2.0})
		self.assertNotIn("COFF", labels)

	def test_balances_show_comp_off_when_flag_on(self):
		out, labels = self._with_comp_off_balance(1)
		self.assertEqual(out, {"CL": 2.0, "COFF": 1.0})
		self.assertIn("COFF", labels)

	def test_preview_mco_shows_mco_available(self):
		self._as_consultant()
		frappe.set_user(seed.EMPLOYEE_USER)
		day = add_days(nowdate(), 1)
		fake = {"available": 2.5, "carry_in": 0, "per_month": 4, "off_days": 1.5}
		with patch.object(policy, "mco_balance", lambda employee, day=None: fake):
			out = leave.preview(MCO, day, day)
		self.assertEqual(out["balance"], 2.5)
		self.assertEqual(out["balance_after"], 2.5 - out["days"])

	def test_approval_balance_mco_is_mco_available(self):
		self._as_consultant()
		name = self._mco_leave(MCO)
		doc = frappe.get_doc("Leave Application", name)
		fake = {"available": 3.0, "carry_in": 0, "per_month": 4, "off_days": 1}
		with patch.object(policy, "mco_balance", lambda employee, day=None: fake):
			self.assertEqual(leave_kind._employee_balance(doc), 3.0)

	def test_preview_mco_counts_only_this_month_from_today(self):
		from frappe.utils import add_months, get_first_day, get_last_day
		from hrms.hr.doctype.leave_application.leave_application import get_number_of_leave_days

		self._as_consultant()
		today = getdate(nowdate())
		month_end = getdate(get_last_day(today))
		next_first = getdate(get_first_day(add_months(today, 1)))
		frappe.db.delete("Leave Application", {"employee": self.employee, "leave_type": MCO})

		def count(a, b):
			return flt(get_number_of_leave_days(self.employee, MCO, a, b, 0, None))

		frappe.set_user(seed.EMPLOYEE_USER)
		# a request that runs into next month: only today..month end can use this month's MCO
		out = leave.preview(MCO, str(today), str(add_days(next_first, 3)))
		self.assertEqual(out["mco_days"], count(today, month_end))
		self.assertEqual(out["mco_pending"], 0)
		# next month only: nothing of this month
		out = leave.preview(MCO, str(next_first), str(add_days(next_first, 2)))
		self.assertEqual((out["mco_days"], out["mco_pending"]), (0, 0))
		# backdated days are already counted as off in `available`
		if today.day > 1:
			out = leave.preview(MCO, str(get_first_day(today)), str(add_days(today, -1)))
			self.assertEqual(out["mco_days"], 0)
		# another open MCO request later this month is pending against the same balance
		frappe.set_user("Administrator")
		doc = frappe.get_doc(
			{
				"doctype": "Leave Application",
				"employee": self.employee,
				"leave_type": MCO,
				"from_date": today,
				"to_date": month_end,
				"status": "Open",
				"docstatus": 0,
				"company": seed.COMPANY,
			}
		)
		doc.db_insert()
		frappe.set_user(seed.EMPLOYEE_USER)
		out = leave.preview(MCO, str(next_first), str(next_first))
		self.assertEqual(out["mco_pending"], count(today, month_end))
		# staff types carry no MCO figures
		self.assertNotIn("mco_days", leave.preview("Leave Without Pay", str(today), str(today)))
