"""Real concurrent requests (two threads, two connections), see future.mobile.tests.concurrency."""

import frappe
from frappe.tests import IntegrationTestCase

from future.mobile.tests.concurrency import decision_race, scenarios


class TestConcurrentWrites(IntegrationTestCase):
	"""Commits to the test site (the requests must see each other's commits); concurrency.scenarios
	removes what it created. Own class, with no test data of its own that a commit could leak."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.results = scenarios()

	def _outcomes(self, scenario):
		return [(r["ok"], r["status"]) for r in self.results[scenario]]

	def test_two_employees_check_in_at_once(self):
		"""No deadlock: the Employee row locks are per employee and nothing takes a gap lock."""
		self.assertEqual(self._outcomes("checkin: two employees"), [(True, 200), (True, 200)])

	def test_two_employees_apply_at_once(self):
		self.assertEqual(self._outcomes("leave apply: two employees"), [(True, 200), (True, 200)])

	def test_two_employees_first_check_in_of_a_month(self):
		"""frappe's own series counter deadlocks the two inserts when its row is missing; the
		victim, whose transaction had only read before the lock, runs again and succeeds."""
		results = self.results["checkin: two employees, new series"]
		self.assertEqual([(r["ok"], r["status"]) for r in results], [(True, 200), (True, 200)])
		# 3: MariaDB 11.6.2+ snapshot isolation refuses the retry once more (session.run_locked).
		self.assertIn(sorted(r["attempts"] for r in results), ([1, 2], [1, 3]))

	def test_two_employees_first_application_of_a_year(self):
		results = self.results["leave apply: two employees, new series"]
		self.assertEqual([(r["ok"], r["status"]) for r in results], [(True, 200), (True, 200)])
		self.assertIn(sorted(r["attempts"] for r in results), ([1, 2], [1, 3]))

	def test_same_employee_checks_in_once(self):
		outcomes = sorted(self._outcomes("checkin: same employee"))
		self.assertEqual(outcomes, [(False, 417), (True, 200)])
		refused = next(r for r in self.results["checkin: same employee"] if not r["ok"])
		self.assertIn("You are already checked in.", refused["error"])

	def test_same_employee_applies_once(self):
		outcomes = sorted(self._outcomes("leave apply: same employee"))
		self.assertEqual(outcomes, [(False, 417), (True, 200)])
		refused = next(r for r in self.results["leave apply: same employee"] if not r["ok"])
		self.assertIn("OverlapError", refused["error"])

	def test_two_employees_request_attendance_at_once(self):
		self.assertEqual(self._outcomes("attendance request: two employees"), [(True, 200), (True, 200)])

	def test_same_employee_requests_attendance_once(self):
		"""A double tap: the second request waits on the first one's lock, then HRMS's overlap
		check (which counts drafts) sees the committed draft and refuses."""
		outcomes = sorted(self._outcomes("attendance request: same employee"))
		self.assertEqual(outcomes, [(False, 417), (True, 200)])
		refused = next(r for r in self.results["attendance request: same employee"] if not r["ok"])
		self.assertIn("OverlappingAttendanceRequestError", refused["error"])

	def test_two_employees_request_a_shift_at_once(self):
		self.assertEqual(self._outcomes("shift request: two employees"), [(True, 200), (True, 200)])

	def test_same_employee_requests_a_shift_once(self):
		"""A double tap: the second request waits on the first one's lock, then HRMS's overlap
		check (drafts included, same shift so the timings overlap) sees the committed draft."""
		outcomes = sorted(self._outcomes("shift request: same employee"))
		self.assertEqual(outcomes, [(False, 417), (True, 200)])
		refused = next(r for r in self.results["shift request: same employee"] if not r["ok"])
		self.assertIn("OverlappingShiftRequestError", refused["error"])

	def test_nothing_left_behind(self):
		employees = frappe.get_all("Employee", {"user_id": ("like", "%@alnoor.test")}, pluck="name")
		self.assertFalse(frappe.db.exists("Employee Checkin", {"employee": ("in", employees)}))
		self.assertFalse(frappe.db.exists("Leave Application", {"employee": ("in", employees)}))
		self.assertFalse(frappe.db.exists("Attendance Request", {"employee": ("in", employees)}))
		self.assertFalse(frappe.db.exists("Shift Request", {"employee": ("in", employees)}))


class TestConcurrentDecisions(IntegrationTestCase):
	"""Two deciders (or a double tap) on one request: exactly one decision. Commits, like
	TestConcurrentWrites; concurrency.decision_race removes what it created."""

	def test_two_deciders_one_wins(self):
		race = decision_race()
		results = race["results"]
		self.assertEqual(sorted((r["ok"], r["status"]) for r in results), [(False, 417), (True, 200)])
		won = next(r for r in results if r["ok"])
		self.assertEqual(won["result"]["status"], "Approved")
		lost = next(r for r in results if not r["ok"])
		self.assertIn("This request is no longer open.", lost["error"])
		self.assertEqual(race["stored"], (1, "Approved"))
		self.assertEqual(race["assignments"], 1)
