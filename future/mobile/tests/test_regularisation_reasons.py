import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days

from future.mobile.api.v1 import approvals, attendance, requests
from future.mobile.connect.context import clear_settings_cache
from future.mobile.tests.seed import EMPLOYEE_USER, HR_USER, run
from future.mobile.tests.test_attendance_requests import DOCTYPE, clean_requests
from future.mobile.tests.test_leave import _free_week

SETTINGS = "Future Connect Settings"
ORDER = [
	"Missed Punch (IN / OUT)",
	"Biometric Device Malfunction",
	"Network / Technical Issues",
	"Official Meeting / Client Visit",
	"Field Work / Site Visit",
	"Inter-Branch Visit",
]
MISSED, BIOMETRIC, NETWORK, MEETING, FIELD, BRANCH = ORDER


class TestRegularisationReasons(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.seed = run()
		cls.monday = _free_week(cls.seed)

	def setUp(self):
		frappe.set_user("Administrator")
		self._clean()
		self._set_cap(5)
		self._set_required(1)
		frappe.set_user(EMPLOYEE_USER)

	def tearDown(self):
		frappe.set_user("Administrator")
		self._clean()
		frappe.db.rollback()

	def _clean(self):
		clean_requests([self.seed["employee"], self.seed["manager"], self.seed["hr_employee"]])

	def _set_cap(self, value):
		before = frappe.db.get_single_value(SETTINGS, "regularisation_max_per_month")

		def restore():
			frappe.db.set_single_value(SETTINGS, "regularisation_max_per_month", before)
			frappe.db.commit()
			clear_settings_cache()

		self.addCleanup(restore)
		frappe.db.set_single_value(SETTINGS, "regularisation_max_per_month", value)
		clear_settings_cache()

	def _set_required(self, value):
		before = frappe.db.get_single_value(SETTINGS, "require_regularisation_reason")

		def restore():
			frappe.db.set_single_value(SETTINGS, "require_regularisation_reason", before)
			frappe.db.commit()
			clear_settings_cache()

		self.addCleanup(restore)
		frappe.db.set_single_value(SETTINGS, "require_regularisation_reason", value)
		clear_settings_cache()

	def _day(self, offset=0) -> str:
		return str(add_days(self.monday, offset))

	def _create(self, offset, reason, **kwargs) -> str:
		frappe.set_user(EMPLOYEE_USER)
		return attendance.request_create(self._day(offset), self._day(offset), reason, **kwargs)["name"]

	def _legacy(self, offset, reason="Work From Home") -> str:
		"""A request as the app made them before reasons: stored straight into the table, so the new
		validate does not see it."""
		doc = frappe.get_doc(
			{
				"doctype": DOCTYPE,
				"employee": self.seed["employee"],
				"company": frappe.db.get_value("Employee", self.seed["employee"], "company"),
				"from_date": self._day(offset),
				"to_date": self._day(offset),
				"reason": reason,
			}
		)
		doc.name = frappe.generate_hash(length=10)
		doc.db_insert()
		return doc.name

	# --- the list

	def test_reasons_seeded_in_order(self):
		rows = attendance.reasons()
		self.assertEqual([r["reason"] for r in rows], ORDER)
		self.assertEqual({r["name"] for r in rows}, set(ORDER))
		self.assertEqual(
			{r["reason"]: r["needs_punch_type"] for r in rows}, {**dict.fromkeys(ORDER, 0), MISSED: 1}
		)
		counts = {
			r.name: r.counts_toward_limit
			for r in frappe.get_all("Regularisation Reason", fields=["name", "counts_toward_limit"])
		}
		self.assertEqual(
			[counts[r] for r in ORDER],
			[1, 1, 1, 0, 0, 0],
		)

	def test_seed_patch_is_idempotent(self):
		from future.patches.mobile import regularisation_reasons

		before = frappe.db.count("Regularisation Reason")
		regularisation_reasons.execute()
		self.assertEqual(frappe.db.count("Regularisation Reason"), before)

	def test_disabled_reason_rejected_and_hidden(self):
		frappe.db.set_value("Regularisation Reason", FIELD, "enabled", 0)
		self.assertNotIn(FIELD, [r["reason"] for r in attendance.reasons()])
		with self.assertRaisesRegex(frappe.ValidationError, "Choose a reason for the regularisation."):
			attendance.request_create(self._day(0), self._day(0), FIELD)
		self.assertFalse(frappe.db.exists(DOCTYPE, {"employee": self.seed["employee"]}))
		# an old request keeps its link
		frappe.db.set_value("Regularisation Reason", FIELD, "enabled", 1)
		name = self._create(0, FIELD)
		frappe.db.set_value("Regularisation Reason", FIELD, "enabled", 0)
		self.assertEqual(requests.get("attendance", name)["regularisation_reason"], FIELD)

	# --- create

	def test_create_requires_reason(self):
		for bad in ("", "No Such Reason"):
			with self.assertRaisesRegex(frappe.ValidationError, "Choose a reason for the regularisation."):
				attendance.request_create(self._day(0), self._day(0), bad)
		with self.assertRaisesRegex(frappe.ValidationError, "Choose a reason for the regularisation."):
			attendance.request_create(self._day(0), self._day(0))
		self.assertFalse(frappe.db.exists(DOCTYPE, {"employee": self.seed["employee"]}))
		name = self._create(0, MEETING)
		values = frappe.db.get_value(
			DOCTYPE, name, ["reason", "custom_regularisation_reason", "custom_missed_punch"], as_dict=True
		)
		self.assertEqual((values.reason, values.custom_regularisation_reason), ("On Duty", MEETING))
		self.assertFalse(values.custom_missed_punch)

	def test_missed_punch_needs_in_or_out(self):
		for bad in ("", "BOTH", "in out"):
			with self.assertRaisesRegex(
				frappe.ValidationError, "Say whether the missed punch was IN or OUT."
			):
				attendance.request_create(self._day(0), self._day(0), MISSED, missed_punch=bad)
		self.assertFalse(frappe.db.exists(DOCTYPE, {"employee": self.seed["employee"]}))
		name = self._create(0, MISSED, missed_punch="in")
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "custom_missed_punch"), "IN")
		# a reason that does not need one drops it
		other = self._create(1, BRANCH, missed_punch="OUT")
		self.assertFalse(frappe.db.get_value(DOCTYPE, other, "custom_missed_punch"))

	def test_desk_insert_is_checked_too(self):
		frappe.set_user("Administrator")
		values = {
			"doctype": DOCTYPE,
			"employee": self.seed["employee"],
			"company": frappe.db.get_value("Employee", self.seed["employee"], "company"),
			"from_date": self._day(0),
			"to_date": self._day(0),
			"reason": "On Duty",
		}
		with self.assertRaisesRegex(frappe.ValidationError, "Choose a reason for the regularisation."):
			frappe.get_doc(dict(values)).insert()
		with self.assertRaisesRegex(frappe.ValidationError, "Say whether the missed punch was IN or OUT."):
			frappe.get_doc({**values, "custom_regularisation_reason": MISSED}).insert()

	def test_desk_clears_missed_punch_when_reason_needs_none(self):
		frappe.set_user("Administrator")
		values = {
			"doctype": DOCTYPE,
			"employee": self.seed["employee"],
			"company": frappe.db.get_value("Employee", self.seed["employee"], "company"),
			"from_date": self._day(0),
			"to_date": self._day(0),
			"reason": "On Duty",
		}
		doc = frappe.get_doc(
			{**values, "custom_regularisation_reason": BIOMETRIC, "custom_missed_punch": "OUT"}
		)
		doc.insert()
		self.assertFalse(frappe.db.get_value(DOCTYPE, doc.name, "custom_missed_punch"))
		# HR switching an existing request from Missed Punch to a reason without IN / OUT drops it too
		doc = frappe.get_doc({**values, "from_date": self._day(1), "to_date": self._day(1)})
		doc.update({"custom_regularisation_reason": MISSED, "custom_missed_punch": "IN"})
		doc.insert()
		self.assertEqual(frappe.db.get_value(DOCTYPE, doc.name, "custom_missed_punch"), "IN")
		doc.custom_regularisation_reason = BRANCH
		doc.save()
		self.assertFalse(frappe.db.get_value(DOCTYPE, doc.name, "custom_missed_punch"))

	# --- the cap

	def test_cap_counts_only_flagged_reasons(self):
		self._set_cap(2)
		for offset in range(2):  # the reasons that do not count are never refused or counted
			self._create(offset, MEETING)
		self._create(2, BIOMETRIC)
		self._create(3, NETWORK)
		with self.assertRaisesRegex(
			frappe.ValidationError, "Only 2 regularisation requests are allowed per month"
		):
			self._create(6, MISSED, missed_punch="IN")
		self._create(6, FIELD)  # a reason that does not count still goes through at the cap

	def test_cap_counts_legacy_wfh(self):
		self._set_cap(2)
		self._legacy(0)
		self._legacy(1)
		self._legacy(2, reason="On Duty")  # an old On Duty request never counted
		with self.assertRaisesRegex(
			frappe.ValidationError, "Only 2 regularisation requests are allowed per month"
		):
			self._create(3, NETWORK)
		self._create(3, MEETING)

	# --- legacy requests

	def test_legacy_request_without_reason_can_be_approved(self):
		name = self._legacy(0)
		frappe.set_user(HR_USER)
		approvals.act("attendance", name, "approve", reason="Fine")
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "docstatus"), 1)
		self.assertEqual(requests.get("attendance", name)["regularisation_reason"], "")

	# --- reading

	def test_detail_shows_reason_and_missed_punch(self):
		missed = self._create(0, MISSED, missed_punch="OUT")
		plain = self._create(1, BIOMETRIC)
		detail = requests.get("attendance", missed)
		self.assertEqual(
			(
				detail["title"],
				detail["regularisation_reason"],
				detail["missed_punch"],
				detail["attendance_reason"],
			),
			(MISSED, MISSED, "OUT", "On Duty"),
		)
		detail = requests.get("attendance", plain)
		self.assertEqual((detail["regularisation_reason"], detail["missed_punch"]), (BIOMETRIC, ""))
		titles = {r["name"]: r["title"] for r in requests.mine(kind="attendance")}
		self.assertEqual((titles[missed], titles[plain]), (MISSED, BIOMETRIC))
		legacy = self._legacy(2)
		self.assertEqual(requests.get("attendance", legacy)["missed_punch"], "")
		self.assertEqual(
			{r["name"]: r["title"] for r in requests.mine(kind="attendance")}[legacy], "Work From Home"
		)

	# --- "Regularisation Reason Required" switch (app 1.0.2 compatibility)

	def test_legacy_request_accepted_while_not_required(self):
		self._set_required(0)
		frappe.set_user(EMPLOYEE_USER)
		result = attendance.request_create(self._day(0), self._day(0), reason="Work From Home")
		values = frappe.db.get_value(
			DOCTYPE, result["name"], ["reason", "custom_regularisation_reason"], as_dict=True
		)
		self.assertEqual((values.reason, values.custom_regularisation_reason), ("Work From Home", None))
		# 1.0.3 still sends a Regularisation Reason and it is still checked
		name = self._create(1, MISSED, missed_punch="OUT")
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "custom_regularisation_reason"), MISSED)
		with self.assertRaisesRegex(frappe.ValidationError, "Say whether the missed punch was IN or OUT."):
			attendance.request_create(self._day(2), self._day(2), MISSED)
		# no reason of either kind is still refused
		with self.assertRaisesRegex(frappe.ValidationError, "Choose a reason for the regularisation."):
			attendance.request_create(self._day(3), self._day(3))
		with self.assertRaisesRegex(frappe.ValidationError, "Choose a reason for the regularisation."):
			attendance.request_create(self._day(3), self._day(3), reason="Sick")

	def test_legacy_request_refused_when_required(self):
		frappe.set_user(EMPLOYEE_USER)
		with self.assertRaisesRegex(frappe.ValidationError, "Choose a reason for the regularisation."):
			attendance.request_create(self._day(0), self._day(0), reason="On Duty")
		self.assertFalse(frappe.db.exists(DOCTYPE, {"employee": self.seed["employee"]}))

	def test_desk_insert_without_reason_allowed_while_not_required(self):
		self._set_required(0)
		frappe.set_user("Administrator")
		doc = frappe.get_doc(
			{
				"doctype": DOCTYPE,
				"employee": self.seed["employee"],
				"company": frappe.db.get_value("Employee", self.seed["employee"], "company"),
				"from_date": self._day(0),
				"to_date": self._day(0),
				"reason": "On Duty",
			}
		).insert()
		self.assertFalse(doc.custom_regularisation_reason)
