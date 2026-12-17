"""Real responses of the Holidays endpoint, as JSON fixtures for the Flutter apps:

    bench --site futuretest.local execute future.mobile.tests.holidays_fixtures.dump \\
        --kwargs "{'out_dir': '<dir>'}"

Own throwaway user, employees and Holiday Lists: one employee moved from one Holiday List to the next
(two periods, week offs in both lists, HTML in a description), one without any Holiday List. Calls the
real endpoint as each employee, then rolls the whole transaction back and checks that nothing is left
and the Future Connect Settings switch is as it was. Test sites only.

Files: holidays.list, holidays.list.empty."""

import os
from contextlib import ExitStack
from unittest import mock

import frappe
from frappe.utils import add_days, today

from future.mobile.connect import context, holidays
from future.mobile.tests import seed
from future.mobile.tests.performance_fixtures import DOMAIN, LAST_NAME, _as, _World

SETTINGS = "Future Connect Settings"
LISTS = ("Edfuture Holidays 2026", "Edfuture Holidays 2027")
NO_LIST_COMPANY = "Best Test"  # has no company-level Holiday List Assignment


def dump(out_dir: str) -> list[str]:
	if not seed.seed_allowed():
		frappe.throw(
			"The holiday fixtures can only be made on a test site.",
			frappe.PermissionError,
		)
	if frappe.db.exists("Holiday List", {"name": ("in", LISTS)}):
		frappe.throw("A Holiday List of these fixtures already exists on the site.")
	seed.run()
	frappe.db.commit()  # the seed is the site's own test data; everything after is rolled back
	before = frappe.db.get_single_value(SETTINGS, "holidays_enabled")
	os.makedirs(out_dir, exist_ok=True)
	written = {}
	with ExitStack() as stack:
		stack.enter_context(mock.patch("future.mobile.push.sender._enqueue"))
		try:
			frappe.set_user("Administrator")
			written = _build()
		finally:
			frappe.set_user("Administrator")
			frappe.db.rollback()
			frappe.clear_document_cache(SETTINGS, SETTINGS)
			context.clear_settings_cache()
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
	frappe.db.set_single_value(SETTINGS, "holidays_enabled", 1)
	frappe.clear_document_cache(SETTINGS, SETTINGS)
	context.clear_settings_cache()
	user = w.user("Rahul")
	staff = w.employee("Rahul", user, company=NO_LIST_COMPANY)
	spare_user = w.user("Meera")
	w.employee("Meera", spare_user, company=NO_LIST_COMPANY)

	def holiday_list(name, start, end, rows):
		frappe.get_doc(
			{
				"doctype": "Holiday List",
				"holiday_list_name": name,
				"from_date": start,
				"to_date": end,
				"holidays": [
					{
						"holiday_date": day,
						"description": text,
						"weekly_off": off,
						"is_half_day": half,
					}
					for day, text, off, half in rows
				],
			}
		).insert(ignore_permissions=True)

	def day(n):
		return str(add_days(today(), n))

	holiday_list(
		LISTS[0],
		day(-120),
		day(60),
		[
			(day(-90), "Vishu", 0, 0),
			(day(-60), "Sunday", 1, 0),
			(day(-30), "Eid al-Adha", 0, 0),
			(day(-3), "Sunday", 1, 0),
			(day(8), "<p>Christmas</p>", 0, 0),
			(day(14), "Sunday", 1, 0),
			(day(40), "Republic Day", 0, 0),  # after B starts: not in A's period
		],
	)
	holiday_list(
		LISTS[1],
		day(-120),
		day(300),
		[
			(day(50), "Pooja Holiday", 0, 1),
			(day(70), "Sunday", 1, 0),
			(day(90), "Gandhi Jayanti", 0, 0),
			(day(120), "Christmas", 0, 0),
		],
	)
	for name, start in ((LISTS[0], day(-120)), (LISTS[1], day(30))):
		frappe.get_doc(
			{
				"doctype": "Holiday List Assignment",
				"applicable_for": "Employee",
				"assigned_to": staff,
				"holiday_list": name,
				"from_date": start,
			}
		).insert(ignore_permissions=True).submit()
	written = {"holidays.list": _as(user, holidays.list)}
	written["holidays.list.empty"] = _as(spare_user, holidays.list)
	return written


def _check_nothing_left(before) -> None:
	"""The rollback took everything and the switch is as it was: fail loudly otherwise."""
	left = {
		"User": frappe.db.count("User", {"name": ("like", f"%{DOMAIN}")}),
		"Employee": frappe.db.count("Employee", {"last_name": LAST_NAME}),
		"Holiday List": frappe.db.count("Holiday List", {"name": ("in", LISTS)}),
		"Holiday List Assignment": frappe.db.count(
			"Holiday List Assignment", {"holiday_list": ("in", LISTS)}
		),
	}
	left = {k: v for k, v in left.items() if v}
	after = frappe.db.get_single_value(SETTINGS, "holidays_enabled")
	if left or after != before:
		frappe.throw(f"The holiday fixtures left the site changed: records {left}, switch {before}->{after}")
