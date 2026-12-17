"""Employee Access: the Employee self-edit fields (validate_employee_edit) and the Employee Profile Request
(future.hr.access.profile): request, HR approval / rejection, notifications and who sees a request."""

import frappe
from frappe.tests import IntegrationTestCase

from future.hr.access import profile, seed, settings
from future.hr.access.tests import test_scope as ts
from future.mobile.connect.context import clear_settings_cache
from future.mobile.tests import seed as test_seed

SETTINGS = "Future HR Settings"
REQUEST = "Employee Profile Request"
# requestable by default: not in the self-edit list nor the blocklist (design §7: bank details are)
REQUESTABLE = "bank_name"


class TestEmployeeProfile(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		test_seed.run()
		frappe.db.commit()

	def setUp(self):
		frappe.set_user("Administrator")
		self.addCleanup(self._rollback)
		if not frappe.db.exists("Employee Access Rule", {"parent": SETTINGS}):
			settings.seed_defaults()
		self.manager = ts._user("manager", ["Employee"])
		self.plain = ts._user("plain", ["Employee"])
		self.hr = ts._user("hr", ["Employee", "HR User"])
		self.users = (self.manager, self.plain, self.hr)
		self.manager_emp = ts._emp("Manager", user_id=self.manager)
		self.plain_emp = ts._emp("Plain", user_id=self.plain, reports_to=self.manager_emp)
		self.hr_emp = ts._emp("Hr", user_id=self.hr)
		# ANDed with the hooks; Task 4's switch removes them for real
		frappe.db.delete("User Permission", {"user": ("in", self.users)})
		for user in self.users:
			frappe.cache.hdel("user_permissions", user)
			frappe.clear_cache(user=user)
		settings.clear_cache()

	def _rollback(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()
		frappe.clear_cache(doctype="Employee")
		settings.clear_cache()
		clear_settings_cache()

	def _enable(self, on=1):
		frappe.db.set_single_value(SETTINGS, "employee_access_enabled", on)
		settings.clear_cache()

	def _as(self, user):
		frappe.set_user(user)
		settings.clear_cache()

	def _own_save(self, **values):
		"""Save the plain user's own Employee as that user, through the Desk's permission checks."""
		self._as(self.plain)
		doc = frappe.get_doc("Employee", self.plain_emp)
		doc.update(values)
		doc.save()
		return doc

	def _request(self, value="New Bank", fieldname=REQUESTABLE, reason="Changed bank"):
		self._as(self.plain)
		return profile.request_change(
			self.plain_emp, [{"fieldname": fieldname, "value": value}], reason=reason
		)

	def _notified(self, user, name):
		return frappe.db.exists(
			"PWA Notification",
			{"to_user": user, "reference_document_type": REQUEST, "reference_document_name": name},
		)

	def test_employee_edits_allowed_field(self):
		# switch off: the hook stays out of the way (the role has no Employee write today)
		frappe.set_user("Administrator")
		emp = frappe.get_doc("Employee", self.plain_emp)
		emp.bank_name = "Set By HR"
		emp.save()
		self._enable(1)
		seed.grant_access()
		doc = self._own_save(cell_number="9876543210", personal_email="plain.home@access.test")
		self.assertEqual(frappe.db.get_value("Employee", doc.name, "cell_number"), "9876543210")

	def test_employee_blocked_on_restricted_field(self):
		self._enable(1)
		seed.grant_access()
		with self.assertRaisesRegex(frappe.ValidationError, "Use Request Change for"):
			self._own_save(bank_name="Self Bank")
		frappe.set_user("Administrator")
		self.assertNotEqual(frappe.db.get_value("Employee", self.plain_emp, "bank_name"), "Self Bank")
		# a mix of allowed and restricted fields is refused as a whole
		with self.assertRaisesRegex(frappe.ValidationError, "Use Request Change for"):
			self._own_save(cell_number="9000000001", marital_status="Married")
		# unrestricted users and system code paths are not affected
		self._as(self.hr)
		emp = frappe.get_doc("Employee", self.plain_emp)
		emp.bank_name = "HR Bank"
		emp.save()
		self._as(self.plain)
		emp = frappe.get_doc("Employee", self.plain_emp)
		emp.bank_name = "System Bank"
		emp.save(ignore_permissions=True)
		self.assertEqual(frappe.db.get_value("Employee", self.plain_emp, "bank_name"), "System Bank")

	def test_request_change_creates_pending_request(self):
		self._enable(1)
		frappe.set_user("Administrator")
		frappe.db.set_value("Employee", self.plain_emp, REQUESTABLE, "Old Bank")
		name = self._request("New Bank")
		frappe.set_user("Administrator")
		doc = frappe.get_doc(REQUEST, name)
		self.assertEqual(doc.status, "Pending")
		self.assertEqual(doc.employee, self.plain_emp)
		self.assertEqual(doc.reason, "Changed bank")
		self.assertEqual(len(doc.items), 1)
		row = doc.items[0]
		self.assertEqual(
			(row.fieldname, row.current_value, row.requested_value), (REQUESTABLE, "Old Bank", "New Bank")
		)
		self.assertTrue(row.label)
		# HR is told; the employee's record is untouched
		self.assertTrue(self._notified(self.hr, name))
		self.assertEqual(frappe.db.get_value("Employee", self.plain_emp, REQUESTABLE), "Old Bank")
		# only for the caller's own employee
		self._as(self.manager)
		with self.assertRaises(frappe.PermissionError):
			profile.request_change(self.plain_emp, [{"fieldname": REQUESTABLE, "value": "X"}])

	def test_request_rejects_blocklisted_field(self):
		self._enable(1)
		for fieldname in ("designation", "employee_number", "cell_number", "education", "no_such_field"):
			with self.subTest(fieldname=fieldname), self.assertRaises(frappe.ValidationError):
				self._request("X", fieldname=fieldname)
		frappe.set_user("Administrator")
		self.assertFalse(frappe.db.exists(REQUEST, {"employee": self.plain_emp}))

	def test_hr_approve_applies_values_and_version(self):
		self._enable(1)
		frappe.set_user("Administrator")
		frappe.db.set_value(
			"Employee", self.plain_emp, {"bank_name": "Old Bank", "cell_number": "9000000009"}
		)
		name = self._request("Approved Bank")
		self._as(self.hr)
		profile.decide(name, "Approve", remarks="Checked")
		frappe.set_user("Administrator")
		doc = frappe.get_doc(REQUEST, name)
		self.assertEqual(doc.status, "Approved")
		self.assertEqual(doc.decided_by, self.hr)
		self.assertTrue(doc.decided_on)
		self.assertEqual(doc.remarks, "Checked")
		emp = frappe.db.get_value("Employee", self.plain_emp, ["bank_name", "cell_number"], as_dict=True)
		self.assertEqual(emp.bank_name, "Approved Bank")
		self.assertEqual(emp.cell_number, "9000000009")  # only the requested field is written
		version = frappe.get_all(
			"Version",
			filters={"ref_doctype": "Employee", "docname": self.plain_emp, "owner": self.hr},
			fields=["data"],
			order_by="creation desc",
			limit=1,
		)
		self.assertTrue(version)
		changed = frappe.parse_json(version[0].data).get("changed")
		self.assertEqual([c[0] for c in changed], ["bank_name"])
		self.assertTrue(self._notified(self.plain, name))
		# decided once
		with self.assertRaises(frappe.ValidationError):
			self._as(self.hr)
			profile.decide(name, "Reject")

	def test_reject_leaves_employee_unchanged(self):
		self._enable(1)
		frappe.set_user("Administrator")
		frappe.db.set_value("Employee", self.plain_emp, REQUESTABLE, "Old Bank")
		name = self._request("Rejected Bank")
		self._as(self.hr)
		profile.decide(name, "Reject", remarks="No proof")
		frappe.set_user("Administrator")
		doc = frappe.get_doc(REQUEST, name)
		self.assertEqual((doc.status, doc.decided_by, doc.remarks), ("Rejected", self.hr, "No proof"))
		self.assertTrue(doc.decided_on)
		self.assertEqual(frappe.db.get_value("Employee", self.plain_emp, REQUESTABLE), "Old Bank")
		self.assertTrue(self._notified(self.plain, name))

	def test_request_visible_to_owner_and_hr_only(self):
		self._enable(1)
		name = self._request()
		frappe.set_user("Administrator")
		doc = frappe.get_doc(REQUEST, name)
		for user, expected in ((self.plain, True), (self.hr, True), (self.manager, False)):
			with self.subTest(user=user):
				listed = set(frappe.get_list(REQUEST, user=user, pluck="name", limit=0))
				self.assertEqual(name in listed, expected)
				self.assertEqual(frappe.has_permission(REQUEST, "read", doc=doc, user=user), expected)
		# the team view never reaches a request, even with the switch off
		self._enable(0)
		self.assertFalse(frappe.has_permission(REQUEST, "read", doc=doc, user=self.manager))

	def test_non_hr_cannot_decide(self):
		self._enable(1)
		name = self._request()
		for user in (self.plain, self.manager):
			with self.subTest(user=user), self.assertRaises(frappe.PermissionError):
				self._as(user)
				profile.decide(name, "Approve")
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value(REQUEST, name, "status"), "Pending")
		self.assertNotEqual(frappe.db.get_value("Employee", self.plain_emp, REQUESTABLE), "New Bank")
