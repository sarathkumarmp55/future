import random

import frappe
from frappe.tests import IntegrationTestCase

from future.lead_management import hand_over_lead
from future.patches import lead_created_by_backfill

UPLOADER = "cb-uploader@future.test"
OTHER = "cb-other@future.test"


def _user(email):
	if not frappe.db.exists("User", email):
		user = frappe.get_doc(
			{"doctype": "User", "email": email, "first_name": email.split("@")[0], "send_welcome_email": 0}
		).insert(ignore_permissions=True)
		user.add_roles("Sales User")


def _lead(name="Created By"):
	return frappe.get_doc(
		{"doctype": "Lead", "first_name": name, "mobile_no": "9" + str(random.randint(10**8, 10**9 - 1))}
	).insert(ignore_permissions=True)


class TestLeadCreatedBy(IntegrationTestCase):
	"""Lead "Created By" keeps the uploader while Lead Owner follows reassignment."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		_user(UPLOADER)
		_user(OTHER)

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_field_is_a_list_column_and_filter(self):
		df = frappe.get_meta("Lead").get_field("custom_created_by")
		self.assertEqual((df.fieldtype, df.options, df.label), ("Link", "User", "Created By"))
		self.assertTrue(df.read_only and df.in_list_view and df.in_standard_filter and df.no_copy)

	def test_set_to_creator_and_kept_after_reassignment(self):
		frappe.set_user(UPLOADER)
		lead = _lead()
		frappe.set_user("Administrator")
		self.assertEqual(lead.custom_created_by, UPLOADER)
		hand_over_lead(lead.name, OTHER, "Lead User")
		row = frappe.db.get_value(
			"Lead", lead.name, ["custom_created_by", "lead_owner", "owner"], as_dict=True
		)
		self.assertEqual(row.lead_owner, OTHER)
		self.assertEqual(row.custom_created_by, UPLOADER)
		self.assertEqual(row.owner, UPLOADER)

	def test_backfill_copies_owner_only_when_blank(self):
		lead = _lead("Backfill")
		frappe.db.set_value("Lead", lead.name, {"custom_created_by": None, "owner": UPLOADER})
		kept = _lead("Kept")
		frappe.db.set_value("Lead", kept.name, {"custom_created_by": OTHER, "owner": UPLOADER})
		lead_created_by_backfill.execute()
		self.assertEqual(frappe.db.get_value("Lead", lead.name, "custom_created_by"), UPLOADER)
		self.assertEqual(frappe.db.get_value("Lead", kept.name, "custom_created_by"), OTHER)

	def test_after_migrate_fills_blanks(self):
		"""Custom fields sync after patches, so the first migrate's patch sees no column; after_migrate fills."""
		from future.setup.install import after_migrate

		lead = _lead("After Migrate")
		frappe.db.set_value("Lead", lead.name, {"custom_created_by": None, "owner": UPLOADER})
		after_migrate()
		self.assertEqual(frappe.db.get_value("Lead", lead.name, "custom_created_by"), UPLOADER)
