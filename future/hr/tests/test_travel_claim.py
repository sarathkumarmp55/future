"""Expense Claim travel lines (future.hr.travel.claim): each travel line priced by the travel engine on
save, the sanction rule, exception reasons, the claim deadline, the Travel Request for inland trips,
advances against what is sanctioned, the approver paths that must not overwrite a travel line's
sanctioned amount, lines filed from older apps, and odometer photos that keep their location.

The seed (future.mobile.tests.seed) gives fatma (employee), salim (her expense approver) and huda (HR
User). Every test runs inside a savepoint that is rolled back: the travel tables (Apply Travel
Defaults), the switch, the users and the claims all go with it, so futuretest keeps its data."""

import os
from io import BytesIO
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, nowdate
from PIL import Image

from future.hr.travel import claim, defaults, engine, policy
from future.hr.travel.policy import CLAIM_TYPES, MIDDLE
from future.mobile.api.v1 import approvals, expense
from future.mobile.connect import chain
from future.mobile.tests.seed import (
	ABBR,
	COMPANY,
	EMPLOYEE_USER,
	EXPENSE_PAYABLE_ACCOUNT,
	HR_USER,
	MANAGER_USER,
	run,
)
from future.mobile.utils import approvers
from future.mobile.utils import receipts as receipt_utils

SETTINGS = policy.SETTINGS
SAVEPOINT = "travel_claim_test"
HR_HEAD = "travel.head@alnoor.test"
OUTSIDER = "travel.outsider@alnoor.test"
HOTEL = CLAIM_TYPES["Hotel"]
OWN_VEHICLE = CLAIM_TYPES["Own Vehicle"]
PARKING = CLAIM_TYPES["Parking & Toll"]
HR_ONLY = claim.APPROVER_MESSAGE
FROZEN = "This claim has been decided. Its expenses and amounts can no longer be changed."
INLAND = 120  # km one way: an inland trip


def hotel(amount=5000, **extra) -> dict:
	"""A one-night hotel line in Bengaluru (category A: ₹3,500 a night for Middle Management)."""
	return {
		"expense_type": HOTEL,
		"amount": amount,
		"custom_city": "Bengaluru",
		"custom_distance_km": INLAND,
		"custom_nights": 1,
		**extra,
	}


def own_vehicle(km=40, amount=200, **extra) -> dict:
	"""A Two-Wheeler line: ₹5 a km, 50 km a day for Middle Management, odometer photos required."""
	return {
		"expense_type": OWN_VEHICLE,
		"amount": amount,
		"custom_vehicle": "Two-Wheeler",
		"custom_km": km,
		**extra,
	}


def gps_jpeg(colour="white") -> bytes:
	"""A small JPEG carrying a GPS position in its EXIF (another colour: another file)."""
	image = Image.new("RGB", (32, 32), colour)
	exif = Image.Exif()
	gps = exif.get_ifd(0x8825)
	gps[1] = "N"
	gps[2] = (12.0, 58.0, 20.0)
	gps[3] = "E"
	gps[4] = (77.0, 35.0, 40.0)
	out = BytesIO()
	image.save(out, format="JPEG", exif=exif)
	return out.getvalue()


def has_gps(raw: bytes) -> bool:
	with Image.open(BytesIO(raw)) as image:
		return bool(image.getexif().get_ifd(0x8825))


