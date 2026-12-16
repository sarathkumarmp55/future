"""Two real requests at once: a two-connection reproduction for check-in, leave apply,
attendance request create and shift request create.

Each request runs in its own thread with its own `frappe.init`/`frappe.connect` (so its own
database connection and transaction), and commits or rolls back like a web request. A barrier
just before the insert makes both requests hold whatever they locked before inserting at the
same moment, which is when gap locks taken by a range `SELECT ... FOR UPDATE` deadlock two
different employees. The barrier times out when only one request gets there (the other is
waiting on the same employee's lock), so the same-employee case runs too.

It commits to the site, so it only runs on a test site (`allow_tests`), and removes what it
created afterwards. TestConcurrentWrites (test_concurrency.py) runs it inside
`bench run-tests`; to run it on its own and print the outcome:

    bench --site hr-test.local execute future.mobile.tests.concurrency.report
"""

import threading
from contextlib import contextmanager
from unittest.mock import patch

import frappe
from frappe.model import naming
from frappe.model.document import Document
from frappe.model.naming import NamingSeries
from frappe.utils import add_days

from future.mobile.kinds.base import Kind
from future.mobile.tests.seed import EMPLOYEE_USER, EVENING_SHIFT, HR_USER, MANAGER_USER, run
from future.mobile.tests.test_attendance_requests import clean_requests
from future.mobile.tests.test_leave import _free_week
from future.mobile.tests.test_shift_requests import clean_shift_requests

LAT, LON = 23.5880, 58.3829  # the seeded Head Office
LWP = "Leave Without Pay"  # needs no allocation, so the manager can apply too
# Seconds a request waits at a barrier for the other one. Two employees are expected to meet
# there, so allow for a slow machine; one employee twice never meets (the second request waits on
# the first one's lock), so that wait only delays the first request.
MEET_TIMEOUT = 30
NO_MEET_TIMEOUT = 3
TARGETS = ("Employee Checkin", "Leave Application", "Attendance Request", "Shift Request")
# The name series each insert draws from (Leave Application: its default naming_series).
SERIES = {"checkin": "EMP-CKIN-.MM.-.YYYY.-.######", "leave apply": "HR-LAP-.YYYY.-.#####"}


def run_pair(
	calls: list[tuple[str, str, dict]],
	series_gate: bool = False,
	timeout: float = MEET_TIMEOUT,
	lock_gate: bool = False,
) -> list[dict]:
	"""Run `calls` ((user, dotted method, kwargs), ...) at once, one thread and connection each;
	returns one {"user", "ok", "status", "error", "result"} per call, in order.

	`series_gate`: also hold both requests between frappe's locking read of the name series'
	counter row and its insert or update of that row, which is where a missing row (first insert
	of a month or year) deadlocks; without it that race is real but rarely hit.

	`lock_gate`: hold both requests just before a kind's locking read of the request row
	(Kind.load with for_update, as approvals.act and withdraw take it), so two decisions on one
	request race for that lock."""
	site, sites_path = frappe.local.site, frappe.local.sites_path
	barrier = threading.Barrier(len(calls))
	gate = threading.Barrier(len(calls))
	waited = threading.local()
	original_insert = Document.insert
	original_getseries = naming.getseries
	original_load = Kind.load

	def load(self, name, for_update=False):
		if lock_gate and for_update and not getattr(waited, "locked", False):
			waited.locked = True
			try:
				gate.wait(timeout=timeout)
			except threading.BrokenBarrierError:
				pass
		return original_load(self, name, for_update=for_update)

	def getseries(key, digits):
		if series_gate and not getattr(waited, "series", False):
			waited.series = True
			frappe.db.sql("select current from `tabSeries` where name = %s for update", key)
			try:
				gate.wait(timeout=timeout)
			except threading.BrokenBarrierError:
				pass
		return original_getseries(key, digits)

	def insert(self, *args, **kwargs):
		if self.doctype in TARGETS:
			waited.inserts = getattr(waited, "inserts", 0) + 1
		if self.doctype in TARGETS and not getattr(waited, "done", False):
			waited.done = True
			try:
				barrier.wait(timeout=timeout)
			except threading.BrokenBarrierError:
				pass  # the other request is waiting on our lock (same employee)
		return original_insert(self, *args, **kwargs)

	results: list[dict] = [{} for _call in calls]

	def worker(i, user, method, kwargs):
		frappe.init(site=site, sites_path=sites_path)
		try:
			frappe.connect()
			frappe.flags.in_test = True
			frappe.set_user(user)
			try:
				result = frappe.get_attr(method)(**kwargs)
				frappe.db.commit()
				results[i] = {
					"user": user,
					"ok": True,
					"status": 200,
					"error": None,
					"result": result,
					"attempts": getattr(waited, "inserts", 0),
				}
			except Exception as e:
				frappe.db.rollback()
				results[i] = {
					"user": user,
					"ok": False,
					"status": getattr(e, "http_status_code", 500),
					"error": f"{type(e).__name__}: {str(e)[:120]}",
					"result": None,
					"attempts": getattr(waited, "inserts", 0),
				}
		finally:
			frappe.destroy()

	threads = [
		threading.Thread(target=worker, args=(i, user, method, kwargs))
		for i, (user, method, kwargs) in enumerate(calls)
	]
	with (
		patch.object(Document, "insert", insert),
		patch.object(naming, "getseries", getseries),
		patch.object(Kind, "load", load),
	):
		for t in threads:
			t.start()
		for t in threads:
			t.join(timeout=120)
	return results


