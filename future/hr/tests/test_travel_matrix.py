"""Travel policy end to end (TR-46): every nature of expense through the approval matrix with a real user in
every role, and who may see and decide each request at each level.

Roles (each a separate user): fatma the employee (applicant), salim her Reporting Manager, Dana the
department's Head (HOD, an employee with a login), the HR Head and the Finance Head of Future HR Settings,
Dev the department's Director (Management), Mona the settings' Management user (the fallback when a
department has no Director), an HR Manager deciding on a level's behalf, huda a plain HR User, and a
colleague who is none of these.

For each nature (Local Conveyance within the limits, Inland Travel with an approved trip, a Travel Advance
on a Travel Request, a Policy Exception, an Upgrade, a line from a released app) the tests assert the
stored level list, that only the current level's approver has it in their queue and may act (an HR Manager
on its behalf when they may read it), that the applicant, the plain HR User and the colleague may not, the
final sanctioned amounts and the advance; and that with the switch off it all routes as today.

Fixtures are test_travel_claim's, test_travel_routing's, test_travel_request's and test_connect_travel's
(imported, not copied). Every test runs inside a savepoint that is rolled back."""

import json

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import now_datetime

from future.hr.tests import test_travel_claim as base
from future.hr.tests import test_travel_request as trips_base
from future.hr.tests.test_travel_claim import HOTEL, HR_HEAD, INLAND, hotel, own_vehicle
from future.hr.tests.test_travel_request import HR_MANAGER, PURPOSE
from future.hr.tests.test_travel_routing import FINANCE, MGMT, _user
from future.hr.travel import request, routing
from future.hr.travel.policy import CLAIM_TYPES, SETTINGS, TOP
from future.mobile.api.v1 import approvals
from future.mobile.connect import chain
from future.mobile.tests import seed
from future.mobile.tests.seed import EMPLOYEE_USER, HR_USER, MANAGER_USER
from future.mobile.tests.test_connect_travel import released_item

DH = "travel.dh@alnoor.test"
DIRECTOR = "travel.director@alnoor.test"
COLLEAGUE = "travel.colleague@alnoor.test"
FARE = CLAIM_TYPES["Fare"]
FOOD = "Food"
EVERYONE = (
	EMPLOYEE_USER,
	MANAGER_USER,
	DH,
	HR_HEAD,
	FINANCE,
	DIRECTOR,
	MGMT,
	HR_MANAGER,
	HR_USER,
	COLLEAGUE,
)
KIND = {"Expense Claim": "expense", "Travel Request": "travel"}
APPROVER = {"Expense Claim": "expense_approver", "Travel Request": chain.CURRENT_APPROVER_FIELD}


def fare(travel_class="Business", amount=12000, **extra) -> dict:
	"""An Air fare line: Middle Management is entitled to Economy only."""
	return {
		"expense_type": FARE,
		"amount": amount,
		"custom_fare_mode": "Air",
		"custom_fare_class": travel_class,
		"custom_distance_km": INLAND,
		**extra,
	}


