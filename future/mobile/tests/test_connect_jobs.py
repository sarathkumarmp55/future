import frappe
from frappe.utils import add_days, get_url, today

from future.hr.performance.tests.utils import PerformanceTestCase
from future.mobile.connect import home, jobs
from future.mobile.tests import seed

LOCATION = "Jobstest Campus"
TITLE = "Jobstest Counsellor"


class TestConnectJobs(PerformanceTestCase):
	def setUp(self):
		super().setUp()
		self._org()
		self.openings = []
		self.set_settings(jobs_enabled=1)
		if not frappe.db.exists("Work Location", LOCATION):
			frappe.get_doc({"doctype": "Work Location", "location": LOCATION}).insert(ignore_permissions=True)
			self.work_locations.append(LOCATION)

	def tearDown(self):
		frappe.set_user("Administrator")
		for name in self.openings:
			frappe.delete_doc("Job Opening", name, force=True, ignore_permissions=True)
		super().tearDown()

	def opening(self, title, **fields):
		doc = frappe.get_doc(
			{
				"doctype": "Job Opening",
				"job_title": f"{TITLE} {title}",
				"company": seed.COMPANY,
				"designation": "Perftest Counsellor",
				"department": self.parent_dept,
				"status": "Open",
				"posted_on": add_days(today(), -10),
				"publish": 1,
				"description": "<p>Counsel students.</p>",
				"custom_qualification": "Any degree",
				"custom_experience": "1-2 years",
				"custom_work_location": LOCATION,
				**fields,
			}
		).insert(ignore_permissions=True)
		self.openings.append(doc.name)
		return doc

	def as_user(self, user, fn, *args):
		frappe.set_user(user)
		try:
			return fn(*args)
		finally:
			frappe.set_user("Administrator")

	def names(self, rows):
		return [row["name"] for row in rows]

	def test_list_only_open_published_not_expired(self):
		open_forever = self.opening("Forever")
		open_today = self.opening("Today", closes_on=today())
		future_close = self.opening("Future", closes_on=add_days(today(), 5))
		self.opening("Expired", closes_on=add_days(today(), -1))
		self.opening("Unpublished", publish=0)
		closed = self.opening("Closed")
		closed.status = "Closed"
		closed.save(ignore_permissions=True)
		rows = self.as_user(self.emp_user, jobs.list)
		mine = [r for r in rows if r["name"] in self.openings]
		self.assertEqual({r["name"] for r in mine}, {open_forever.name, open_today.name, future_close.name})
		# newest first
		self.assertEqual(self.names(mine), [d.name for d in (future_close, open_today, open_forever)])
		row = next(r for r in mine if r["name"] == future_close.name)
		self.assertEqual(
			row,
			{
				"name": future_close.name,
				"title": f"{TITLE} Future",
				"designation": "Perftest Counsellor",
				"department": self.parent_dept,
				"work_location": LOCATION,
				"qualification": "Any degree",
				"experience": "1-2 years",
				"closes_on": str(add_days(today(), 5)),
				"share_url": f"{get_url()}/{future_close.route}",
			},
		)

	def test_closed_opening_disappears_and_get_404(self):
		doc = self.opening("Soon closed")
		self.assertEqual(self.as_user(self.emp_user, jobs.get, doc.name)["name"], doc.name)
		doc.status = "Closed"
		doc.save(ignore_permissions=True)
		self.assertNotIn(doc.name, self.names(self.as_user(self.emp_user, jobs.list)))
		for hidden in (doc.name, "HR-OPN-0000-nothing"):
			with self.assertRaises(frappe.DoesNotExistError) as ctx:
				self.as_user(self.emp_user, jobs.get, hidden)
			self.assertIn("no longer available", str(ctx.exception))
		doc.status, doc.publish = "Open", 0
		doc.save(ignore_permissions=True)
		with self.assertRaises(frappe.DoesNotExistError):
			self.as_user(self.emp_user, jobs.get, doc.name)

	def test_get_has_description_and_vacancies(self):
		doc = self.opening("Detail")
		out = self.as_user(self.emp_user, jobs.get, doc.name)
		self.assertEqual(out["description"], "<p>Counsel students.</p>")
		self.assertIn("vacancies", out)
		self.assertEqual(out["qualification"], "Any degree")
		frappe.db.set_value("Job Opening", doc.name, "vacancies", 3)
		self.assertEqual(self.as_user(self.emp_user, jobs.get, doc.name)["vacancies"], 3)

	def test_share_url_is_portal_route(self):
		doc = self.opening("Share")
		self.assertTrue(doc.route.startswith("jobs/"))
		out = self.as_user(self.emp_user, jobs.get, doc.name)
		self.assertEqual(out["share_url"], f"{get_url()}/{doc.route}")

	def test_disabled_403(self):
		doc = self.opening("Off")
		self.set_settings(jobs_enabled=0)
		for fn, args in ((jobs.list, ()), (jobs.get, (doc.name,))):
			with self.assertRaises(frappe.PermissionError) as ctx:
				self.as_user(self.emp_user, fn, *args)
			self.assertIn("Not enabled", str(ctx.exception))

	def test_services_flags_jobs(self):
		self.set_settings(jobs_enabled=0, referrals_enabled=0)
		flags = home.services(self.emp_user)
		self.assertFalse(flags["jobs"])
		self.assertFalse(flags["referral"])
		self.set_settings(jobs_enabled=1)
		flags = home.services(self.emp_user)
		self.assertTrue(flags["jobs"])
		self.assertFalse(flags["referral"])
		self.set_settings(jobs_enabled=0, referrals_enabled=1)
		flags = home.services(self.emp_user)
		self.assertFalse(flags["jobs"])
		self.assertTrue(flags["referral"])