def scenarios() -> dict[str, list[dict]]:
	"""For check-in and for leave apply: (a) two different employees with no rows, once with the
	name series' counter row in place and once without it (the first insert of a month or year
	creates it); (b) the same employee twice. For attendance and shift request create, which share
	run_locked with them: (a) without the series case, and (b). Cleans up (and commits the
	clean-up) whatever happens."""
	if not frappe.conf.get("allow_tests"):
		frappe.throw("The concurrency check commits to the site: run it on a test site only.")
	seed = run()
	monday = _free_week(seed)
	employees = [seed["employee"], seed["manager"]]
	manager_approvers = frappe.db.get_value(
		"Employee", seed["manager"], ["leave_approver", "shift_request_approver"], as_dict=True
	)
	# The manager needs approvers of his own to apply (HR Settings make a leave approver mandatory;
	# a shift request always needs one), other than himself (Plan 4 I2: never routed to the applicant).
	frappe.db.set_value(
		"Employee",
		seed["manager"],
		{"leave_approver": HR_USER, "shift_request_approver": HR_USER},
	)
	frappe.db.commit()  # the threads must see it; also releases this connection's locks
	_clean(employees)
	checkin = ("future.mobile.api.v1.checkin.create", {"log_type": "IN", "latitude": LAT, "longitude": LON})
	day = str(monday)
	apply = (
		"future.mobile.api.v1.leave.apply",
		{"leave_type": LWP, "from_date": day, "to_date": str(add_days(monday, 1))},
	)
	attendance_request = (
		"future.mobile.api.v1.attendance.request_create",
		{"from_date": day, "to_date": day, "reason_id": "Official Meeting / Client Visit"},
	)
	shift_request = (
		"future.mobile.api.v1.shift.request_create",
		{"shift_type": EVENING_SHIFT, "from_date": day, "to_date": day},
	)
	out = {}
	try:
		for name, (method, kwargs) in (("checkin", checkin), ("leave apply", apply)):
			pair = [(EMPLOYEE_USER, method, kwargs), (MANAGER_USER, method, kwargs)]
			out[f"{name}: two employees"] = run_pair(pair)
			_clean(employees)
			with _series_row_missing(SERIES[name]):
				out[f"{name}: two employees, new series"] = run_pair(pair, series_gate=True)
			_clean(employees)
			out[f"{name}: same employee"] = run_pair(
				[(EMPLOYEE_USER, method, kwargs)] * 2, timeout=NO_MEET_TIMEOUT
			)
			_clean(employees)
		for name, (method, kwargs) in (
			("attendance request", attendance_request),
			("shift request", shift_request),
		):
			out[f"{name}: two employees"] = run_pair(
				[(EMPLOYEE_USER, method, kwargs), (MANAGER_USER, method, kwargs)]
			)
			_clean(employees)
			out[f"{name}: same employee"] = run_pair(
				[(EMPLOYEE_USER, method, kwargs)] * 2, timeout=NO_MEET_TIMEOUT
			)
			_clean(employees)
	finally:
		_clean(employees)
		frappe.db.set_value("Employee", seed["manager"], dict(manager_approvers))
		frappe.db.commit()
	return out


