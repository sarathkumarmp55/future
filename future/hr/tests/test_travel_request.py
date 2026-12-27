"""Travel Request flow (future.hr.travel.request, TR-27..TR-31): with the travel policy on a Travel Request
is pre-approved by the travel matrix's levels (Department Head, HR Head, + Finance Head when an advance is
asked: Builder check 4) through the approval chain, on the draft; the final approval submits it and creates
and submits its Employee Advance (draft and a note for Accounts when no advance account resolves); the
advance is at most the estimate; a rejection keeps the draft, marked rejected; any other submit is refused.
The `travel` approvals kind only shows with the switch on and to app builds that ask for it. Settlement
reminders and the "Outstanding Travel Advances" report. With the switch off, stock HRMS.

The seed gives fatma (employee, department Operations) and huda (HR User, here Operations' HOD: the
Department Head). Every test runs inside a savepoint that is rolled back (as test_travel_claim)."""

import json
import os
from contextlib import contextmanager
from unittest import mock

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, fmt_money, get_datetime, getdate, nowdate
from werkzeug.datastructures import Headers

from future.hr.tests import test_travel_claim as base
from future.hr.tests.test_travel_claim import HR_HEAD
from future.hr.tests.test_travel_routing import FINANCE, MGMT, _user
from future.hr.travel import defaults, request, routing, settlement
from future.hr.travel.policy import SETTINGS
from future.mobile.api.v1 import approvals, requests
from future.mobile.connect import chain
from future.mobile.kinds import KINDS
from future.mobile.tests.seed import (
	ADVANCE_ACCOUNT,
	COMPANY,
	EMPLOYEE_USER,
	HR_USER,
	MANAGER_USER,
	level_employee,
)

PURPOSE = "ZZ Travel Request Test"
HR_MANAGER = "travel.hrmanager@alnoor.test"
ADMIN = "route.admin@alnoor.test"
LEAD = "route.lead@alnoor.test"


@contextmanager
def app_asks_for(kinds: str | None):
	"""A request from an app build that sends `X-Future-Kinds: kinds` (none: a released build)."""
	headers = Headers({"X-Future-App": "connect"})
	if kinds is not None:
		headers["X-Future-Kinds"] = kinds
	req = frappe._dict(path="/api/method/x", headers=headers, method="GET")
	with mock.patch.object(frappe.local, "request", req, create=True):
		yield


