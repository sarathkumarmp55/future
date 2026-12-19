import frappe
from frappe.core.doctype.data_import.importer import Importer
from frappe.tests import IntegrationTestCase

UNIQUE = "din.unique@example.com"
TWIN_A = "din.twin.a@example.com"
TWIN_B = "din.twin.b@example.com"
GONE = "din.gone@example.com"


def _user(email, first, last, enabled=1):
	if frappe.db.exists("User", email):
		frappe.delete_doc("User", email, force=True)
	frappe.get_doc(
		doctype="User", email=email, first_name=first, last_name=last, enabled=enabled, send_welcome_email=0
	).insert(ignore_permissions=True)


class TestDataImportNames(IntegrationTestCase):
	def setUp(self):
		_user(UNIQUE, "Amegha", "CS")
		_user(TWIN_A, "Dintwin", "Kumar")
		_user(TWIN_B, "Dintwin", "Kumar")
		_user(GONE, "Dingone", "Raj", enabled=0)

	def _import(self, rows):
		content = "First Name,Mobile No,Call Status,Lead User\n" + "".join(
			f"{d},+91-98{abs(hash(d)) % 10**8:08d},Lead,{u}\n" for d, u in rows
		)
		f = frappe.get_doc(doctype="File", content=content, file_name="din_lead.csv", is_private=1)
		f.save(ignore_permissions=True)
		di = frappe.new_doc("Data Import")
		di.import_type = "Insert New Records"
		di.reference_doctype = "Lead"
		di.import_file = f.file_url
		di.insert()
		return di

	def _targets(self, di):
		return {r.source_value: r.target_value for r in di.value_mappings}

	def test_unique_full_name_is_mapped(self):
		di = self._import([("din one", "Amegha CS"), ("din two", "  amegha   cs ")])
		targets = self._targets(di)
		self.assertEqual(targets.get("Amegha CS"), UNIQUE)

	def test_ambiguous_disabled_and_unknown_stay_unmapped(self):
		di = self._import([("din a", "Dintwin Kumar"), ("din b", "Dingone Raj"), ("din c", "Nobody Here")])
		targets = self._targets(di)
		self.assertEqual(set(targets), {"Dintwin Kumar", "Dingone Raj", "Nobody Here"})
		self.assertFalse(any(targets.values()))

	def test_user_mapping_is_kept(self):
		di = self._import([("din x", "Nobody Here")])
		di.value_mappings[0].target_value = TWIN_A
		di.save()
		self.assertEqual(self._targets(di)["Nobody Here"], TWIN_A)

	def test_import_uses_mapped_user(self):
		di = self._import([("din import check", "Amegha CS")])
		Importer("Lead", data_import=di).import_data()
		self.assertEqual(
			frappe.db.get_value("Lead", {"first_name": "din import check"}, "custom_lead_user"), UNIQUE
		)