def decision_race() -> dict:
	"""Two deciders act on one open Shift Request at once (salim, its approver, and huda, HR, both
	approving): the request row lock lets exactly one decide; the other then finds it no longer
	open. Returns {"results": run_pair's, "stored": (docstatus, status), "assignments": submitted
	Shift Assignments of the request}. Cleans up (and commits the clean-up) whatever happens."""
	if not frappe.conf.get("allow_tests"):
		frappe.throw("The concurrency check commits to the site: run it on a test site only.")
	seed = run()
	employees = [seed["employee"]]
	_clean(employees)
	day = str(_free_week(seed))
	frappe.set_user(EMPLOYEE_USER)
	try:
		name = frappe.get_attr("future.mobile.api.v1.shift.request_create")(EVENING_SHIFT, day, day)["name"]
		frappe.set_user("Administrator")
		frappe.db.commit()
		act = ("future.mobile.api.v1.approvals.act", {"kind": "shift", "name": name, "decision": "approve"})
		results = run_pair([(MANAGER_USER, *act), (HR_USER, *act)], lock_gate=True)
		return {
			"results": results,
			"stored": tuple(frappe.db.get_value("Shift Request", name, ["docstatus", "status"])),
			"assignments": frappe.db.count("Shift Assignment", {"shift_request": name, "docstatus": 1}),
		}
	finally:
		frappe.set_user("Administrator")
		_clean(employees)


@contextmanager
def _series_row_missing(series: str):
	"""Delete the series' counter row for the run, then put back the higher of the two counters."""
	prefix = NamingSeries(series).get_prefix()
	before = frappe.db.get_value("Series", prefix, "current", order_by="name")
	frappe.db.delete("Series", {"name": prefix})
	frappe.db.commit()
	try:
		yield
	finally:
		frappe.db.rollback()
		after = frappe.db.get_value("Series", prefix, "current", order_by="name")
		frappe.db.delete("Series", {"name": prefix})
		current = max(int(before or 0), int(after or 0))
		if before is not None or after is not None:
			frappe.db.sql("insert into `tabSeries` (name, current) values (%s, %s)", (prefix, current))
		frappe.db.commit()


def _clean(employees) -> None:
	frappe.db.rollback()
	frappe.db.delete("Employee Checkin", {"employee": ("in", employees)})
	for name in frappe.get_all("Leave Application", {"employee": ("in", employees)}, pluck="name"):
		for doctype, field in (
			("Comment", "reference_name"),
			("Version", "docname"),
			("DocShare", "share_name"),
			("PWA Notification", "reference_document_name"),
			("Notification Log", "document_name"),
		):
			frappe.db.delete(doctype, {field: name})
		for queued in frappe.get_all("Email Queue", {"reference_name": name}, pluck="name"):
			frappe.db.delete("Email Queue Recipient", {"parent": queued})
			frappe.db.delete("Email Queue", queued)
		frappe.db.delete("Leave Application", name)
	clean_requests(employees)
	clean_shift_requests(employees)
	frappe.db.commit()


def report() -> None:
	for scenario, results in scenarios().items():
		print(scenario)
		for r in results:
			outcome = "OK " + str(r["result"]) if r["ok"] else f"{r['status']} {r['error']}"
			print(f"  {r['user']}: {outcome} (inserts tried: {r['attempts']})")
