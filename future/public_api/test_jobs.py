import frappe
from frappe.utils import add_days, get_url, today

from future.hr.performance.tests.utils import PerformanceTestCase
from future.mobile.tests import seed
from future.public_api import jobs

TITLE = "Webjobs Counsellor"
LOCATION = "Webjobs Campus"
PUBLIC_KEYS = {
	"name",
	"title",
	"designation",
	"department",
	"employment_type",
	"location",
	"qualification",
	"experience",
	"vacancies",
	"posted_on",
	"closes_on",
	"url",
	"apply_url",
	"updated_at",
	"salary",
}


class TestWebsiteJobs(PerformanceTestCase):
	def setUp(self):
		super().setUp()
		self._org()
		self.openings = []
		self.set_settings(website_jobs_enabled=1)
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
				"lower_range": 20000,
				"upper_range": 30000,
				**fields,
			}
		).insert(ignore_permissions=True)
		self.openings.append(doc.name)
		return doc

	def as_guest(self, fn, *args):
		frappe.set_user("Guest")
		try:
			return fn(*args)
		finally:
			frappe.set_user("Administrator")

	def mine(self):
		return [r for r in self.as_guest(jobs.list) if r["name"] in self.openings]

	def test_guest_sees_only_open_published_not_expired(self):
		keep = self.opening("Forever")
		keep_today = self.opening("Today", closes_on=today())
		self.opening("Expired", closes_on=add_days(today(), -1))
		self.opening("Unpublished", publish=0)
		closed = self.opening("Closed")
		closed.status = "Closed"
		closed.save(ignore_permissions=True)
		self.assertEqual({r["name"] for r in self.mine()}, {keep.name, keep_today.name})

	def test_closing_in_erp_removes_it_from_the_website(self):
		doc = self.opening("Closing")
		self.assertTrue(self.mine())
		doc.status = "Closed"
		doc.save(ignore_permissions=True)
		self.assertFalse(self.mine())
		with self.assertRaises(frappe.DoesNotExistError):
			self.as_guest(jobs.get, doc.name)
		doc.status = "Open"
		doc.save(ignore_permissions=True)
		self.assertEqual([r["name"] for r in self.mine()], [doc.name])

	def test_only_public_fields_and_salary_when_published(self):
		hidden = self.opening("Hidden pay")
		shown = self.opening("Shown pay", publish_salary_range=1)
		rows = {r["name"]: r for r in self.mine()}
		self.assertEqual(set(rows[hidden.name]), PUBLIC_KEYS)
		self.assertIsNone(rows[hidden.name]["salary"])
		self.assertEqual(rows[shown.name]["salary"]["from"], 20000)
		self.assertEqual(rows[shown.name]["salary"]["to"], 30000)
		self.assertEqual(rows[shown.name]["location"], LOCATION)
		self.assertTrue(rows[shown.name]["url"].startswith(get_url()))
		self.assertEqual(
			rows[shown.name]["apply_url"], f"{get_url()}/job_application/new?job_title={shown.name}"
		)

	def test_get_returns_description(self):
		doc = self.opening("Detail")
		row = self.as_guest(jobs.get, doc.name)
		self.assertEqual(row["description"], "<p>Counsel students.</p>")
		self.assertEqual(set(row), {*PUBLIC_KEYS, "description"})

	def test_switch_off_answers_not_enabled(self):
		self.opening("Off")
		self.set_settings(website_jobs_enabled=0)
		with self.assertRaises(frappe.PermissionError):
			self.as_guest(jobs.list)
