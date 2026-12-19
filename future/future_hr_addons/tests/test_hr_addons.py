"""HR Addons: the apps-screen check, the permission-guarded dashboard counts, and the workspace,
sidebar and desktop icon pointing only at DocTypes, Reports and Pages that exist."""

import json
import os

import frappe
from frappe.tests import IntegrationTestCase

from future.future_hr_addons import api

DOMAIN = "@hraddons.test"
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKSPACE = os.path.join(HERE, "workspace", "hr_addons", "hr_addons.json")
# The sidebar, its rail and the Apps-screen tile ship in the separate `future_hr_addons` app.
HR_ADDONS_APP = "future_hr_addons"
FUTURE_DOCK = os.path.join(os.path.dirname(HERE), "dock", "future", "future.json")


def sidebar_file() -> str:
	return frappe.get_app_path(HR_ADDONS_APP, "sidebar", "hr_addons", "hr_addons.json")


class TestHrAddons(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		self.users = []

	def tearDown(self):
		frappe.set_user("Administrator")
		for user in self.users:
			frappe.delete_doc("User", user, force=True, ignore_permissions=True)

	def _user(self, name, roles):
		email = f"{name}{DOMAIN}"
		if frappe.db.exists("User", email):
			frappe.delete_doc("User", email, force=True, ignore_permissions=True)
		frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": name.title(),
				"enabled": 1,
				"send_welcome_email": 0,
				"roles": [{"role": r} for r in roles],
			}
		).insert(ignore_permissions=True)
		self.users.append(email)
		return email

	def test_can_open_checks_roles(self):
		for role in ("HR Manager", "HR User", "System Manager"):
			user = self._user(role.lower().replace(" ", ""), (role,))
			self.assertTrue(api.can_open_hr_addons(user), role)
		# an employee can read their own profile requests, but that does not make them HR
		employee = self._user("plainemployee", ("Employee",))
		self.assertFalse(api.can_open_hr_addons(employee))
		nobody = self._user("noroles", ())
		self.assertFalse(api.can_open_hr_addons(nobody))
		frappe.set_user(employee)
		self.assertFalse(api.can_open_hr_addons())

	def test_counts_only_for_readable_doctypes(self):
		cards = {key: doctype for key, _label, doctype, _filters in api._cards()}
		for role in ("HR Manager", "HR User", "System Manager"):
			user = self._user("counts" + role.lower().replace(" ", ""), (role,))
			frappe.set_user(user)
			counts = api.get_counts()
			for key, doctype in cards.items():
				readable = bool(frappe.db.exists("DocType", doctype)) and bool(
					frappe.has_permission(doctype, "read", user=user)
				)
				self.assertEqual(key in counts, readable, f"{role}: {key}")
				if readable:
					self.assertIsInstance(counts[key]["count"], int)
					self.assertEqual(counts[key]["doctype"], doctype)
			acks = all(
				frappe.has_permission(dt, "read", user=user)
				for dt in ("Policy Acknowledgement", "HR Policy", "Employee")
			)
			self.assertEqual("policy_acknowledgements" in counts, acks, role)
			frappe.set_user("Administrator")
		# HR Manager cannot read the salary privacy log, so that card is not there
		hr = self._user("hrnosalary", ("HR Manager",))
		if not frappe.has_permission("Salary Access Log", "read", user=hr):
			frappe.set_user(hr)
			self.assertNotIn("salary_access", api.get_counts())

	def test_counts_refused_outside_hr(self):
		frappe.set_user(self._user("outsider", ("Employee",)))
		with self.assertRaises(frappe.PermissionError):
			api.get_counts()

	def test_dashboard_payload(self):
		frappe.set_user(self._user("dashhr", ("HR Manager",)))
		d = api.get_dashboard()
		self.assertEqual(set(d), {"counts", "waiting", "tenure_due", "today"})
		self.assertLessEqual(len(d["waiting"]), 10)

	def test_workspace_links_exist(self):
		with open(WORKSPACE) as f:
			ws = json.load(f)
		missing = []
		for link in ws["links"]:
			if link["type"] == "Card Break":
				continue
			if not frappe.db.exists(link["link_type"], link["link_to"]):
				missing.append((link["link_type"], link["link_to"]))
		for sc in ws["shortcuts"]:
			if not frappe.db.exists(sc["type"], sc["link_to"]):
				missing.append((sc["type"], sc["link_to"]))
		self.assertEqual(missing, [])
		# every card named in the content has its Card Break, and every shortcut block its row
		blocks = json.loads(ws["content"])
		cards = {b["data"]["card_name"] for b in blocks if b["type"] == "card"}
		self.assertEqual(cards, {l["label"] for l in ws["links"] if l["type"] == "Card Break"})
		shortcuts = {b["data"]["shortcut_name"] for b in blocks if b["type"] == "shortcut"}
		self.assertEqual(shortcuts, {s["label"] for s in ws["shortcuts"]})

	def test_sidebar_links_exist(self):
		if HR_ADDONS_APP not in frappe.get_installed_apps():
			self.skipTest(f"{HR_ADDONS_APP} is not installed")
		with open(sidebar_file()) as f:
			sidebar = json.load(f)
		missing = [
			(i["link_type"], i["link_to"])
			for i in sidebar["items"]
			if i["type"] == "Link" and not frappe.db.exists(i["link_type"], i["link_to"])
		]
		self.assertEqual(missing, [])

	def test_sidebar_and_rail_belong_to_hr_addons_app(self):
		# future no longer ships the sidebar nor lists it on its rail: the other app owns both
		self.assertFalse(os.path.exists(os.path.join(HERE, "sidebar")))
		with open(FUTURE_DOCK) as f:
			self.assertNotIn("HR Addons", [row["link_to"] for row in json.load(f)["items"]])
		if HR_ADDONS_APP not in frappe.get_installed_apps():
			self.skipTest(f"{HR_ADDONS_APP} is not installed")
		self.assertEqual(frappe.db.get_value("Sidebar", "HR Addons", "app"), HR_ADDONS_APP)
		from frappe.desk.doctype.dock.dock import resolve_app_dock

		self.assertIn("HR Addons", [row["link_to"] for row in resolve_app_dock(HR_ADDONS_APP)])
