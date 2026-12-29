"""Future cockpit dashboards: the data endpoint (future.dashboards.cockpit), the dashboard settings
in public/js/future_cockpit_configs.js against this site's doctypes, and the workspace installer."""

import json
import os
import re

import frappe
from frappe.tests import IntegrationTestCase

from future.dashboards import cockpit
from future.setup import cockpit_dashboards

CONFIGS = os.path.join(
	os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "public", "js", "future_cockpit_configs.js"
)
SOURCE = re.compile(r"\b\w+:\{dt:'([^']+)',fields:\[([^\]]*)\]")


def _sources() -> dict[str, list[tuple[str, list[str]]]]:
	"""{dashboard key: [(doctype, fields), ...]} read from the settings file."""
	with open(CONFIGS) as f:
		text = f.read()
	out = {}
	for part in re.split(r"\nFutureCockpit\.configs\.", text)[1:]:
		key = part.split(" ", 1)[0]
		out[key] = [(dt, re.findall(r"'([^']+)'", fields)) for dt, fields in SOURCE.findall(part)]
	return out


class TestCockpitConfigs(IntegrationTestCase):
	def test_every_dashboard_has_settings_and_a_block(self):
		self.assertEqual(set(_sources()), set(cockpit_dashboards.DASHBOARDS))

	def test_every_source_is_an_allowed_doctype_with_real_fields(self):
		for key, sources in _sources().items():
			self.assertTrue(sources, key)
			for doctype, fields in sources:
				self.assertIn(doctype, cockpit.DOCTYPES, f"{key}: {doctype}")
				if not frappe.db.exists("DocType", doctype):
					continue
				meta = frappe.get_meta(doctype)
				for f in fields:
					self.assertTrue(
						f in cockpit.STANDARD_FIELDS or meta.has_field(f),
						f"{key}: {doctype} has no field {f}",
					)


class TestCockpitData(IntegrationTestCase):
	def test_companies_with_currency(self):
		out = cockpit.get_companies()
		self.assertTrue(out["companies"])
		first = out["companies"][0]
		self.assertEqual(first["currency"], frappe.db.get_value("Company", first["name"], "default_currency"))

	def test_rows_follow_the_company(self):
		company = frappe.get_all("Company", pluck="name", limit=1)[0]
		rows = cockpit.get_list("Employee", fields=["name", "company"], company=company, limit_page_length=50)
		self.assertTrue(all(r.company == company for r in rows))
		self.assertEqual(cockpit.get_list("Employee", fields=["name"], company="No Such Company"), [])

	def test_doctype_without_company_ignores_the_company(self):
		cockpit.get_list(
			"Employee Checkin", fields=["name", "time"], company="No Such Company", limit_page_length=1
		)

	def test_refuses_other_doctypes_and_bad_fields(self):
		with self.assertRaises(frappe.PermissionError):
			cockpit.get_list("User", fields=["name"])
		with self.assertRaises(frappe.ValidationError):
			cockpit.get_list("Lead", fields=["name", "count(name)"])
		with self.assertRaises(frappe.ValidationError):
			cockpit.get_list("Lead", fields=["no_such_field"])

	def test_bad_order_by_falls_back(self):
		cockpit.get_list("Lead", fields=["name"], order_by="name; drop table x", limit_page_length=1)

	def test_user_without_read_gets_403(self):
		email = "cockpit-noread@example.com"
		if not frappe.db.exists("User", email):
			frappe.get_doc(
				{"doctype": "User", "email": email, "first_name": "Cockpit", "send_welcome_email": 0}
			).insert(ignore_permissions=True)
		frappe.set_user(email)
		try:
			with self.assertRaises(frappe.PermissionError):
				cockpit.get_list("Salary Slip", fields=["name"])
		finally:
			frappe.set_user("Administrator")


class TestCockpitInstall(IntegrationTestCase):
	def test_blocks_on_their_workspaces_once(self):
		cockpit_dashboards.ensure()
		cockpit_dashboards.ensure()  # idempotent
		for key, (block, workspace) in cockpit_dashboards.DASHBOARDS.items():
			doc = frappe.get_doc("Custom HTML Block", block)
			self.assertIn(f'FutureCockpit.mount(root_element, "{key}")', doc.script)
			self.assertIn("--a1:#9b111e", doc.style)
			if not frappe.db.exists("Workspace", workspace):
				continue
			ws = frappe.get_doc("Workspace", workspace)
			self.assertEqual([r.custom_block_name for r in ws.custom_blocks].count(block), 1, workspace)
			placed = [
				b for b in json.loads(ws.content) if b.get("data", {}).get("custom_block_name") == block
			]
			self.assertEqual(len(placed), 1, workspace)

	def test_dashboard_workspaces_stay_in_the_sidebar(self):
		from future.setup.workspace import VISIBLE_WORKSPACES, hide_unused_workspaces

		hide_unused_workspaces()
		for _block, workspace in cockpit_dashboards.DASHBOARDS.values():
			self.assertIn(workspace, VISIBLE_WORKSPACES)
			if frappe.db.exists("Workspace", workspace):
				self.assertFalse(frappe.db.get_value("Workspace", workspace, "is_hidden"), workspace)

	def test_older_dashboard_methods_still_resolve(self):
		# the cockpit package must not hide the page dashboards in future.dashboards
		for method in (
			"education_dashboard",
			"payments_dashboard",
			"admissions_dashboard",
			"hostel_dashboard",
		):
			self.assertTrue(callable(frappe.get_attr(f"future.dashboards.{method}")), method)
