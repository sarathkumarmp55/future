import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, getdate, nowdate

from future.hr.consultant import policy
from future.mobile.api.v1 import leave
from future.mobile.connect import calendar as cal
from future.mobile.connect import codes, compoff
from future.mobile.connect.context import clear_settings_cache
from future.mobile.kinds.leave import LeaveKind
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
