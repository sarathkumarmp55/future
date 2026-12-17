"""Real responses of the Job Openings endpoints, as JSON fixtures for the Flutter app:

    bench --site futuretest.local execute future.mobile.tests.jobs_fixtures.dump \\
        --kwargs "{'out_dir': '<dir>'}"

Own throwaway user, employee, work locations and openings; switches Job Openings and Referral on, calls
the real endpoints as the employee, then rolls the whole transaction back and checks that the site is
as it was (every Future HR Settings value and TAT row, and none of its records left). Test sites only.

Files: bootstrap.services, jobs.list, jobs.get. (Referral has no read endpoint.)"""

import os
from contextlib import ExitStack
from unittest import mock

import frappe
from frappe.utils import add_days, today

from future.mobile.connect import home, jobs
from future.mobile.tests import seed
from future.mobile.tests.performance_fixtures import COUNSELLOR, DEPARTMENT, DOMAIN, LAST_NAME, _as, _World

SETTINGS = "Future HR Settings"
SHARE_BASE = "https://erp.edfuture.in"
LOCATIONS = ("Jobsfixture Kochi Campus", "Jobsfixture Calicut Campus")
TITLES = ("Jobsfixture Academic Counsellor", "Jobsfixture Admissions Manager", "Jobsfixture Closed")
TAT_COLUMNS = "name, parentfield, idx, designation, category, days"


def _snapshot() -> dict:
	return {
		"singles": frappe.db.sql(
			"select field, value from tabSingles where doctype=%s order by field", SETTINGS
		),
		"tat": frappe.db.sql(
			f"select {TAT_COLUMNS} from `tabMRF TAT Rule` where parent=%s and parenttype=%s order by name",
			(SETTINGS, SETTINGS),
		),
	}


def dump(out_dir: str) -> list[str]:
	if not seed.seed_allowed():
		frappe.throw("The job fixtures can only be made on a test site.", frappe.PermissionError)
	seed.run()
	frappe.db.commit()  # the seed is the site's own test data; everything after is rolled back
	before = _snapshot()
	os.makedirs(out_dir, exist_ok=True)
	written = {}
	with ExitStack() as stack:
		stack.enter_context(mock.patch("future.mobile.push.sender._enqueue"))
		stack.enter_context(mock.patch("future.mobile.connect.jobs.get_url", return_value=SHARE_BASE))
		try:
			frappe.set_user("Administrator")
			written = _build()
		finally:
			frappe.set_user("Administrator")
			frappe.db.rollback()
			frappe.clear_document_cache(SETTINGS, SETTINGS)
			_check_nothing_left(before)
	paths = []
	for key, value in written.items():
		path = os.path.join(out_dir, f"{key}.json")
		with open(path, "w") as f:
			f.write(frappe.as_json(value, indent=2))
			f.write("\n")
		paths.append(path)
	return paths


def _build() -> dict:
	w = _World()
	user = w.user("Rahul")
	staff = w.employee("Rahul", user)
	department = w.department(staff)
	for key in ("jobs_enabled", "referrals_enabled"):
		frappe.db.set_single_value(SETTINGS, key, 1)
	for key in ("performance_enabled", "goals_enabled", "mrf_enabled"):
		frappe.db.set_single_value(SETTINGS, key, 0)
	frappe.clear_document_cache(SETTINGS, SETTINGS)
	for location in LOCATIONS:
		frappe.get_doc({"doctype": "Work Location", "location": location, "enabled": 1}).insert(
			ignore_permissions=True
		)

	def opening(title, **fields):
		return frappe.get_doc(
			{
				"doctype": "Job Opening",
				"job_title": title,
				"company": seed.COMPANY,
				"designation": COUNSELLOR,
				"department": department,
				"route": "jobs/edfuture/"
				+ frappe.scrub(title.removeprefix("Jobsfixture ")).replace("_", "-"),
				"status": "Open",
				"publish": 1,
				"posted_on": add_days(today(), -7),
				**fields,
			}
		).insert(ignore_permissions=True)

	counsellor = opening(
		TITLES[0],
		description="<p>Counsel prospective students and convert enquiries into admissions.</p>"
		"<ul><li>Call and follow up on leads</li><li>Meet monthly admission targets</li></ul>",
		custom_qualification="Any degree; good communication in English and Malayalam",
		custom_experience="1-3 years in admissions or sales",
		custom_work_location=LOCATIONS[0],
		closes_on=add_days(today(), 20),
	)
	frappe.db.set_value("Job Opening", counsellor.name, "vacancies", 2)  # from its requisition in ERP
	opening(
		TITLES[1],
		description="<p>Leads the admissions team of a campus.</p>",
		custom_qualification="MBA preferred",
		custom_experience="5+ years, 2 in team leadership",
		custom_work_location=LOCATIONS[1],
	)
	closed = opening(TITLES[2], custom_work_location=LOCATIONS[0])
	closed.status = "Closed"
	closed.save(ignore_permissions=True)  # closed openings are not served
	written = {"bootstrap.services": _as(user, home.bootstrap)["services"]}
	written["jobs.list"] = [r for r in _as(user, jobs.list) if r["title"] in TITLES]
	written["jobs.get"] = _as(user, jobs.get, counsellor.name)
	return written


def _check_nothing_left(before: dict) -> None:
	"""The rollback took everything and the settings are as they were: fail loudly otherwise."""
	left = {
		"User": frappe.db.count("User", {"name": ("like", f"%{DOMAIN}")}),
		"Employee": frappe.db.count("Employee", {"last_name": LAST_NAME}),
		"Designation": frappe.db.count("Designation", {"name": COUNSELLOR}),
		"Department": frappe.db.count("Department", {"department_name": DEPARTMENT}),
		"Work Location": frappe.db.count("Work Location", {"name": ("in", LOCATIONS)}),
		"Job Opening": frappe.db.count("Job Opening", {"job_title": ("in", TITLES)}),
	}
	left = {k: v for k, v in left.items() if v}
	after = _snapshot()
	changed = {k: after[k] for k in after if after[k] != before[k]}
	if left or changed:
		frappe.throw(f"The job fixtures left the site changed: records {left}, settings {changed}")