class TestTravelRequest(IntegrationTestCase):
	switch = base.TestTravelClaim.switch

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = base.run()
		frappe.db.commit()
		cls.employee = cls.seed["employee"]

	def setUp(self):
		base.TestTravelClaim.setUp(self)
		_user(MGMT, "Mona")
		_user(FINANCE, "Faisal")
		_user(HR_MANAGER, "Hamid", ("Employee", "HR Manager"))
		for email, name in ((ADMIN, "Aisha"), (LEAD, "Lateef")):
			_user(email, name)
		frappe.db.set_single_value(SETTINGS, {"travel_management_user": MGMT, "travel_finance_head": FINANCE})
		self.department = frappe.db.get_value("Employee", self.employee, "department")
		frappe.db.set_value("Department", self.department, {"custom_hod": self.seed["hr_employee"]})
		if not frappe.db.exists("Purpose of Travel", PURPOSE):
			frappe.get_doc({"doctype": "Purpose of Travel", "purpose_of_travel": PURPOSE}).insert()
		frappe.clear_document_cache(SETTINGS, SETTINGS)

	def tearDown(self):
		base.TestTravelClaim.tearDown(self)
		for user in (MGMT, FINANCE, HR_MANAGER, ADMIN, LEAD):
			frappe.clear_cache(user=user)

	# -- helpers -----------------------------------------------------------------------------------

	def new_request(self, user=EMPLOYEE_USER, **values):
		"""A Travel Request fatma (by default) saves: Chennai to Bengaluru, two days from tomorrow."""
		start = get_datetime(f"{add_days(nowdate(), 1)} 09:00:00")
		frappe.set_user(user)
		try:
			return frappe.get_doc(
				{
					"doctype": "Travel Request",
					"travel_type": "Domestic",
					"purpose_of_travel": PURPOSE,
					"employee": self.employee,
					"company": COMPANY,
					"custom_from_city": "Chennai",
					"custom_to_city": "Bengaluru",
					"custom_distance_km": 330,
					"custom_trip_start": start,
					"custom_trip_end": get_datetime(f"{add_days(nowdate(), 2)} 18:00:00"),
					"custom_mode": "Rail",
					"custom_travel_class": "AC 3-Tier",
					"custom_purpose": "Client visit",
					"custom_estimated_cost": 10000,
					**values,
				}
			).insert(ignore_permissions=True)
		finally:
			frappe.set_user("Administrator")

	def act(self, user, name, decision="approve", reason=""):
		frappe.set_user(user)
		try:
			return approvals.act("travel", name, decision, reason=reason)
		finally:
			frappe.set_user("Administrator")

	def approve_all(self, name):
		for user, _label in chain.stored_levels(frappe.get_doc("Travel Request", name)):
			self.act(user, name)

	def row(self, name):
		values = frappe.db.get_value(
			"Travel Request",
			name,
			[
				chain.CURRENT_APPROVER_FIELD,
				chain.LEVEL_FIELD,
				chain.LEVELS_FIELD,
				chain.TRAIL_FIELD,
				chain.CLR_REJECTED_FIELD,
				request.STATUS_FIELD,
				request.ADVANCE_LINK_FIELD,
				"docstatus",
			],
			as_dict=True,
		)
		values.levels = [tuple(x) for x in json.loads(values.get(chain.LEVELS_FIELD) or "[]")]
		return values

	def advances(self, name):
		return frappe.get_all(
			"Employee Advance",
			filters={request.ADVANCE_BACK_LINK_FIELD: name},
			fields=["name", "docstatus", "advance_amount", "purpose", "employee", "advance_account", "owner"],
		)

	# -- routing (Builder check 4, TR-28) ----------------------------------------------------------

	def test_levels_department_head_hr_head_and_finance_for_an_advance(self):
		"""Inland Travel: Department Head, HR Head; an advance adds the Finance Head (Builder check 4)."""
		plain = self.new_request()
		self.assertEqual(routing.natures(plain), ["Inland Travel"])
		row = self.row(plain.name)
		self.assertEqual(row.levels, [(HR_USER, "Department Head"), (HR_HEAD, "HR Head")])
		self.assertEqual((row.custom_current_approver, row.custom_approval_level), (HR_USER, 1))
		self.assertEqual(row.get(request.STATUS_FIELD), "Pending")
		# the chain shares the request with its approver (with submit), who may read it
		self.assertTrue(frappe.has_permission("Travel Request", "read", doc=plain.name, user=HR_USER))

		advance = self.new_request(custom_advance_needed=1, custom_advance_amount=4000)
		self.assertEqual(routing.natures(advance), ["Inland Travel", "Travel Advance"])
		self.assertEqual(
			self.row(advance.name).levels,
			[(HR_USER, "Department Head"), (HR_HEAD, "HR Head"), (FINANCE, "Finance Head")],
		)

	def test_employee_chain_never_routes_a_travel_request(self):
		"""HR Admin / Team Lead chain data do not route a Travel Request, switch on or off."""
		frappe.db.set_value(
			"Employee",
			self.employee,
			{
				"custom_approval_level_1": level_employee(ADMIN),
				"custom_approval_level_2": level_employee(LEAD),
			},
		)
		on = self.row(self.new_request().name)
		self.assertEqual(on.levels[0], (HR_USER, "Department Head"))
		self.switch(False)
		off = self.row(self.new_request().name)
		self.assertEqual((off.custom_approval_level, off.custom_current_approver, off.levels), (0, None, []))

	def test_missing_level_noted_for_hr(self):
		frappe.db.set_value("Department", self.department, "custom_hod", None)
		doc = self.new_request()
		self.assertEqual(self.row(doc.name).levels, [(HR_HEAD, "HR Head")])
		notes = frappe.get_all(
			"Comment",
			filters={
				"reference_doctype": "Travel Request",
				"reference_name": doc.name,
				"comment_type": "Info",
			},
			pluck="content",
		)
		self.assertTrue(any("Department Head" in n for n in notes), notes)

	# -- switch off: stock HRMS ----------------------------------------------------------------------

	def test_switch_off_travel_request_is_stock(self):
		"""No chain, no levels, no checks (an advance above the estimate is not refused), any submit
		allowed, no Employee Advance, no status, no travel kind."""
		self.switch(False)
		doc = self.new_request(custom_advance_needed=1, custom_advance_amount=50000)
		row = self.row(doc.name)
		self.assertEqual((row.custom_approval_level, row.custom_current_approver, row.levels), (0, None, []))
		self.assertIsNone(row.get(request.STATUS_FIELD))
		doc.submit()  # Administrator, from the Desk: as stock HRMS
		self.assertEqual(self.row(doc.name).docstatus, 1)
		self.assertEqual(self.advances(doc.name), [])
		self.assertIsNone(self.row(doc.name).get(request.STATUS_FIELD))
		with self.assertRaises(frappe.ValidationError):
			chain.decide_from_desk("Travel Request", doc.name, "Approve")
		frappe.set_user(HR_USER)
		try:
			with app_asks_for("travel"):
				self.assertNotIn("travel", approvals.counts())
		finally:
			frappe.set_user("Administrator")

	# -- the advance (TR-29) -----------------------------------------------------------------------

	def test_advance_not_above_the_estimate(self):
		with self.assertRaises(frappe.ValidationError) as ctx:
			self.new_request(custom_advance_needed=1, custom_advance_amount=12000)
		message = str(ctx.exception)
		currency = frappe.get_cached_value("Company", COMPANY, "default_currency")
		self.assertIn(fmt_money(12000, 2, currency), message)
		self.assertIn(fmt_money(10000, 2, currency), message)
		with self.assertRaises(frappe.ValidationError):
			self.new_request(custom_advance_needed=1, custom_advance_amount=0)
		doc = self.new_request(custom_advance_amount=3000)  # an amount asks for an advance
		self.assertEqual(doc.custom_advance_needed, 1)

	def test_final_approval_submits_and_creates_the_advance(self):
		doc = self.new_request(custom_advance_needed=1, custom_advance_amount=4000)
		self.act(HR_USER, doc.name)
		row = self.row(doc.name)
		self.assertEqual(
			(row.docstatus, row.custom_current_approver, row.custom_approval_level), (0, HR_HEAD, 2)
		)
		self.assertEqual(self.advances(doc.name), [])
		self.act(HR_HEAD, doc.name)
		self.act(FINANCE, doc.name)  # Finance Head: no Accounts role, no Travel Request role permission

		row = self.row(doc.name)
		self.assertEqual((row.docstatus, row.get(request.STATUS_FIELD)), (1, "Approved"))
		self.assertEqual(
			[(t["level"], t["user"], t["decision"]) for t in json.loads(row.custom_approval_trail)],
			[(1, HR_USER, "Approve"), (2, HR_HEAD, "Approve"), (3, FINANCE, "Approve")],
		)
		(advance,) = self.advances(doc.name)
		self.assertEqual(
			(advance.docstatus, advance.advance_amount, advance.purpose, advance.employee),
			(1, 4000, f"Travel: {doc.name}", self.employee),
		)
		self.assertEqual(advance.advance_account, ADVANCE_ACCOUNT)
		self.assertEqual(row.get(request.ADVANCE_LINK_FIELD), advance.name)

		# idempotent: never two advances for one request
		request.create_advance(frappe.get_doc("Travel Request", doc.name))
		self.assertEqual(len(self.advances(doc.name)), 1)
		# the claim side: an approved (submitted) Travel Request
		from future.hr.travel import claim

		self.assertTrue(claim.approved_travel_request(doc.name, self.employee))

	def test_claim_reads_the_approved_requests_trip(self):
		"""The claim side (Task 3) reads this request's fields: a hotel the company booked is not claimable;
		mode Own Vehicle approves the trip's own-vehicle conveyance; only once approved."""
		from future.hr.tests.test_travel_claim import hotel
		from future.hr.travel import claim

		frappe.db.set_value("Employee", self.employee, "custom_regular_traveller", 0)
		doc = self.new_request(custom_company_booked_hotel=1, custom_mode="Own Vehicle")
		self.assertIsNone(claim.approved_travel_request(doc.name, self.employee))  # still a draft
		self.approve_all(doc.name)
		approved = claim.approved_travel_request(doc.name, self.employee)
		self.assertTrue(claim.booked_by_company(approved))
		self.assertEqual(approved.custom_mode, claim.OWN_VEHICLE_MODE)
		with self.assertRaises(frappe.ValidationError) as ctx:
			base.TestTravelClaim.desk_claim(self, hotel(custom_travel_request=doc.name))
		self.assertIn("company booked the hotel", str(ctx.exception))

	def test_no_advance_without_an_amount(self):
		doc = self.new_request()
		self.approve_all(doc.name)
		self.assertEqual(self.row(doc.name).docstatus, 1)
		self.assertEqual(self.advances(doc.name), [])
		self.assertIsNone(self.row(doc.name).get(request.ADVANCE_LINK_FIELD))

	def test_no_advance_account_leaves_a_draft_for_accounts(self):
		frappe.db.set_value("Company", COMPANY, "default_employee_advance_account", None)
		frappe.db.set_value("Employee", self.employee, "employee_advance_account", None)
		doc = self.new_request(custom_advance_needed=1, custom_advance_amount=4000)
		self.approve_all(doc.name)
		self.assertEqual(self.row(doc.name).docstatus, 1)  # the approval stands
		(advance,) = self.advances(doc.name)
		self.assertEqual(advance.docstatus, 0)
		self.assertEqual(self.row(doc.name).get(request.ADVANCE_LINK_FIELD), advance.name)
		notes = frappe.get_all(
			"Comment",
			filters={"reference_doctype": "Travel Request", "reference_name": doc.name},
			pluck="content",
		)
		self.assertTrue(any("Accounts" in n and advance.name in n for n in notes), notes)

	# -- deciding (TR-27) --------------------------------------------------------------------------

	def test_submit_outside_the_chain_refused(self):
		doc = self.new_request()
		self.act(HR_USER, doc.name)  # now at the last level (HR Head)
		doc = frappe.get_doc("Travel Request", doc.name)
		with self.assertRaises(frappe.ValidationError) as ctx:
			doc.submit()  # Administrator in the Desk, not the Approve button
		self.assertIn("Approve", str(ctx.exception))
		frappe.set_user(HR_HEAD)  # the current approver's own Desk submit too
		try:
			with self.assertRaises(frappe.ValidationError):
				frappe.get_doc("Travel Request", doc.name).submit()
		finally:
			frappe.set_user("Administrator")
		self.assertEqual(self.row(doc.name).docstatus, 0)
		# the Desk's Approve button decides it
		frappe.set_user(HR_HEAD)
		try:
			state = chain.decide_from_desk("Travel Request", doc.name, "Approve")
		finally:
			frappe.set_user("Administrator")
		self.assertFalse(state["open"])
		self.assertEqual(self.row(doc.name).docstatus, 1)

	def test_request_nobody_routes_is_hr_managers(self):
		"""Switch on, no level resolves (no HOD, no HR Head): the request stays outside the chain; only an
		HR Manager / System Manager (never the applicant) submits it, and the advance follows."""
		frappe.db.set_value("Department", self.department, "custom_hod", None)
		frappe.db.set_single_value(SETTINGS, "travel_hr_head", None)
		frappe.db.set_single_value(SETTINGS, "travel_finance_head", None)
		doc = self.new_request(custom_advance_amount=2000)
		self.assertEqual(self.row(doc.name).custom_approval_level, 0)
		frappe.set_user(EMPLOYEE_USER)
		try:
			own = frappe.get_doc("Travel Request", doc.name)
			own.flags.ignore_permissions = True  # past frappe's check: the policy's own refusal
			with self.assertRaises(frappe.ValidationError):
				own.submit()
		finally:
			frappe.set_user("Administrator")
		frappe.share.add_docshare(
			"Travel Request", doc.name, HR_MANAGER, write=1, submit=1, flags={"ignore_share_permission": True}
		)
		frappe.set_user(HR_MANAGER)
		try:
			frappe.get_doc("Travel Request", doc.name).submit()
		finally:
			frappe.set_user("Administrator")
		self.assertEqual(self.row(doc.name).docstatus, 1)
		self.assertEqual(len(self.advances(doc.name)), 1)

	def test_reject_keeps_the_draft_marked_rejected(self):
		doc = self.new_request(custom_advance_amount=2000)
		with self.assertRaises(frappe.ValidationError):
			self.act(HR_USER, doc.name, "reject")  # a reason is required
		self.act(HR_USER, doc.name, "reject", reason="Not this month")
		row = self.row(doc.name)
		self.assertEqual(
			(row.docstatus, row.custom_rejected, row.get(request.STATUS_FIELD)), (0, 1, "Rejected")
		)
		self.assertEqual(json.loads(row.custom_approval_trail)[-1]["decision"], "Reject")
		self.assertEqual(KINDS["travel"].status(KINDS["travel"].load(doc.name)), "Rejected")
		self.assertEqual(self.advances(doc.name), [])
		with self.assertRaises(frappe.ValidationError):
			frappe.get_doc("Travel Request", doc.name).submit()
		frappe.set_user(HR_USER)
		try:
			self.assertEqual(approvals.queue("travel"), [])
		finally:
			frappe.set_user("Administrator")

	def test_trip_and_amounts_locked_after_the_first_decision(self):
		doc = self.new_request(custom_advance_amount=2000)
		self.act(HR_USER, doc.name)
		doc = frappe.get_doc("Travel Request", doc.name)
		doc.custom_advance_amount = 9000
		doc.flags.ignore_permissions = True
		with self.assertRaises(frappe.ValidationError):
			base.TestTravelClaim.save_as(self, doc, EMPLOYEE_USER)
		doc.reload()
		doc.description = "Train tickets attached"  # anything else may still change
		doc.save(ignore_permissions=True)

	def test_server_fields_are_the_servers(self):
		doc = self.new_request(
			custom_current_approver=MANAGER_USER,
			**{request.STATUS_FIELD: "Approved", "custom_city_category": "C"},
		)
		row = self.row(doc.name)
		self.assertEqual(row.custom_current_approver, HR_USER)
		self.assertEqual(row.get(request.STATUS_FIELD), "Pending")
		self.assertEqual(frappe.db.get_value("Travel Request", doc.name, "custom_city_category"), "A")
		# another request's advance cannot be linked from the form
		other = self.new_request(custom_advance_amount=1000)
		self.approve_all(other.name)
		(advance,) = self.advances(other.name)
		doc = frappe.get_doc("Travel Request", doc.name)
		doc.set(request.ADVANCE_LINK_FIELD, advance.name)
		doc.set(request.STATUS_FIELD, "Approved")
		doc.save(ignore_permissions=True)
		row = self.row(doc.name)
		self.assertIsNone(row.get(request.ADVANCE_LINK_FIELD))
		self.assertEqual(row.get(request.STATUS_FIELD), "Pending")

	# -- the approvals kind (TR-31) ----------------------------------------------------------------

	def test_travel_kind_only_for_builds_that_ask(self):
		doc = self.new_request(custom_advance_amount=2000)
		frappe.set_user(HR_USER)
		try:
			with app_asks_for(None):  # Future Connect 1.0.5: the keys it has always had
				released = approvals.counts()
				self.assertNotIn("travel", released)
				self.assertNotIn("travel", approvals.dashboard()["pending"])
			with app_asks_for("travel"):
				self.assertEqual(approvals.counts()["travel"], 1)
				self.assertEqual({k: v for k, v in approvals.counts().items() if k != "travel"}, released)
			# asked by name, the kind answers any build
			self.assertEqual([r["name"] for r in approvals.queue("travel")], [doc.name])
		finally:
			frappe.set_user("Administrator")
		self.assertIn("travel", KINDS)

	def test_detail_for_the_approver(self):
		doc = self.new_request(
			custom_advance_needed=1, custom_advance_amount=4000, custom_company_booked_hotel=1
		)
		frappe.set_user(HR_USER)
		try:
			detail = approvals.get("travel", doc.name)
		finally:
			frappe.set_user("Administrator")
		self.assertEqual(
			(detail["from_city"], detail["to_city"], detail["city_category"], detail["mode"]),
			("Chennai", "Bengaluru", "A", "Rail"),
		)
		self.assertEqual(detail["travel_class"], "AC 3-Tier")
		self.assertEqual(detail["purpose"], "Client visit")
		self.assertEqual((detail["estimated_cost"], detail["advance_amount"]), (10000, 4000))
		self.assertTrue(detail["advance_needed"])
		self.assertTrue(detail["company_booked_hotel"])
		self.assertEqual(detail["trip_start"][:10], add_days(nowdate(), 1))
		self.assertEqual((detail["level"], detail["level_label"]), (1, "Department Head"))
		self.assertEqual(
			[(lv["level"], lv["label"]) for lv in detail["levels"]],
			[(1, "Department Head"), (2, "HR Head"), (3, "Finance Head")],
		)
		self.assertEqual(sorted(detail["actions"]), ["approve", "reject"])
		self.assertEqual(detail["status"], "Open")

		frappe.set_user(EMPLOYEE_USER)  # the applicant's own view: no decision, nothing to withdraw
		try:
			mine = requests.mine("travel")
			self.assertEqual(mine[0]["name"], doc.name)
			self.assertEqual(mine[0]["pending_with"]["label"], "Department Head")
			with self.assertRaises(frappe.PermissionError):
				approvals.act("travel", doc.name, "approve")
		finally:
			frappe.set_user("Administrator")

	# -- fix round 1 (TR-33) -------------------------------------------------------------------------

	def share_read(self, name, user):
		frappe.share.add_docshare(
			"Travel Request", name, user, read=1, flags={"ignore_share_permission": True}
		)

	def assert_untouched_stock(self, name):
		row = self.row(name)
		self.assertEqual((row.docstatus, row.custom_rejected), (0, 0))
		self.assertIsNone(row.get(request.STATUS_FIELD))
		self.assertEqual(self.advances(name), [])

	def test_switch_off_app_decision_refused(self):
		"""Switch off, a stock request (level 0): nobody decides it through the app or request.decide, HR
		included, approve or reject; nothing is written, no advance."""
		self.switch(False)
		doc = self.new_request(custom_estimated_cost=1000, custom_advance_amount=50000)
		for user in (HR_USER, HR_MANAGER):
			self.share_read(doc.name, user)
			for decision, reason in (("approve", ""), ("reject", "No")):
				with self.assertRaises(frappe.PermissionError):
					self.act(user, doc.name, decision, reason=reason)
			frappe.set_user(user)
			try:
				with self.assertRaises(frappe.PermissionError):
					request.decide(doc.name, "approve")
			finally:
				frappe.set_user("Administrator")
		self.assert_untouched_stock(doc.name)

	def test_level0_hr_user_app_decision_refused(self):
		"""Switch on, nobody routes the request: a plain HR User (read, no HR Manager) may not decide it; an
		HR Manager may."""
		frappe.db.set_value("Department", self.department, "custom_hod", None)
		frappe.db.set_single_value(SETTINGS, {"travel_hr_head": None, "travel_finance_head": None})
		doc = self.new_request(custom_advance_amount=2000)
		self.assertEqual(self.row(doc.name).custom_approval_level, 0)
		self.share_read(doc.name, HR_USER)
		for decision, reason in (("approve", ""), ("reject", "No")):
			with self.assertRaises(frappe.PermissionError):
				self.act(HR_USER, doc.name, decision, reason=reason)
		row = self.row(doc.name)
		self.assertEqual((row.docstatus, row.custom_rejected), (0, 0))
		self.share_read(doc.name, HR_MANAGER)
		self.act(HR_MANAGER, doc.name)
		self.assertEqual(self.row(doc.name).docstatus, 1)
		self.assertEqual(len(self.advances(doc.name)), 1)

	def test_stock_submit_switch_off_creates_no_advance(self):
		self.switch(False)
		doc = self.new_request(custom_estimated_cost=1000, custom_advance_amount=50000)
		doc.submit()
		request.on_submit(doc)  # even called again: a stock submit is not an approval of the policy
		self.assertEqual(self.advances(doc.name), [])
		self.assertIsNone(self.row(doc.name).get(request.ADVANCE_LINK_FIELD))

	def test_routed_request_keeps_checks_after_switch_off(self):
		decided = self.new_request(custom_advance_amount=2000)
		self.act(HR_USER, decided.name)
		undecided = self.new_request(custom_advance_amount=2000)
		self.switch(False)
		doc = frappe.get_doc("Travel Request", decided.name)
		doc.custom_advance_amount = 3000
		with self.assertRaises(frappe.ValidationError):
			doc.save(ignore_permissions=True)  # locked after the first decision
		doc = frappe.get_doc("Travel Request", undecided.name)
		doc.custom_advance_amount = 20000
		with self.assertRaises(frappe.ValidationError):
			doc.save(ignore_permissions=True)  # still at most the estimate
		frappe.set_user(HR_USER)  # still decided through its levels, and its advance follows
		try:
			approvals.act("travel", undecided.name, "approve")
		finally:
			frappe.set_user("Administrator")
		self.act(HR_HEAD, undecided.name)
		self.act(FINANCE, undecided.name)
		self.assertEqual(self.row(undecided.name).docstatus, 1)
		self.assertEqual(len(self.advances(undecided.name)), 1)

	def test_failed_advance_insert_keeps_the_approval(self):
		doc = self.new_request(custom_advance_amount=2000)
		real = request.frappe.get_doc

		def failing(*args, **kwargs):
			made = real(*args, **kwargs)
			if isinstance(made, frappe.model.document.Document) and made.doctype == "Employee Advance":
				made.validate = lambda: frappe.throw("Employee is inactive.")
			return made

		with mock.patch.object(request.frappe, "get_doc", failing):
			self.approve_all(doc.name)
		self.assertEqual(self.row(doc.name).docstatus, 1)
		self.assertEqual(self.advances(doc.name), [])
		notes = frappe.get_all(
			"Comment",
			filters={"reference_doctype": "Travel Request", "reference_name": doc.name},
			pluck="content",
		)
		self.assertTrue(any("could not be created" in n and "Accounts" in n for n in notes), notes)

	def test_released_builds_see_no_travel_in_dashboard_or_notifications(self):
		from future.mobile.notifications import render

		doc = self.new_request()
		frappe.set_user(HR_USER)
		try:
			with app_asks_for(None):
				before = approvals.dashboard()
		finally:
			frappe.set_user("Administrator")
		self.act(HR_USER, doc.name)
		frappe.set_user(HR_USER)
		try:
			with app_asks_for(None):
				released = approvals.dashboard()
			with app_asks_for("travel"):
				newer = approvals.dashboard()
		finally:
			frappe.set_user("Administrator")
		self.assertEqual(released["approved"], before["approved"])  # as before Task 5
		self.assertEqual(newer["approved"], before["approved"] + 1)

		row = {"reference_document_type": "Travel Request", "message": "x", "hr_api_event": "request_new"}
		with app_asks_for(None):
			self.assertEqual(render.event_and_kind(row), ("other", None))
		self.assertEqual(render.event_and_kind(row), ("other", None))  # no request: a push job
		with app_asks_for("travel"):
			self.assertEqual(render.event_and_kind(row), ("other", "travel"))

	# -- final fix wave (TR-48) ----------------------------------------------------------------------

	def employee_advance(self, user=EMPLOYEE_USER, employee=None, **values):
		"""An Employee Advance `user` saves (fatma's own by default), with frappe's permission check skipped:
		what is tested is the travel guard (an employee holds create / write on Employee Advance)."""
		frappe.set_user(user)
		try:
			doc = frappe.get_doc(
				{
					"doctype": "Employee Advance",
					"employee": employee or self.employee,
					"company": COMPANY,
					"posting_date": nowdate(),
					"purpose": "Trip money",
					"advance_amount": 1000,
					"currency": frappe.get_cached_value("Company", COMPANY, "default_currency"),
					**values,
				}
			)
			doc.flags.ignore_permissions = True
			return doc.insert()
		finally:
			frappe.set_user("Administrator")

	def test_employee_made_advance_not_adopted(self):
		"""An advance fatma raised and pointed at her request (as before the guard existed) is never taken as
		the request's advance: the approval creates its own, at the approved amount."""
		doc = self.new_request(custom_advance_amount=4000)
		planted = self.employee_advance(advance_amount=99999)
		frappe.db.set_value("Employee Advance", planted.name, request.ADVANCE_BACK_LINK_FIELD, doc.name)
		self.approve_all(doc.name)
		link = self.row(doc.name).get(request.ADVANCE_LINK_FIELD)
		self.assertNotEqual(link, planted.name)
		self.assertEqual(
			frappe.db.get_value("Employee Advance", link, ["advance_amount", "docstatus"]), (4000, 1)
		)

	def test_employee_cannot_link_advance(self):
		doc = self.new_request(custom_advance_amount=4000)
		self.approve_all(doc.name)
		with self.assertRaises(frappe.PermissionError):
			self.employee_advance(advance_amount=1000, **{request.ADVANCE_BACK_LINK_FIELD: doc.name})
		own = self.employee_advance()
		own.set(request.ADVANCE_BACK_LINK_FIELD, doc.name)
		own.flags.ignore_permissions = True
		frappe.set_user(EMPLOYEE_USER)
		try:
			with self.assertRaises(frappe.PermissionError):
				own.save()
		finally:
			frappe.set_user("Administrator")

	def test_employee_cannot_raise_linked_draft_amount(self):
		frappe.db.set_value("Company", COMPANY, "default_employee_advance_account", None)
		frappe.db.set_value("Employee", self.employee, "employee_advance_account", None)
		doc = self.new_request(custom_advance_amount=4000)
		self.approve_all(doc.name)
		(draft,) = self.advances(doc.name)
		self.assertEqual(draft.docstatus, 0)
		advance = frappe.get_doc("Employee Advance", draft.name)
		advance.advance_amount = 40000
		advance.flags.ignore_permissions = True
		frappe.set_user(EMPLOYEE_USER)
		try:
			with self.assertRaises(frappe.PermissionError):
				advance.save()
		finally:
			frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("Employee Advance", draft.name, "advance_amount"), 4000)

	def test_hr_can_link_within_limit(self):
		approved = self.new_request(custom_advance_amount=4000)
		self.approve_all(approved.name)
		link = {request.ADVANCE_BACK_LINK_FIELD: approved.name}
		ok = self.employee_advance(HR_MANAGER, advance_amount=3000, **link)
		self.assertEqual(ok.get(request.ADVANCE_BACK_LINK_FIELD), approved.name)
		with self.assertRaisesRegex(frappe.ValidationError, "more than the advance approved"):
			self.employee_advance(HR_MANAGER, advance_amount=5000, **link)
		draft = self.new_request(custom_advance_amount=4000)
		with self.assertRaisesRegex(frappe.ValidationError, "not approved"):
			self.employee_advance(HR_MANAGER, **{request.ADVANCE_BACK_LINK_FIELD: draft.name})
		other = self.seed["hr_employee"]
		with self.assertRaisesRegex(frappe.ValidationError, "another employee"):
			self.employee_advance(HR_MANAGER, employee=other, **link)
		# HR may change a linked advance's amount, within the request's
		ok.advance_amount = 3500
		frappe.set_user(HR_MANAGER)
		try:
			ok.flags.ignore_permissions = True
			ok.save()
		finally:
			frappe.set_user("Administrator")

	def test_amended_request_keeps_the_open_advance(self):
		doc = self.new_request(custom_advance_amount=4000)
		self.approve_all(doc.name)
		(first,) = self.advances(doc.name)
		old = frappe.get_doc("Travel Request", doc.name)
		old.flags.ignore_links = True  # the submitted advance links to it: Accounts keep it open
		old.cancel()
		amended = frappe.copy_doc(old, ignore_no_copy=False)  # as the desk's Amend copies
		amended.amended_from = old.name
		amended.docstatus = 0
		frappe.set_user(EMPLOYEE_USER)
		try:
			amended.insert(ignore_permissions=True)
		finally:
			frappe.set_user("Administrator")
		self.approve_all(amended.name)
		self.assertEqual(self.row(amended.name).docstatus, 1)
		self.assertEqual(self.advances(amended.name), [first])  # the same advance, now this request's
		self.assertEqual(
			frappe.get_all(
				"Employee Advance", {"employee": self.employee, "docstatus": 1}, pluck="name"
			).count(first.name),
			1,
		)
		self.assertEqual(self.row(amended.name).get(request.ADVANCE_LINK_FIELD), first.name)
		notes = frappe.get_all(
			"Comment",
			filters={"reference_doctype": "Travel Request", "reference_name": amended.name},
			pluck="content",
		)
		self.assertTrue(any("Accounts" in n and first.name in n for n in notes), notes)

	def test_international_request_adds_management(self):
		doc = self.new_request(travel_type="International", custom_advance_amount=4000)
		self.assertEqual(
			self.row(doc.name).levels,
			[
				(HR_USER, "Department Head"),
				(HR_HEAD, "HR Head"),
				(FINANCE, "Finance Head"),
				(MGMT, "Management"),
			],
		)
		domestic = self.new_request()
		self.assertEqual(self.row(domestic.name).levels, [(HR_USER, "Department Head"), (HR_HEAD, "HR Head")])

	def test_routed_requests_stay_in_the_queue_after_switch_off(self):
		doc = self.new_request()
		self.switch(False)
		frappe.set_user(HR_USER)
		try:
			self.assertEqual([r["name"] for r in approvals.queue("travel")], [doc.name])
			self.assertEqual(KINDS["travel"].count(HR_USER), 1)
			with app_asks_for("travel"):
				self.assertEqual(approvals.counts()["travel"], 1)
		finally:
			frappe.set_user("Administrator")
		self.switch(False)
		self.new_request()  # a stock request: never in a queue
		self.assertEqual(KINDS["travel"].count(HR_USER), 1)

	def test_cancelled_request_advance_not_reminded_or_listed(self):
		from future.future.report.outstanding_travel_advances import outstanding_travel_advances as report

		name, _advance = self.approved_with_advance(30)
		self.assertIn(name, [r.travel_request for r in settlement.outstanding()])
		old = frappe.get_doc("Travel Request", name)
		old.flags.ignore_links = True
		old.cancel()
		self.assertNotIn(name, [r.travel_request for r in settlement.outstanding()])
		self.assertEqual(settlement.remind()["reminded"], 0)
		self.assertNotIn(name, [r.get("travel_request") for r in report.execute({})[1]])

	# -- settlement (TR-30) ------------------------------------------------------------------------

	def approved_with_advance(self, trip_end_days_ago: int, amount=4000, paid=True):
		"""An approved request whose trip ended `trip_end_days_ago` days ago, its advance paid."""
		end = get_datetime(f"{add_days(nowdate(), -trip_end_days_ago)} 18:00:00")
		doc = self.new_request(
			custom_advance_amount=amount,
			custom_trip_start=get_datetime(f"{add_days(nowdate(), -trip_end_days_ago - 1)} 09:00:00"),
			custom_trip_end=end,
		)
		self.approve_all(doc.name)
		(advance,) = self.advances(doc.name)
		if paid:
			frappe.db.set_value("Employee Advance", advance.name, "paid_amount", amount)
		return doc.name, advance.name

	def reminders(self):
		return frappe.get_all(
			"PWA Notification",
			filters={"to_user": EMPLOYEE_USER, "message": ("like", f"{settlement.REMINDER_PREFIX}%")},
			fields=["message", "reference_document_name"],
		)

	def test_settlement_reminder_once_a_day_per_employee(self):
		self.approved_with_advance(30)
		self.approved_with_advance(25)
		self.approved_with_advance(0)  # trip ended today: not due
		before = len(self.reminders())
		result = settlement.remind()
		self.assertEqual(result["reminded"], 1)
		reminders = self.reminders()
		self.assertEqual(len(reminders), before + 1)
		self.assertIn("2", reminders[-1].message)
		self.assertEqual(settlement.remind()["reminded"], 0)  # once a day
		self.assertEqual(len(self.reminders()), before + 1)

	def test_settled_unpaid_or_switched_off_advances_not_reminded(self):
		_name, advance = self.approved_with_advance(30)
		frappe.db.set_value("Employee Advance", advance, "claimed_amount", 4000)  # fully claimed
		self.approved_with_advance(30, paid=False)  # never paid out: nothing to settle
		self.assertEqual(settlement.remind()["reminded"], 0)
		self.approved_with_advance(30)
		self.switch(False)
		self.assertEqual(settlement.remind()["reminded"], 0)

	def test_working_days_skip_holidays_or_weekends(self):
		with mock.patch.object(settlement, "get_holiday_list_for_employee", return_value=None):
			# Friday 2026-12-04 -> Monday 2026-12-07: Saturday and Sunday are off
			self.assertEqual(
				settlement.working_days_after(self.employee, getdate("2026-12-04"), getdate("2026-12-07")), 1
			)
		self.assertEqual(settlement.settlement_days(), 7)

	def test_outstanding_travel_advances_report(self):
		from future.future.report.outstanding_travel_advances import outstanding_travel_advances as report

		name, advance = self.approved_with_advance(30)
		frappe.db.set_value("Employee Advance", advance, {"claimed_amount": 1000, "return_amount": 500})
		columns, data = report.execute({})[:2]
		keys = [c["fieldname"] for c in columns]
		for key in (
			"employee",
			"travel_request",
			"trip_end",
			"advance_amount",
			"claimed_amount",
			"return_amount",
			"pending_amount",
			"days_overdue",
		):
			self.assertIn(key, keys)
		row = next(r for r in data if r.get("travel_request") == name)
		total = data[-1]
		self.assertEqual(total["employee_name"], "Total")
		self.assertEqual(total["pending_amount"], sum(r["pending_amount"] for r in data[:-1]))
		self.assertNotIn("days_overdue", total)  # day counts are not summed
		self.assertEqual((row["advance_amount"], row["pending_amount"]), (4000, 2500))
		self.assertGreater(row["days_overdue"], 0)
		path = os.path.join(os.path.dirname(report.__file__), "outstanding_travel_advances.json")
		with open(path) as f:
			meta = json.load(f)
		self.assertEqual(meta["module"], "Future")
		self.assertEqual({r["role"] for r in meta["roles"]}, {"HR Manager", "HR User", "Accounts User"})

	def test_settlement_days_seeded_by_apply_travel_defaults(self):
		frappe.db.delete("Singles", {"doctype": SETTINGS, "field": settlement.DAYS_FIELD})
		result = defaults.apply_travel_defaults(dry_run=0)
		self.assertEqual(frappe.db.get_single_value(SETTINGS, settlement.DAYS_FIELD), 7)
		self.assertIn(settlement.DAYS_FIELD, {c["field"] for c in result["changes"]})

	def test_hooks_registered(self):
		hooks = frappe.get_hooks("doc_events")["Travel Request"]
		self.assertIn(chain.__name__ + ".start", hooks["before_validate"])
		self.assertIn(chain.__name__ + ".validate", hooks["validate"])
		self.assertIn(chain.__name__ + ".finish_reroute", hooks["on_update"])
		self.assertIn(routing.__name__ + ".note_missing_levels", hooks["on_update"])
		self.assertIn(settlement.__name__ + ".remind", frappe.get_hooks("scheduler_events")["daily"])
		self.assertIn("Travel Request", chain.APPROVER_FIELDS)