class TestTravelClaim(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = run()
		frappe.db.commit()
		cls.employee = cls.seed["employee"]

	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.savepoint(SAVEPOINT)
		for parentfield, child in policy.TABLES.items():
			frappe.db.delete(child, {"parent": SETTINGS, "parentfield": parentfield})
		frappe.db.set_single_value(SETTINGS, {defaults.APPLIED_FIELD: None})
		defaults.apply_travel_defaults(dry_run=0)
		for expense_type in CLAIM_TYPES.values():
			doc = frappe.get_doc("Expense Claim Type", expense_type)
			if not any(a.company == COMPANY for a in doc.accounts):
				doc.append("accounts", {"company": COMPANY, "default_account": f"Travel Expenses - {ABBR}"})
				doc.save(ignore_permissions=True)
		for user, name in ((HR_HEAD, "Travel Head"), (OUTSIDER, "Outsider")):
			if not frappe.db.exists("User", user):
				frappe.get_doc(
					{
						"doctype": "User",
						"email": user,
						"first_name": name,
						"send_welcome_email": 0,
						# Expense Approver: may open and save claims it does not own (no Employee record)
						"roles": [{"role": "Employee"}, {"role": "Expense Approver"}],
					}
				).insert(ignore_permissions=True)
		frappe.db.set_single_value(
			SETTINGS, {policy.ENABLED_FIELD: 1, "travel_hr_head": HR_HEAD, "travel_claim_deadline_days": 7}
		)
		for employee in (self.employee, self.seed["hr_employee"]):
			frappe.db.set_value(
				"Employee",
				employee,
				{
					"grade": MIDDLE,
					"custom_regular_traveller": 1,
					"custom_vehicle_approved": 1,
					"expense_approver": MANAGER_USER,
					"custom_approval_level_1": None,
					"custom_approval_level_2": None,
					"date_of_joining": add_days(nowdate(), -400),
				},
			)
		self.files = []
		frappe.clear_document_cache(SETTINGS, SETTINGS)
		engine.clear_cache()
		frappe.local.response = frappe._dict()

	def tearDown(self):
		frappe.set_user("Administrator")
		for name in self.files:  # their disk files do not roll back
			if frappe.db.exists("File", name):
				frappe.delete_doc("File", name, force=1, ignore_permissions=True)
		frappe.db.rollback(save_point=SAVEPOINT)
		for user in (HR_USER, HR_HEAD, OUTSIDER):  # roles added in a test are rolled back: forget them
			frappe.clear_cache(user=user)
		frappe.clear_document_cache(SETTINGS, SETTINGS)
		engine.clear_cache()
		frappe.local.response = frappe._dict()

	# -- helpers -----------------------------------------------------------------------------------

	def switch(self, on: bool):
		frappe.db.set_single_value(SETTINGS, policy.ENABLED_FIELD, int(on))
		frappe.clear_document_cache(SETTINGS, SETTINGS)

	def desk_claim(self, *lines, user=EMPLOYEE_USER, employee=None, **values):
		"""A claim saved from the Desk form by `user` (fatma by default)."""
		cost_center = frappe.get_cached_value("Company", COMPANY, "cost_center")
		frappe.set_user(user)
		doc = frappe.get_doc(
			{
				"doctype": "Expense Claim",
				"employee": employee or self.employee,
				"company": COMPANY,
				"posting_date": nowdate(),
				"expense_approver": MANAGER_USER,
				"payable_account": EXPENSE_PAYABLE_ACCOUNT,
				"cost_center": cost_center,
				"expenses": [
					{"expense_date": nowdate(), "description": "Trip", "cost_center": cost_center, **line}
					for line in lines
				],
				**values,
			}
		).insert()
		frappe.set_user("Administrator")
		return doc

	def app_claim(self, items):
		"""A claim filed through the app's create (api/v1/expense) by fatma, without receipts."""
		frappe.set_user(EMPLOYEE_USER)
		name = expense._create(self.employee, items, "Client visit", "", [])["name"]
		frappe.set_user("Administrator")
		return frappe.get_doc("Expense Claim", name)

	def save_as(self, doc, user):
		"""Save as `user`, with that user's own permissions."""
		frappe.set_user(user)
		try:
			doc.save()
		finally:
			frappe.set_user("Administrator")
		return doc

	def odometer_file(self, doc, user=EMPLOYEE_USER, which="start") -> str:
		"""An odometer photo `user` uploads to the claim (receipts.attach_odometer_photo); its url."""
		frappe.set_user(user)
		try:
			colour = "white" if which == "start" else "black"
			url = receipt_utils.attach_odometer_photo(doc.name, f"odometer-1-{which}.jpg", gps_jpeg(colour))
		finally:
			frappe.set_user("Administrator")
		self.files += frappe.get_all("File", {"file_url": url}, pluck="name")
		return url

	def attach_odometers(self, doc):
		"""The employee photographs both odometer readings and saves the claim."""
		row = doc.expenses[0]
		row.custom_odometer_start = self.odometer_file(doc)
		row.custom_odometer_end = self.odometer_file(doc, which="end")
		return self.save_as(doc, EMPLOYEE_USER)

	def travel_request(self, submit=True, **values) -> str:
		purpose = "ZZ Travel Claim Test"
		if not frappe.db.exists("Purpose of Travel", purpose):
			frappe.get_doc({"doctype": "Purpose of Travel", "purpose_of_travel": purpose}).insert()
		# Filed and approved with the policy off (stock HRMS): its own approval flow is
		# test_travel_request's; here only "an approved request" matters.
		was_on = policy.enabled()
		self.switch(False)
		try:
			doc = frappe.get_doc(
				{
					"doctype": "Travel Request",
					"travel_type": "Domestic",
					"purpose_of_travel": purpose,
					"employee": self.employee,
					"company": COMPANY,
					**values,
				}
			).insert(ignore_permissions=True)
			if submit:
				doc.submit()
		finally:
			self.switch(was_on)
		return doc.name

	# -- switch off: today's behaviour -------------------------------------------------------------

	def test_switch_off_claim_unchanged(self):
		self.switch(False)
		app = self.app_claim([{"expense_type": HOTEL, "expense_date": nowdate(), "amount": "5000"}])
		row = app.expenses[0]
		self.assertEqual(row.sanctioned_amount, 5000)
		self.assertFalse(row.custom_travel_item)
		self.assertFalse(row.custom_legacy_travel)
		self.assertFalse(row.custom_needs_exception)

		desk = self.desk_claim({"expense_type": HOTEL, "amount": 5000, "sanctioned_amount": 4000})
		self.assertEqual(desk.expenses[0].sanctioned_amount, 4000)  # the Desk's own value, untouched
		self.assertFalse(desk.expenses[0].custom_travel_item)
		desk.run_method("onload")
		self.assertIsNone(desk.get_onload().get("travel_policy_enabled"))

		frappe.set_user(MANAGER_USER)
		approvals.act("expense", desk.name, "approve")
		frappe.set_user("Administrator")
		self.assertEqual(
			frappe.db.get_value("Expense Claim Detail", desk.expenses[0].name, "sanctioned_amount"), 5000
		)  # approving sanctions every row in full, as before

	# -- pricing and the sanction rule -------------------------------------------------------------

	def test_hotel_over_limit_capped_with_reason(self):
		doc = self.desk_claim(hotel(custom_exception_reason="Only hotel near the client site"))
		row = doc.expenses[0]
		self.assertEqual(row.custom_travel_item, "Hotel")
		self.assertEqual(row.custom_city_category, "A")
		self.assertEqual(row.custom_policy_amount, 3500)
		self.assertTrue(row.custom_needs_exception)
		self.assertIn("above the policy amount", row.custom_policy_reasons)
		self.assertEqual(row.sanctioned_amount, 3500)
		self.assertEqual(doc.total_sanctioned_amount, 3500)
		self.assertEqual(doc.total_claimed_amount, 5000)

	def test_exception_reason_required(self):
		with self.assertRaisesRegex(frappe.ValidationError, "exception reason"):
			self.desk_claim(hotel())
		self.desk_claim(hotel(amount=3000))  # within the limit: no reason needed

	def test_within_policy_line_sanctioned_in_full(self):
		doc = self.desk_claim(own_vehicle(custom_exception_reason="Photos to follow"))
		self.assertIn("odometer", doc.expenses[0].custom_policy_reasons)
		self.attach_odometers(doc)
		row = doc.expenses[0]
		self.assertEqual(row.custom_policy_amount, 200)
		self.assertFalse(row.custom_needs_exception)
		self.assertEqual(row.sanctioned_amount, 200)

	def test_non_travel_line_unchanged_with_switch_on(self):
		doc = self.desk_claim({"expense_type": "Food", "amount": 50, "sanctioned_amount": 40})
		row = doc.expenses[0]
		self.assertFalse(row.custom_travel_item)
		self.assertEqual(row.sanctioned_amount, 40)
		self.assertFalse(row.custom_policy_amount)
		app = self.app_claim([{"expense_type": "Food", "expense_date": nowdate(), "amount": "50"}])
		self.assertEqual(app.expenses[0].sanctioned_amount, 50)
		self.assertFalse(app.expenses[0].custom_legacy_travel)

		# A travel line changed to a non-travel type drops its policy figures.
		travel = self.desk_claim(hotel(custom_exception_reason="Client site"))
		travel.expenses[0].expense_type = "Food"
		self.save_as(travel, EMPLOYEE_USER)
		row = travel.expenses[0]
		self.assertFalse(row.custom_travel_item)
		self.assertEqual((row.custom_policy_amount, row.custom_needs_exception), (0, 0))
		self.assertFalse(row.custom_policy_reasons)

	def test_desk_amount_change_does_not_overwrite_sanction(self):
		doc = self.desk_claim(hotel(custom_exception_reason="Client site"))
		row = doc.expenses[0]
		# The Desk form's amount handler (HRMS) copies the claimed amount into the sanctioned one.
		row.amount = row.sanctioned_amount = 6000
		self.save_as(doc, EMPLOYEE_USER)
		self.assertEqual(doc.expenses[0].sanctioned_amount, 3500)
		doc.expenses[0].sanctioned_amount = 3000  # a lower sanction set by hand stays
		self.save_as(doc, EMPLOYEE_USER)
		self.assertEqual(doc.expenses[0].sanctioned_amount, 3000)
		doc.run_method("onload")
		self.assertEqual(doc.get_onload().get("travel_policy_enabled"), True)

	def test_approve_keeps_policy_sanction(self):
		"""Approving never overwrites a travel line's sanction with the claimed amount; the approval that
		completes the travel levels (Task 4, TR-19) approves the exception, so it is sanctioned as claimed."""
		frappe.db.set_single_value(SETTINGS, "travel_management_user", MANAGER_USER)
		frappe.clear_document_cache(SETTINGS, SETTINGS)
		doc = self.desk_claim(
			hotel(custom_exception_reason="Client site"), {"expense_type": "Food", "amount": 40}
		)
		levels = chain.doc_levels(frappe.get_doc("Expense Claim", doc.name))
		self.assertEqual(levels[-2:], [(HR_HEAD, "HR Head"), (MANAGER_USER, "Management")])
		for user, _label in levels[:-1]:
			frappe.set_user(user)
			approvals.act("expense", doc.name, "approve")
			frappe.set_user("Administrator")
			doc.reload()
			self.assertEqual((doc.docstatus, doc.approval_status), (0, "Draft"))
			self.assertEqual(doc.expenses[0].sanctioned_amount, 3500)
		frappe.set_user(MANAGER_USER)
		approvals.act("expense", doc.name, "approve")
		frappe.set_user("Administrator")
		doc.reload()
		self.assertEqual((doc.docstatus, doc.approval_status), (1, "Approved"))
		self.assertEqual([r.sanctioned_amount for r in doc.expenses], [5000, 40])
		self.assertEqual(doc.total_sanctioned_amount, 5040)

		# An approved exception with the amount HR Head set (below the claimed one) stays too.
		legacy = self.app_claim([{"expense_type": HOTEL, "expense_date": nowdate(), "amount": "5000"}])
		legacy.expenses[0].custom_exception_approved = 1
		self.save_as(legacy, HR_HEAD)
		legacy.expenses[0].sanctioned_amount = 4200
		self.save_as(legacy, HR_HEAD)
		for user, _label in chain.doc_levels(frappe.get_doc("Expense Claim", legacy.name)):
			frappe.set_user(user)
			approvals.act("expense", legacy.name, "approve")
			frappe.set_user("Administrator")
		legacy.reload()
		self.assertEqual((legacy.docstatus, legacy.expenses[0].sanctioned_amount), (1, 4200))

	def test_exception_approved_sanctions_claimed(self):
		doc = self.desk_claim(hotel(custom_exception_reason="Client site"))
		doc.expenses[0].custom_exception_approved = 1
		with self.assertRaisesRegex(frappe.ValidationError, HR_ONLY):
			self.save_as(doc, EMPLOYEE_USER)
		doc.reload()
		doc.expenses[0].custom_exception_approved = 1
		self.save_as(doc, HR_HEAD)
		self.assertEqual(doc.expenses[0].sanctioned_amount, 5000)
		# A new claimed amount is not what was approved: back to the policy amount.
		doc.expenses[0].amount = 6000
		self.save_as(doc, EMPLOYEE_USER)
		self.assertFalse(doc.expenses[0].custom_exception_approved)
		self.assertEqual(doc.expenses[0].sanctioned_amount, 3500)

	def test_permission_breach_stays_zero_until_approved(self):
		frappe.db.set_value("Employee", self.employee, "custom_vehicle_approved", 0)
		doc = self.desk_claim(own_vehicle(custom_exception_reason="Urgent client visit"))
		self.attach_odometers(doc)
		row = doc.expenses[0]
		self.assertEqual(row.custom_policy_amount, 0)
		self.assertTrue(row.custom_needs_exception)
		self.assertIn("prior approval", row.custom_policy_reasons)
		self.assertEqual(row.sanctioned_amount, 0)
		row.custom_exception_approved = 1
		self.save_as(doc, HR_HEAD)
		self.assertEqual(doc.expenses[0].sanctioned_amount, 200)

	# -- released apps -----------------------------------------------------------------------------

	def test_legacy_travel_line_flagged_not_refused(self):
		doc = self.app_claim(
			[
				{"expense_type": HOTEL, "expense_date": nowdate(), "amount": "5000", "description": "Hotel"},
				{"expense_type": "Food", "expense_date": nowdate(), "amount": "40"},
			]
		)
		travel, food = doc.expenses
		self.assertEqual(travel.custom_travel_item, "Hotel")
		self.assertTrue(travel.custom_legacy_travel)
		self.assertTrue(travel.custom_needs_exception)
		self.assertEqual(travel.custom_policy_amount, 0)
		self.assertEqual(travel.sanctioned_amount, 0)
		self.assertIn("older app", travel.custom_policy_reasons)
		self.assertFalse(food.custom_travel_item)
		self.assertEqual(food.sanctioned_amount, 40)
		# HR Head approves the exception and sets the amount.
		travel.custom_exception_approved = 1
		self.save_as(doc, HR_HEAD)
		self.assertEqual(doc.expenses[0].sanctioned_amount, 5000)
		doc.expenses[0].sanctioned_amount = 4200
		self.save_as(doc, HR_HEAD)
		self.assertEqual(doc.expenses[0].sanctioned_amount, 4200)

	def test_company_booked_hotel_refused(self):
		with patch.object(claim, "booked_by_company", return_value=True):
			with self.assertRaisesRegex(frappe.ValidationError, "company booked the hotel"):
				self.desk_claim(hotel(amount=3000))
			doc = self.app_claim([{"expense_type": HOTEL, "expense_date": nowdate(), "amount": "3000"}])
		self.assertTrue(doc.expenses[0].custom_legacy_travel)  # older apps are flagged, never refused

	# -- deadline, travel request, advances --------------------------------------------------------

	def test_claim_deadline_needs_exception(self):
		late = self.desk_claim(
			{
				"expense_type": PARKING,
				"amount": 100,
				"expense_date": add_days(nowdate(), -10),
				"custom_exception_reason": "Was travelling",
			}
		)
		row = late.expenses[0]
		self.assertTrue(row.custom_needs_exception)
		self.assertIn("10 days after", row.custom_policy_reasons)
		self.assertIn("7 days", row.custom_policy_reasons)
		self.assertEqual((row.custom_policy_amount, row.sanctioned_amount), (0, 0))
		# The deadline runs from the day the claim was filed: moving its posting date does not help.
		late.posting_date = add_days(nowdate(), -9)
		self.save_as(late, EMPLOYEE_USER)
		self.assertIn("10 days after", late.expenses[0].custom_policy_reasons)
		backdated = self.desk_claim(
			{
				"expense_type": PARKING,
				"amount": 100,
				"expense_date": add_days(nowdate(), -10),
				"custom_exception_reason": "Was travelling",
			},
			posting_date=add_days(nowdate(), -9),
		)
		self.assertIn("10 days after", backdated.expenses[0].custom_policy_reasons)
		on_time = self.desk_claim(
			{"expense_type": PARKING, "amount": 100, "expense_date": add_days(nowdate(), -3)}
		)
		self.assertFalse(on_time.expenses[0].custom_needs_exception)
		self.assertEqual(on_time.expenses[0].sanctioned_amount, 100)

	def test_inland_line_needs_travel_request_unless_regular_traveller(self):
		frappe.db.set_value("Employee", self.employee, "custom_regular_traveller", 0)
		doc = self.desk_claim(hotel(amount=3000, custom_exception_reason="Forgot the request"))
		row = doc.expenses[0]
		self.assertTrue(row.custom_needs_exception)
		self.assertIn("Travel Request", row.custom_policy_reasons)
		self.assertEqual(row.sanctioned_amount, 0)

		draft = self.travel_request(submit=False)
		doc.expenses[0].custom_travel_request = draft  # not approved yet
		self.save_as(doc, EMPLOYEE_USER)
		self.assertTrue(doc.expenses[0].custom_needs_exception)

		approved = self.travel_request()
		doc.expenses[0].custom_travel_request = approved
		self.save_as(doc, EMPLOYEE_USER)
		self.assertFalse(doc.expenses[0].custom_needs_exception)
		self.assertEqual(doc.expenses[0].sanctioned_amount, 3000)

		frappe.db.set_value("Employee", self.employee, "custom_regular_traveller", 1)
		plain = self.desk_claim(hotel(amount=3000))
		self.assertFalse(plain.expenses[0].custom_needs_exception)

	def test_advances_above_sanctioned_refused(self):
		doc = frappe.get_doc(
			{
				"doctype": "Expense Claim",
				"employee": self.employee,
				"company": COMPANY,
				"expenses": [
					{
						"expense_type": HOTEL,
						"custom_travel_item": "Hotel",
						"amount": 5000,
						"sanctioned_amount": 3500,
					}
				],
				"advances": [{"employee_advance": "ADV-X", "allocated_amount": 4000}],
			}
		)
		with self.assertRaisesRegex(frappe.ValidationError, "return the rest"):
			claim.check_advances(doc)
		doc.advances[0].allocated_amount = 3500
		claim.check_advances(doc)
		self.switch(False)
		doc.advances[0].allocated_amount = 4000
		claim.check_advances(doc)  # switch off: HRMS's own check only

	# -- fix round 1: who approves, server-owned fields, stale approvals, odometer photos -----------

	def test_exception_approval_roles(self):
		hr_employee = self.seed["hr_employee"]
		own = self.desk_claim(
			hotel(custom_exception_reason="Client site"), user=HR_USER, employee=hr_employee
		)
		own.expenses[0].custom_exception_approved = 1
		with self.assertRaisesRegex(frappe.ValidationError, HR_ONLY):
			self.save_as(own, HR_USER)  # HR User, own claim

		other = self.desk_claim(hotel(custom_exception_reason="Client site"))
		other.expenses[0].custom_exception_approved = 1
		with self.assertRaisesRegex(frappe.ValidationError, HR_ONLY):
			self.save_as(other, HR_USER)  # plain HR User, someone else's claim

		frappe.get_doc("User", HR_USER).add_roles("HR Manager")  # fixture
		own.reload()
		own.expenses[0].custom_exception_approved = 1
		with self.assertRaisesRegex(frappe.ValidationError, HR_ONLY):
			self.save_as(own, HR_USER)  # never on one's own claim, whatever the role
		other.reload()
		other.expenses[0].custom_exception_approved = 1
		self.save_as(other, HR_USER)  # HR Manager on someone else's claim
		self.assertEqual(other.expenses[0].sanctioned_amount, 5000)

		third = self.desk_claim(hotel(custom_exception_reason="Client site"))
		third.expenses[0].custom_exception_approved = 1
		self.save_as(third, HR_HEAD)  # the settings' HR Head
		self.assertEqual(third.expenses[0].sanctioned_amount, 5000)

	def test_server_fields_cannot_be_forged(self):
		doc = self.desk_claim(hotel(custom_exception_reason="Client site"))
		# fixture: decided in the Desk, not yet submitted
		frappe.db.set_value("Expense Claim", doc.name, "approval_status", "Approved")
		frappe.set_user(doc.expense_approver)  # the claim's expense approver (travel levels, Task 4)
		forged = frappe.get_doc("Expense Claim", doc.name)
		row = forged.expenses[0]
		row.custom_policy_amount = 5000
		row.custom_needs_exception = 0
		row.custom_policy_reasons = None
		row.sanctioned_amount = 5000
		forged.save()
		frappe.set_user("Administrator")
		row = frappe.get_doc("Expense Claim", doc.name).expenses[0]
		self.assertEqual((row.custom_policy_amount, row.custom_needs_exception), (3500, 1))
		self.assertIn("above the policy amount", row.custom_policy_reasons)
		self.assertEqual(row.sanctioned_amount, 3500)

		# Only the app's create flags a line as filed from an older build.
		desk = self.desk_claim(
			hotel(
				amount=3000,
				custom_legacy_travel=1,
				custom_policy_amount=9999,
				custom_needs_exception=1,
			)
		)
		row = desk.expenses[0]
		self.assertFalse(row.custom_legacy_travel)
		# An approval ticked on a non-travel line is dropped, and cannot ride along into a travel type.
		food = self.desk_claim({"expense_type": "Food", "amount": 40, "custom_exception_approved": 1})
		self.assertFalse(food.expenses[0].custom_exception_approved)
		food.expenses[0].update(hotel(custom_exception_reason="Client site", custom_exception_approved=1))
		with self.assertRaisesRegex(frappe.ValidationError, HR_ONLY):
			self.save_as(food, EMPLOYEE_USER)
		self.assertEqual((row.custom_policy_amount, row.custom_needs_exception), (3500, 0))
		self.assertEqual(row.sanctioned_amount, 3000)

	def test_approval_withdrawn_when_line_changes(self):
		doc = self.desk_claim(hotel(custom_exception_reason="Client site"))
		doc.expenses[0].custom_exception_approved = 1
		self.save_as(doc, HR_HEAD)
		self.assertEqual(doc.expenses[0].sanctioned_amount, 5000)
		row = doc.expenses[0]
		row.expense_type = OWN_VEHICLE
		row.custom_vehicle = "Two-Wheeler"
		row.custom_km = 1
		self.save_as(doc, EMPLOYEE_USER)
		row = doc.expenses[0]
		self.assertEqual(row.custom_travel_item, "Own Vehicle")
		self.assertFalse(row.custom_exception_approved)
		self.assertEqual(row.sanctioned_amount, row.custom_policy_amount)

		# A changed input withdraws it too, even when the claimed amount stays.
		doc = self.desk_claim(hotel(custom_exception_reason="Client site"))
		doc.expenses[0].custom_exception_approved = 1
		self.save_as(doc, HR_HEAD)
		doc.expenses[0].custom_nights = 2
		self.save_as(doc, EMPLOYEE_USER)
		self.assertFalse(doc.expenses[0].custom_exception_approved)
		self.assertEqual(doc.expenses[0].sanctioned_amount, 5000)  # 2 nights: ₹7,000 policy

	def test_odometer_values_must_be_own_attached_files(self):
		doc = self.desk_claim(
			own_vehicle(
				custom_odometer_start="x", custom_odometer_end="y", custom_exception_reason="Photos to follow"
			)
		)
		self.assertTrue(doc.expenses[0].custom_needs_exception)
		self.assertIn("odometer", doc.expenses[0].custom_policy_reasons)

		# Files someone else uploaded, or attached to another claim, are not the employee's photos.
		other_claim = self.desk_claim(own_vehicle(custom_exception_reason="Photos to follow"))
		elsewhere = self.odometer_file(other_claim)
		by_manager = self.odometer_file(doc, user="Administrator", which="end")
		frappe.db.set_value(
			"File", {"file_url": by_manager, "attached_to_name": doc.name}, "owner", MANAGER_USER
		)
		doc.expenses[0].custom_odometer_start = elsewhere
		doc.expenses[0].custom_odometer_end = by_manager
		self.save_as(doc, EMPLOYEE_USER)
		self.assertTrue(doc.expenses[0].custom_needs_exception)
		self.assertIn("odometer", doc.expenses[0].custom_policy_reasons)

		self.attach_odometers(doc)
		self.assertFalse(doc.expenses[0].custom_needs_exception)
		self.assertEqual(doc.expenses[0].sanctioned_amount, 200)

	# -- fix round 2: employee swap, per-line deadline, one photo for both readings ----------------

	def test_employee_swap_withdraws_approvals(self):
		"""An HR Manager cannot approve their own exception by swapping the claim's employee."""
		frappe.get_doc("User", HR_USER).add_roles("HR Manager")  # fixture
		own = self.desk_claim(
			hotel(custom_exception_reason="Client site"), user=HR_USER, employee=self.seed["hr_employee"]
		)
		own.employee = self.employee  # someone else's claim now ...
		own.expenses[0].custom_exception_approved = 1  # ... and approve in the same save: refused
		with self.assertRaisesRegex(frappe.ValidationError, "separate save"):
			self.save_as(own, HR_USER)
		own.reload()
		own.employee = self.employee
		self.save_as(own, HR_USER)
		own.expenses[0].custom_exception_approved = 1  # still her claim (TR-14 applicant lock)
		with self.assertRaisesRegex(frappe.ValidationError, HR_ONLY):
			self.save_as(own, HR_USER)

		# An approval given for one employee does not move with the claim to another.
		other = self.desk_claim(hotel(custom_exception_reason="Client site"))
		other.expenses[0].custom_exception_approved = 1
		self.save_as(other, HR_HEAD)
		self.assertEqual(other.expenses[0].sanctioned_amount, 5000)
		other.employee = self.seed["hr_employee"]
		self.save_as(other, HR_USER)
		row = frappe.get_doc("Expense Claim", other.name).expenses[0]
		self.assertEqual((row.custom_exception_approved, row.sanctioned_amount), (0, 3500))

	def test_deadline_per_line(self):
		old = self.desk_claim(hotel(amount=3000))
		frappe.db.set_value("Expense Claim", old.name, "creation", add_days(nowdate(), -20))  # fixture
		old.reload()
		old.append(
			"expenses",
			{
				"expense_type": PARKING,
				"amount": 100,
				"expense_date": add_days(nowdate(), -15),
				"description": "Toll",
				"cost_center": old.expenses[0].cost_center,
				"custom_exception_reason": "Was travelling",
			},
		)
		self.save_as(old, EMPLOYEE_USER)
		first, added = old.expenses
		self.assertIn("15 days after", added.custom_policy_reasons)  # new: claimed today
		self.assertFalse(first.custom_needs_exception)  # unchanged: claimed when the claim was made
		first.expense_date = add_days(nowdate(), -10)  # a changed line is claimed today
		first.custom_exception_reason = "Late"
		self.save_as(old, EMPLOYEE_USER)
		self.assertIn("10 days after", old.expenses[0].custom_policy_reasons)

	# -- fix round 3: applicant lock, full deadline triggers, stale ticks --------------------------

	def test_unlinked_user_cannot_self_approve(self):
		"""An HR Manager unlinks their own Employee's user, approves their claim, relinks: refused."""
		frappe.get_doc("User", HR_USER).add_roles("HR Manager")  # fixture
		hr_employee = self.seed["hr_employee"]
		own = self.desk_claim(
			hotel(custom_exception_reason="Client site"), user=HR_USER, employee=hr_employee
		)
		self.assertEqual(claim.stored_applicants(own), [HR_USER])
		frappe.set_user(HR_USER)
		employee = frappe.get_doc("Employee", hr_employee)
		employee.user_id = None
		employee.save()
		frappe.set_user("Administrator")
		self.assertFalse(frappe.db.get_value("Employee", hr_employee, "user_id"))
		own.expenses[0].custom_exception_approved = 1
		own.custom_applicant_users = None  # and the stored applicant cannot be cleared from the form
		with self.assertRaisesRegex(frappe.ValidationError, HR_ONLY):
			self.save_as(own, HR_USER)
		frappe.set_user(HR_USER)
		employee.reload()
		employee.user_id = HR_USER
		employee.save()
		frappe.set_user("Administrator")
		row = frappe.get_doc("Expense Claim", own.name).expenses[0]
		self.assertEqual((row.custom_exception_approved, row.sanctioned_amount), (0, 3500))

	def unlink_own_user(self):
		"""huda (HR Manager) clears her own Employee's user_id, with a real save; returns the Employee."""
		frappe.set_user(HR_USER)
		employee = frappe.get_doc("Employee", self.seed["hr_employee"])
		employee.user_id = None
		employee.save()
		frappe.set_user("Administrator")
		return employee

	def relink_own_user(self, employee):
		frappe.set_user(HR_USER)
		employee.reload()
		employee.user_id = HR_USER
		employee.save()
		frappe.set_user("Administrator")

	def test_swap_then_approve_refused(self):
		"""TR-15 probe: fatma's claim, huda unlinks her login, moves the claim to herself, approves next
		save, relinks: refused, and the claim ends unapproved at the policy amount."""
		frappe.get_doc("User", HR_USER).add_roles("HR Manager")  # fixture
		doc = self.desk_claim(hotel(custom_exception_reason="Client site"))
		employee = self.unlink_own_user()
		doc.employee = self.seed["hr_employee"]
		self.save_as(doc, HR_USER)
		doc.expenses[0].custom_exception_approved = 1
		with self.assertRaisesRegex(frappe.ValidationError, "no login linked"):
			self.save_as(doc, HR_USER)
		self.relink_own_user(employee)
		doc.reload()
		doc.save()  # any later save (here Administrator's) records huda's login as an applicant
		self.assertIn(HR_USER, claim.stored_applicants(doc))
		self.assertIn(EMPLOYEE_USER, claim.stored_applicants(doc))
		doc.expenses[0].custom_exception_approved = 1
		with self.assertRaisesRegex(frappe.ValidationError, HR_ONLY):
			self.save_as(doc, HR_USER)
		row = frappe.get_doc("Expense Claim", doc.name).expenses[0]
		self.assertEqual((row.custom_exception_approved, row.sanctioned_amount), (0, 3500))

		# Linked while the claim is moved to her: her login is stored at once.
		other = self.desk_claim(hotel(custom_exception_reason="Client site"))
		other.employee = self.seed["hr_employee"]
		self.save_as(other, HR_USER)
		self.assertEqual(claim.stored_applicants(other), [EMPLOYEE_USER, HR_USER])
		other.custom_applicant_users = EMPLOYEE_USER  # the client cannot drop her
		self.save_as(other, HR_USER)
		self.assertIn(HR_USER, claim.stored_applicants(other))

	def test_no_linked_user_refuses_approval(self):
		"""A claim filed for an employee with no login (here huda's, unlinked first): nobody approves its
		exception until the login is linked."""
		frappe.get_doc("User", HR_USER).add_roles("HR Manager")  # fixture
		employee = self.unlink_own_user()
		doc = self.desk_claim(
			hotel(custom_exception_reason="Client site"), user="Administrator", employee=employee.name
		)
		self.assertFalse(claim.stored_applicants(doc))
		for user in (HR_USER, HR_HEAD):
			doc.reload()
			doc.expenses[0].custom_exception_approved = 1
			with self.assertRaisesRegex(frappe.ValidationError, "no login linked"):
				self.save_as(doc, user)
		self.relink_own_user(employee)
		doc.reload()
		doc.expenses[0].custom_exception_approved = 1
		self.save_as(doc, HR_HEAD)  # linked: the HR Head approves
		self.assertEqual(doc.expenses[0].sanctioned_amount, 5000)
		self.assertIn(HR_USER, claim.stored_applicants(doc))

	def _old_claim(self, line):
		"""A claim filed 20 days ago with `line` dated 22 days ago: on time then."""
		doc = self.desk_claim(
			{"expense_date": add_days(nowdate(), -22), "custom_exception_reason": "Was travelling", **line}
		)
		frappe.db.set_value("Expense Claim", doc.name, "creation", add_days(nowdate(), -20))  # fixture
		doc.reload()
		self.save_as(doc, EMPLOYEE_USER)
		self.assertNotIn("days after", doc.expenses[0].custom_policy_reasons or "")
		return doc

	def test_deadline_triggers_on_any_priced_input(self):
		parking = self._old_claim({"expense_type": PARKING, "amount": 100})
		parking.expenses[0].update(hotel(amount=3000))  # retyped: a hotel claimed today
		self.save_as(parking, EMPLOYEE_USER)
		self.assertIn("22 days after", parking.expenses[0].custom_policy_reasons)

		stay = self._old_claim(hotel(amount=3000))
		stay.expenses[0].custom_nights = 2  # one more night, claimed today
		self.save_as(stay, EMPLOYEE_USER)
		self.assertIn("22 days after", stay.expenses[0].custom_policy_reasons)

	def test_tick_while_switch_off(self):
		self.switch(False)
		doc = self.desk_claim(hotel(custom_exception_reason="Client site"))
		doc.expenses[0].custom_exception_approved = 1
		with self.assertRaisesRegex(frappe.ValidationError, HR_ONLY):
			self.save_as(doc, EMPLOYEE_USER)  # nobody but an approver ticks it, switch or not
		# A tick stored while the line was not priced (fixture) never counts once the switch is on.
		frappe.db.set_value("Expense Claim Detail", doc.expenses[0].name, "custom_exception_approved", 1)
		self.switch(True)
		doc.reload()
		self.save_as(doc, EMPLOYEE_USER)
		row = doc.expenses[0]
		self.assertEqual((row.custom_exception_approved, row.custom_policy_amount), (0, 3500))
		self.assertEqual(row.sanctioned_amount, 3500)

	def test_one_photo_for_both_odometer_readings(self):
		doc = self.desk_claim(own_vehicle(custom_exception_reason="Photos to follow"))
		url = self.odometer_file(doc)
		doc.expenses[0].custom_odometer_start = url
		doc.expenses[0].custom_odometer_end = url
		self.save_as(doc, EMPLOYEE_USER)
		self.assertTrue(doc.expenses[0].custom_needs_exception)
		self.assertIn("odometer", doc.expenses[0].custom_policy_reasons)

	# -- decided claims ----------------------------------------------------------------------------

	def test_decided_claim_travel_approvers_may_change_sanction(self):
		# the Department Head holds the claim's current level (Task 4), so the HR Head is not its approver
		department = frappe.db.get_value("Employee", self.employee, "department")
		frappe.db.set_value("Department", department, "custom_hod", self.seed["hr_employee"])
		doc = self.desk_claim(hotel(custom_exception_reason="Client site"))
		self.assertEqual(doc.expense_approver, HR_USER)
		# fixture: decided in the Desk (draft, not yet submitted)
		frappe.db.set_value("Expense Claim", doc.name, "approval_status", "Approved")

		def change(user):
			current = frappe.get_doc("Expense Claim", doc.name)
			current.load_doc_before_save()
			current.expenses[0].sanctioned_amount = 3000
			current.total_sanctioned_amount = 3000
			frappe.set_user(user)
			try:
				approvers.guard_decided_claim_items(current)
			finally:
				frappe.set_user("Administrator")

		change(HR_HEAD)  # a legitimate approver of travel claims
		with self.assertRaisesRegex(frappe.ValidationError, FROZEN):
			change(OUTSIDER)
		self.switch(False)
		with self.assertRaisesRegex(frappe.ValidationError, FROZEN):
			change(HR_HEAD)

	# -- odometer photos ---------------------------------------------------------------------------

	def test_odometer_photos_keep_gps_and_are_not_receipts(self):
		raw = gps_jpeg()
		self.assertTrue(has_gps(raw))
		name, stored = receipt_utils.check_odometer_photo(raw, 1, "start")
		self.assertEqual((name, stored), ("odometer-1-start.jpg", raw))  # stored as taken
		self.assertFalse(has_gps(receipt_utils.normalise_receipt(raw, 1)[1]))  # receipts lose it
		with self.assertRaisesRegex(frappe.ValidationError, "not a JPG or PNG"):
			receipt_utils.check_odometer_photo(b"not an image", 1, "end")
		# a 48/50 MP full-resolution photo (a small file declaring a canvas past MAX_PIXELS): the message says
		# what is wrong, not "not a JPG or PNG" (TR-44); a receipt keeps its own message
		out = BytesIO()
		Image.new("1", (4001, 4000)).save(out, "PNG")
		with self.assertRaises(frappe.ValidationError) as ctx:
			receipt_utils.check_odometer_photo(out.getvalue(), 2, "end")
		self.assertEqual(
			str(ctx.exception),
			"Odometer photo (end) on line 2: The photo's resolution is too high (max 16 MP). "
			"Use the normal camera mode.",
		)
		with self.assertRaisesRegex(frappe.ValidationError, "Receipt 1 is not a JPG or PNG image."):
			receipt_utils.normalise_receipt(out.getvalue(), 1)

		doc = self.desk_claim(own_vehicle(custom_exception_reason="Photos to follow"))
		files = []
		try:
			frappe.set_user(EMPLOYEE_USER)
			url = receipt_utils.attach_odometer_photo(doc.name, name, stored)
			frappe.set_user("Administrator")
			files.append(frappe.get_doc("File", {"file_url": url}))
			self.assertEqual(files[0].file_name, "odometer-1-start.jpg")
			self.assertTrue(has_gps(files[0].get_content()))  # kept, whatever System Settings say
			# A photo the Desk stored under a receipt-like name is still an odometer photo.
			files.append(
				frappe.get_doc(
					{
						"doctype": "File",
						"file_name": "receipt-2.jpg",
						"attached_to_doctype": "Expense Claim",
						"attached_to_name": doc.name,
						"is_private": 1,
						"content": raw,
					}
				).insert(ignore_permissions=True)
			)
			self.assertEqual(len(receipt_utils.claim_receipts(doc.name)), 1)
			doc.expenses[0].custom_odometer_start = files[0].file_url
			doc.expenses[0].custom_odometer_end = files[1].file_url
			self.save_as(doc, EMPLOYEE_USER)
			self.assertEqual(receipt_utils.claim_receipts(doc.name), [])
		finally:
			for f in files:
				frappe.delete_doc("File", f.name, force=1, ignore_permissions=True)
		self.assertFalse(any(os.path.exists(f.get_full_path()) for f in files))