class TestTravelMatrix(IntegrationTestCase):
	desk_claim = base.TestTravelClaim.desk_claim
	app_claim = base.TestTravelClaim.app_claim
	switch = base.TestTravelClaim.switch
	new_request = trips_base.TestTravelRequest.new_request
	advances = trips_base.TestTravelRequest.advances

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = base.run()
		frappe.db.commit()
		cls.employee = cls.seed["employee"]

	def setUp(self):
		base.TestTravelClaim.setUp(self)  # savepoint, Apply Travel Defaults, switch on, HR Head, Middle grade
		# The final approver of a claim submits it with their own permissions: Expense Approver (TR-23).
		_user(DIRECTOR, "Dev", ("Employee", "Expense Approver"))
		_user(MGMT, "Mona", ("Employee", "Expense Approver"))
		_user(FINANCE, "Faisal")
		_user(HR_MANAGER, "Hamid", ("Employee", "HR Manager"))
		_user(COLLEAGUE, "Colin")
		_user(DH, "Dana", ("Employee", "Expense Approver"))
		self.department = frappe.db.get_value("Employee", self.employee, "department")
		head = seed._employee("Dana", "Head", "Female", DH, "Operations Manager", now_datetime().year)
		# like the seed's HR user: Dana's own Employee does not restrict what she sees
		frappe.db.set_value("Employee", head, "create_user_permission", 0)
		frappe.db.delete("User Permission", {"user": DH, "allow": "Employee"})
		frappe.db.set_value("Department", self.department, {"custom_hod": head, "custom_director": DIRECTOR})
		frappe.db.set_single_value(SETTINGS, {"travel_management_user": MGMT, "travel_finance_head": FINANCE})
		if not frappe.db.exists("Purpose of Travel", PURPOSE):
			frappe.get_doc({"doctype": "Purpose of Travel", "purpose_of_travel": PURPOSE}).insert()
		frappe.clear_document_cache(SETTINGS, SETTINGS)

	def tearDown(self):
		base.TestTravelClaim.tearDown(self)
		for user in EVERYONE:
			frappe.clear_cache(user=user)

	# -- helpers -----------------------------------------------------------------------------------

	def as_user(self, user, fn, *args, **kwargs):
		frappe.set_user(user)
		try:
			return fn(*args, **kwargs)
		finally:
			frappe.set_user("Administrator")

	def levels(self, doctype, name) -> list[tuple[str, str]]:
		return [tuple(x) for x in json.loads(frappe.db.get_value(doctype, name, chain.LEVELS_FIELD) or "[]")]

	def queue(self, user, kind) -> list[str]:
		return [r["name"] for r in self.as_user(user, approvals.queue, kind)]

	def act(self, user, doctype, name, decision="approve", reason=""):
		return self.as_user(user, approvals.act, KIND[doctype], name, decision, reason=reason)

	def assert_turn(self, doctype, name, current, on_behalf=(HR_MANAGER,)):
		"""Only `current` has the request in their queue; `current` and `on_behalf` may act, nobody else."""
		doc = frappe.get_doc(doctype, name)
		self.assertEqual(doc.get(APPROVER[doctype]), current)
		for user in EVERYONE:
			with self.subTest(doctype=doctype, level=doc.get(chain.LEVEL_FIELD), user=user):
				self.assertEqual(name in self.queue(user, KIND[doctype]), user == current)
				self.assertEqual(chain.can_act(user, doc, doctype), user == current or user in on_behalf)

	def assert_refused(self, doctype, name, *users):
		"""Each of `users` is refused, and the request stays at its level."""
		level = frappe.db.get_value(doctype, name, chain.LEVEL_FIELD)
		for user in users:
			with self.subTest(refused=user), self.assertRaises(frappe.PermissionError):
				self.act(user, doctype, name)
		self.assertEqual(frappe.db.get_value(doctype, name, chain.LEVEL_FIELD), level)

	def walk(self, doctype, name, deciders):
		"""Each level in turn: checked (assert_turn), then approved by its decider (default its approver)."""
		levels = self.levels(doctype, name)
		self.assertEqual(len(deciders), len(levels))
		for (user, _label), decider in zip(levels, deciders, strict=True):
			self.assert_turn(doctype, name, user)
			self.act(decider or user, doctype, name)

	def trail(self, doctype, name) -> list[tuple[int, str]]:
		raw = frappe.db.get_value(doctype, name, chain.TRAIL_FIELD)
		return [(t["level"], t["user"]) for t in json.loads(raw or "[]")]

	def lines(self, name) -> list[tuple]:
		doc = frappe.get_doc("Expense Claim", name)
		return [
			(
				r.sanctioned_amount,
				r.custom_needs_exception,
				r.custom_exception_approved,
				r.custom_legacy_travel,
			)
			for r in doc.expenses
		]

	# -- Local Conveyance within the limits ---------------------------------------------------------------

	def test_local_conveyance_within_limits(self):
		"""An own-vehicle line within the limits: "Reporting Manager / Department Head" is salim, the
		employee's Reporting Manager; he alone approves, and the line is sanctioned as claimed."""
		frappe.db.set_value("Employee", self.employee, "grade", TOP)  # ₹7 a km, no odometer photos
		doc = self.desk_claim(own_vehicle(km=40, amount=280))
		self.assertEqual(routing.natures(doc), ["Local Conveyance"])
		self.assertEqual(self.levels("Expense Claim", doc.name), [(MANAGER_USER, "Reporting Manager")])
		self.assert_refused("Expense Claim", doc.name, EMPLOYEE_USER, HR_USER, COLLEAGUE, DH, HR_HEAD)
		self.walk("Expense Claim", doc.name, [None])
		self.assertEqual(frappe.db.get_value("Expense Claim", doc.name, "docstatus"), 1)
		self.assertEqual(self.lines(doc.name), [(280, 0, 0, 0)])

		# no Reporting Manager: the Department Head takes the level
		frappe.db.set_value("Employee", self.employee, "reports_to", None)
		other = self.desk_claim(own_vehicle(km=40, amount=280))
		self.assertEqual(self.levels("Expense Claim", other.name), [(DH, "Department Head")])

	# -- Inland Travel with an approved trip ------------------------------------------------------------

	def test_inland_travel_with_approved_trip(self):
		"""The trip is approved first (Department Head, HR Head); a hotel within the limit linked to it is
		approved by the same two levels and sanctioned as claimed. Without the trip it needs an exception."""
		frappe.db.set_value("Employee", self.employee, "custom_regular_traveller", 0)
		trip = self.new_request()
		self.assertEqual(routing.natures(trip), ["Inland Travel"])
		self.assertEqual(
			self.levels("Travel Request", trip.name), [(DH, "Department Head"), (HR_HEAD, "HR Head")]
		)
		# HR Manager has no read on Travel Request on this site (the audit names it): not on its behalf
		self.assertFalse(frappe.has_permission("Travel Request", "read", doc=trip.name, user=HR_MANAGER))
		self.assert_refused("Travel Request", trip.name, EMPLOYEE_USER, HR_USER, COLLEAGUE, HR_MANAGER)
		for user, _label in self.levels("Travel Request", trip.name):
			self.assert_turn("Travel Request", trip.name, user, on_behalf=())
			self.act(user, "Travel Request", trip.name)
		self.assertEqual(frappe.db.get_value("Travel Request", trip.name, "docstatus"), 1)
		self.assertEqual(frappe.db.get_value("Travel Request", trip.name, request.STATUS_FIELD), "Approved")
		self.assertEqual(self.advances(trip.name), [])  # no advance asked

		with self.assertRaisesRegex(frappe.ValidationError, "exception reason"):
			self.desk_claim(hotel(amount=3000))  # no trip: an inland line needs an approved request
		doc = self.desk_claim(hotel(amount=3000, custom_travel_request=trip.name))
		self.assertEqual(routing.natures(doc), ["Inland Travel"])
		self.assertEqual(
			self.levels("Expense Claim", doc.name), [(DH, "Department Head"), (HR_HEAD, "HR Head")]
		)
		self.assert_refused("Expense Claim", doc.name, EMPLOYEE_USER, HR_USER, COLLEAGUE, MANAGER_USER)
		self.walk("Expense Claim", doc.name, [None, None])
		self.assertEqual(self.trail("Expense Claim", doc.name), [(1, DH), (2, HR_HEAD)])
		self.assertEqual(frappe.db.get_value("Expense Claim", doc.name, "docstatus"), 1)
		self.assertEqual(self.lines(doc.name), [(3000, 0, 0, 0)])

	# -- Travel Advance on a Travel Request -------------------------------------------------------------

	def test_travel_advance_on_a_travel_request(self):
		"""An advance adds the Finance Head; the HR Manager decides on a level's behalf once they may read
		Travel Requests; the final approval submits the request and creates the submitted advance."""
		trip = self.new_request(custom_advance_needed=1, custom_advance_amount=4000)
		self.assertEqual(routing.natures(trip), ["Inland Travel", "Travel Advance"])
		self.assertEqual(
			self.levels("Travel Request", trip.name),
			[(DH, "Department Head"), (HR_HEAD, "HR Head"), (FINANCE, "Finance Head")],
		)
		self.assert_turn("Travel Request", trip.name, DH, on_behalf=())
		self.act(DH, "Travel Request", trip.name)
		self.assert_turn("Travel Request", trip.name, HR_HEAD, on_behalf=())
		self.act(HR_HEAD, "Travel Request", trip.name)
		self.assert_turn("Travel Request", trip.name, FINANCE, on_behalf=())
		self.assertEqual(self.advances(trip.name), [])  # nothing before the final approval

		# with read on the request (what the audit asks HR to give), the HR Manager decides on its behalf
		frappe.share.add_docshare(
			"Travel Request", trip.name, HR_MANAGER, read=1, flags={"ignore_share_permission": True}
		)
		self.assert_turn("Travel Request", trip.name, FINANCE)
		self.assert_refused("Travel Request", trip.name, EMPLOYEE_USER, HR_USER, COLLEAGUE, DH)
		self.act(HR_MANAGER, "Travel Request", trip.name)

		self.assertEqual(self.trail("Travel Request", trip.name), [(1, DH), (2, HR_HEAD), (3, HR_MANAGER)])
		self.assertEqual(frappe.db.get_value("Travel Request", trip.name, "docstatus"), 1)
		(advance,) = self.advances(trip.name)
		self.assertEqual((advance.docstatus, advance.advance_amount), (1, 4000))
		self.assertEqual(
			frappe.db.get_value("Travel Request", trip.name, request.ADVANCE_LINK_FIELD), advance.name
		)
		self.assertNotIn(trip.name, self.queue(FINANCE, "travel"))

	def test_finance_head_gives_the_final_approval(self):
		"""The matrix variant where the Finance Head holds Expense Approver: Faisal's own final approval submits
		the request and creates the submitted advance (no HR Manager on his behalf)."""
		frappe.get_doc("User", FINANCE).add_roles("Expense Approver")
		frappe.clear_cache(user=FINANCE)
		trip = self.new_request(custom_advance_needed=1, custom_advance_amount=4000)
		self.act(DH, "Travel Request", trip.name)
		self.act(HR_HEAD, "Travel Request", trip.name)
		self.assert_turn("Travel Request", trip.name, FINANCE, on_behalf=())
		self.assertIn(trip.name, self.queue(FINANCE, "travel"))
		self.act(FINANCE, "Travel Request", trip.name)

		self.assertEqual(self.trail("Travel Request", trip.name), [(1, DH), (2, HR_HEAD), (3, FINANCE)])
		self.assertEqual(frappe.db.get_value("Travel Request", trip.name, "docstatus"), 1)
		(advance,) = self.advances(trip.name)
		self.assertEqual((advance.docstatus, advance.advance_amount), (1, 4000))
		self.assertNotIn(trip.name, self.queue(FINANCE, "travel"))

	# -- Policy Exception -------------------------------------------------------------------------------

	def test_policy_exception(self):
		"""A hotel above its limit (with a non-travel line): Department Head, HR Head, then Management, the
			department's Director. Below the last level the hotel stays at the policy amount; the Director's
			final approval approves the exception and sanctions it as claimed; the Food line is sanctioned in full
		as today."""
		doc = self.desk_claim(
			{"expense_type": FOOD, "amount": 40}, hotel(amount=5000, custom_exception_reason="Conference")
		)
		self.assertEqual(
			routing.natures(doc), ["Inland Travel", "Policy Exception", "Upgrade"]
		)  # a hotel above its limit is an Upgrade too, within the exception's levels
		self.assertEqual(
			self.levels("Expense Claim", doc.name),
			[(DH, "Department Head"), (HR_HEAD, "HR Head"), (DIRECTOR, "Management")],
		)
		# the Desk leaves a non-travel line's sanction to the approver (HRMS); the hotel is capped
		self.assertEqual(self.lines(doc.name), [(0, 0, 0, 0), (3500, 1, 0, 0)])
		self.assert_refused("Expense Claim", doc.name, EMPLOYEE_USER, HR_USER, COLLEAGUE, MGMT)

		levels = self.levels("Expense Claim", doc.name)
		for user, _label in levels[:2]:
			self.assert_turn("Expense Claim", doc.name, user)
			self.act(user, "Expense Claim", doc.name)
			self.assertEqual(self.lines(doc.name)[1][:3], (3500, 1, 0))
		self.assert_turn("Expense Claim", doc.name, DIRECTOR)
		self.assertTrue(chain.is_chain_approver(DIRECTOR))  # named on no Employee, sees Approvals
		self.act(DIRECTOR, "Expense Claim", doc.name)

		doc.reload()
		self.assertEqual((doc.docstatus, doc.approval_status), (1, "Approved"))
		self.assertEqual(self.lines(doc.name), [(40, 0, 0, 0), (5000, 1, 1, 0)])
		self.assertEqual(doc.total_sanctioned_amount, 5040)

	# -- Upgrade --------------------------------------------------------------------------------------

	def test_upgrade(self):
		"""A fare class above the entitlement (Air Business for Middle Management): an Upgrade and a Policy
		Exception, policy amount 0 until approved. Management is the settings' user when the department has
		no Director. The HR Manager approves the last level on Management's behalf, which approves the
		upgrade (an exception approver by role): sanctioned as claimed."""
		doc = self.desk_claim(fare(custom_exception_reason="Only flight that day"))
		self.assertEqual(routing.natures(doc), ["Inland Travel", "Policy Exception", "Upgrade"])
		self.assertEqual(self.lines(doc.name), [(0, 1, 0, 0)])
		self.assertEqual(
			self.levels("Expense Claim", doc.name),
			[(DH, "Department Head"), (HR_HEAD, "HR Head"), (DIRECTOR, "Management")],
		)
		frappe.db.set_value("Department", self.department, "custom_director", None)
		self.assertEqual(routing.travel_levels(doc)[-1], (MGMT, "Management"))  # the fallback user
		frappe.db.set_value("Department", self.department, "custom_director", DIRECTOR)

		# HR changes the matrix: an Upgrade also needs the Finance Head (before the first decision)
		frappe.get_doc(
			{
				"doctype": "Travel Approval Level",
				"parent": SETTINGS,
				"parenttype": SETTINGS,
				"parentfield": routing.MATRIX_FIELD,
				"idx": 99,
				"nature": "Upgrade",
				"level": "Finance Head",
			}
		).db_insert()
		self.assertEqual(
			[label for _user, label in routing.travel_levels(doc)],
			["Department Head", "HR Head", "Finance Head", "Management"],
		)
		frappe.db.delete("Travel Approval Level", {"parent": SETTINGS, "idx": 99, "nature": "Upgrade"})

		self.walk("Expense Claim", doc.name, [None, None, HR_MANAGER])
		self.assertEqual(self.trail("Expense Claim", doc.name), [(1, DH), (2, HR_HEAD), (3, HR_MANAGER)])
		self.assertEqual(frappe.db.get_value("Expense Claim", doc.name, "docstatus"), 1)
		self.assertEqual(self.lines(doc.name), [(12000, 1, 1, 0)])

	# -- a line from a released app (Future Connect 1.0.5) -------------------------------------------

	def test_legacy_line(self):
		"""A hotel line without travel details from a released build: accepted, flagged, sanctioned 0, on
		the Policy Exception levels; approving every level leaves it at 0 for HR to settle in the desk."""
		doc = self.app_claim([released_item(HOTEL, "5000.00")])
		self.assertEqual(self.lines(doc.name), [(0, 1, 0, 1)])
		self.assertEqual(routing.natures(doc), ["Inland Travel", "Policy Exception"])
		self.assertEqual(
			self.levels("Expense Claim", doc.name),
			[(DH, "Department Head"), (HR_HEAD, "HR Head"), (DIRECTOR, "Management")],
		)
		self.assert_refused("Expense Claim", doc.name, EMPLOYEE_USER, HR_USER, COLLEAGUE, MANAGER_USER)
		self.walk("Expense Claim", doc.name, [None, None, None])
		self.assertEqual(frappe.db.get_value("Expense Claim", doc.name, "docstatus"), 1)
		self.assertEqual(self.lines(doc.name), [(0, 1, 0, 1)])

	# -- rejection ----------------------------------------------------------------------------------------

	def test_rejection_at_a_middle_level_ends_it(self):
		"""The HR Head rejects a Policy Exception claim at level 2: nobody else is asked."""
		doc = self.desk_claim(hotel(amount=5000, custom_exception_reason="Conference"))
		self.act(DH, "Expense Claim", doc.name)
		self.act(HR_HEAD, "Expense Claim", doc.name, "reject", reason="Book within the limit")
		self.assertEqual(frappe.db.get_value("Expense Claim", doc.name, "approval_status"), "Rejected")
		for user in EVERYONE:
			self.assertNotIn(doc.name, self.queue(user, "expense"))

	# -- switch off -----------------------------------------------------------------------------------

	def test_switch_off_routes_as_today(self):
		"""Switch off: the same travel-type claim and Travel Request take today's routes: the claim goes to
		the employee's expense approver with no levels, approving sanctions it in full; the request is stock
		HRMS. No matrix role sees either. Switch on, a claim without travel lines routes the same way."""
		self.switch(False)
		claim_ = self.desk_claim({"expense_type": FOOD, "amount": 40}, hotel(amount=5000))
		trip = self.new_request(custom_advance_needed=1, custom_advance_amount=4000)
		self.assertEqual(self.levels("Expense Claim", claim_.name), [])
		self.assertEqual(self.levels("Travel Request", trip.name), [])
		self.assertEqual(frappe.db.get_value("Travel Request", trip.name, chain.LEVEL_FIELD), 0)
		self.assertIsNone(frappe.db.get_value("Travel Request", trip.name, request.STATUS_FIELD))
		self.assertEqual(frappe.db.get_value("Expense Claim", claim_.name, "expense_approver"), MANAGER_USER)
		for user in (DH, HR_HEAD, FINANCE, DIRECTOR, MGMT, HR_USER, COLLEAGUE):
			self.assertNotIn(claim_.name, self.queue(user, "expense"))
			self.assertNotIn(trip.name, self.queue(user, "travel"))
		self.assertIn(claim_.name, self.queue(MANAGER_USER, "expense"))
		with self.assertRaises(frappe.PermissionError):
			self.act(EMPLOYEE_USER, "Expense Claim", claim_.name)
		self.act(MANAGER_USER, "Expense Claim", claim_.name)
		self.assertEqual(self.lines(claim_.name), [(40, 0, 0, 0), (5000, 0, 0, 0)])
		with self.assertRaises(frappe.PermissionError):
			self.act(HR_MANAGER, "Travel Request", trip.name)  # a stock request is never decided here
		self.assertEqual(self.advances(trip.name), [])

		self.switch(True)
		plain = self.desk_claim({"expense_type": FOOD, "amount": 40})
		self.assertEqual(self.levels("Expense Claim", plain.name), [])
		self.assertEqual(frappe.db.get_value("Expense Claim", plain.name, "expense_approver"), MANAGER_USER)
		self.assertIn(plain.name, self.queue(MANAGER_USER, "expense"))
		self.assertNotIn(plain.name, self.queue(DH, "expense"))
