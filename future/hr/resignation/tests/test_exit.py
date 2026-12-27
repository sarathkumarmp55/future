import frappe
from frappe.utils import add_days, getdate, now_datetime, today

from future.hr.resignation import exit as rexit
from future.hr.resignation import flow
from future.hr.resignation.tests.utils import ResignationTestCase
from future.mobile.tests import seed

TEMPLATE = "Rsg Exit Test Template"
CLEARANCE_ROLE = "Rsg Exit Clearance"


class TestResignationExit(ResignationTestCase):
	def setUp(self):
		super().setUp()
		self.started = now_datetime()
		self.templates = []
		settings = frappe.get_single("Future HR Settings")
		settings.resignation_separation_template = None
		settings.resignation_clearance_days_before_lwd = 7
		settings.save(ignore_permissions=True)

	def tearDown(self):
		try:
			self._cleanup()
		finally:
			frappe.db.commit()  # daily() commits its steps, so whatever was deleted must be committed

	def _cleanup(self):
		frappe.set_user("Administrator")
		emps = self.employees
		names = frappe.get_all("Resignation", {"employee": ("in", emps)}, pluck="name")
		for name in names:
			frappe.db.set_value(
				"Resignation",
				name,
				{"employee_separation": None, "exit_interview": None, "full_and_final_statement": None},
			)
		for dt in ("Full and Final Statement", "Exit Interview", "Employee Separation"):
			for doc in frappe.get_all(dt, {"employee": ("in", emps)}, ["name", "docstatus"]):
				if doc.docstatus == 1:
					frappe.get_doc(dt, doc.name).cancel()
				if dt == "Employee Separation":
					project = frappe.db.get_value(dt, doc.name, "project")
					for task in frappe.get_all("Task", {"project": project}, pluck="name") if project else []:
						frappe.db.delete("ToDo", {"reference_type": "Task", "reference_name": task})
						frappe.delete_doc("Task", task, force=True, ignore_permissions=True)
				frappe.delete_doc(dt, doc.name, force=True, ignore_permissions=True)
		frappe.db.delete("Error Log", {"reference_doctype": "Resignation", "creation": (">=", self.started)})
		frappe.db.set_single_value("Future HR Settings", "resignation_separation_template", None)
		for tpl in self.templates:
			frappe.delete_doc("Employee Separation Template", tpl, force=True, ignore_permissions=True)
		super().tearDown()

	# fixtures

	def _template(self):
		# Projects User reads Task, so HRMS need not share the activity's task; a role of the test's own
		# for the role activity, so no other user of the site (demo data) is assigned
		if not frappe.db.exists("Role", CLEARANCE_ROLE):
			frappe.get_doc({"doctype": "Role", "role_name": CLEARANCE_ROLE}).insert(ignore_permissions=True)
		assignee = self._user("Tpl", ("HR User", "Projects User"))
		self._user("Tplrole", ("HR User", "Projects User", CLEARANCE_ROLE))
		doc = frappe.get_doc(
			{
				"doctype": "Employee Separation Template",
				"title": TEMPLATE,
				"company": seed.COMPANY,
				"activities": [
					{"activity_name": "Return laptop", "user": assignee, "begin_on": 0, "duration": 1},
					{"activity_name": "Clear accounts", "role": CLEARANCE_ROLE, "begin_on": 0, "duration": 1},
				],
			}
		).insert(ignore_permissions=True)
		self.templates.append(doc.name)
		settings = frappe.get_single("Future HR Settings")
		settings.resignation_separation_template = doc.name
		settings.save(ignore_permissions=True)
		return doc.name

	def _approved(self, waive=0, lwd=None, decided_at=None):
		doc = self._chain()
		frappe.set_user(self.hr_user)
		flow.start_review(doc.name)
		flow.send_for_recommendation(doc.name)
		flow.recommend(doc.name, self.rm_user, "approve", "")
		flow.recommend(doc.name, self.hod_user, "approve", "")
		frappe.set_user(self.hr_manager)
		flow.approve(doc.name, waive=waive, lwd=lwd)
		frappe.set_user("Administrator")
		if decided_at:
			frappe.db.set_value("Resignation", doc.name, "decided_at", decided_at, update_modified=False)
		return doc.name

	def _status(self, name):
		return frappe.db.get_value("Resignation", name, "status")

	def _clearance(self, **kw):
		self._template()
		name = self._approved(**kw)
		frappe.set_user(self.hr_user)
		rexit.start_clearance(name)
		frappe.set_user("Administrator")
		return name

	def _set(self, name, **fields):
		frappe.db.set_value("Resignation", name, fields, update_modified=False)

	# daily

	def test_daily_moves_approved_to_notice_next_day(self):
		old = self._approved(decided_at=add_days(now_datetime(), -1))
		rexit.daily()
		self.assertEqual(self._status(old), "Notice Period")

	def test_daily_leaves_same_day_approval(self):
		name = self._approved()
		rexit.daily()
		self.assertEqual(self._status(name), "Approved")

	def test_daily_starts_clearance_before_lwd(self):
		self._template()
		name = self._approved(lwd=add_days(today(), 7))
		self._set(name, status="Notice Period")
		rexit.daily()
		self.assertEqual(self._status(name), "Exit Clearance")
		self.assertTrue(frappe.db.get_value("Resignation", name, "employee_separation"))

	def test_daily_keeps_notice_before_window(self):
		name = self._approved(lwd=add_days(today(), 8))
		self._set(name, status="Notice Period")
		rexit.daily()
		self.assertEqual(self._status(name), "Notice Period")

	def _plain_approved(self, first):
		"""A bare Approved resignation of its own employee, decided yesterday (no review chain)."""
		doc = self._resignation(self._emp(first))
		frappe.db.set_value(
			"Resignation",
			doc.name,
			{"status": "Approved", "lwd": add_days(today(), 30), "decided_at": add_days(now_datetime(), -1)},
		)
		return doc.name

	def test_daily_continues_after_an_error(self):
		bad = self._plain_approved("Bad")
		good = self._plain_approved("Good")
		real = rexit._to_notice

		def flaky(name):
			if name == bad:
				raise frappe.ValidationError("boom")
			return real(name)

		from unittest import mock

		with mock.patch.object(rexit, "_to_notice", flaky):
			rexit.daily()
		frappe.db.rollback()  # what daily did is committed: a rollback must not undo it
		self.assertEqual(self._status(good), "Notice Period")
		self.assertEqual(self._status(bad), "Approved")

	def test_daily_survives_a_failed_savepoint_rollback(self):
		"""After a deadlock the savepoint is gone and rolling back to it raises: the run goes on."""
		from unittest import mock

		bad = self._plain_approved("Bad")
		real = rexit._to_notice
		full = []

		def flaky(name):
			if name == bad:
				raise frappe.QueryDeadlockError("deadlock")
			return real(name)

		def rollback(save_point=None, **kwargs):
			if save_point:
				raise frappe.db.InternalError("SAVEPOINT does not exist")
			full.append(1)  # recorded, not run: the test's own fixtures are not committed

		with (
			mock.patch.object(rexit, "_to_notice", flaky),
			mock.patch.object(frappe.db, "rollback", rollback),
			mock.patch.object(frappe.db, "commit"),
		):
			rexit.daily()
		self.assertEqual(full, [1])
		self.assertTrue(
			frappe.db.exists("Error Log", {"reference_name": bad, "creation": (">=", self.started)})
		)

	# start clearance

	def test_start_clearance_creates_separation_and_exit_interview(self):
		self._template()
		name = self._approved()
		frappe.set_user(self.hr_user)
		out = rexit.start_clearance(name)
		frappe.set_user("Administrator")
		self.assertEqual(out["status"], "Exit Clearance")
		sep = frappe.get_doc("Employee Separation", out["employee_separation"])
		self.assertEqual(sep.docstatus, 1)
		# HRMS starts each task on boarding_begins_on + begin_on: the day clearance starts
		self.assertEqual(getdate(sep.boarding_begins_on), getdate(today()))
		self.assertEqual(len(sep.activities), 2)
		self.assertTrue(all(a.task for a in sep.activities))
		self.assertEqual(frappe.db.count("Task", {"project": sep.project}), 2)
		self.assertNotIn("message", out)
		interview = frappe.get_doc("Exit Interview", out["exit_interview"])
		self.assertEqual(interview.docstatus, 0)
		self.assertEqual(getdate(interview.date), getdate(out["lwd"]))
		self.assertIn("exit clearance", " ".join(self._notes(self.emp_user, name)).lower())
		rows = rexit.clearance_tasks(name)
		self.assertEqual({r["activity"] for r in rows}, {"Return laptop", "Clear accounts"})
		self.assertTrue(all(r["status"] == "Open" for r in rows))

	def test_start_clearance_links_existing_separation(self):
		self._template()
		name = self._approved()
		emp = frappe.db.get_value("Resignation", name, "employee")
		sep = frappe.get_doc(
			{
				"doctype": "Employee Separation",
				"employee": emp,
				"company": seed.COMPANY,
				"boarding_begins_on": today(),
			}
		).insert(ignore_permissions=True)
		frappe.set_user(self.hr_user)
		out = rexit.start_clearance(name)
		frappe.set_user("Administrator")
		self.assertEqual(out["employee_separation"], sep.name)
		self.assertEqual(frappe.db.count("Employee Separation", {"employee": emp}), 1)

	def _old_separation(self, emp):
		"""A completed separation from an earlier exit of the same employee, made a year ago."""
		sep = frappe.get_doc(
			{
				"doctype": "Employee Separation",
				"employee": emp,
				"company": seed.COMPANY,
				"boarding_begins_on": add_days(today(), -365),
				"boarding_status": "Completed",
			}
		).insert(ignore_permissions=True)
		past = add_days(now_datetime(), -365)
		frappe.db.sql("update `tabEmployee Separation` set creation=%s where name=%s", (past, sep.name))
		frappe.db.set_value("Employee", emp, "relieving_date", add_days(today(), -365))
		interview = frappe.get_doc(
			{
				"doctype": "Exit Interview",
				"employee": emp,
				"company": seed.COMPANY,
				"date": add_days(today(), -365),
				"status": "Completed",
			}
		).insert(ignore_permissions=True)
		frappe.db.sql("update `tabExit Interview` set creation=%s where name=%s", (past, interview.name))
		frappe.db.set_value("Employee", emp, "relieving_date", None)
		return sep.name, interview.name

	def test_start_clearance_ignores_earlier_exit(self):
		self._template()
		name = self._approved()
		emp = frappe.db.get_value("Resignation", name, "employee")
		old_sep, old_interview = self._old_separation(emp)
		frappe.set_user(self.hr_user)
		out = rexit.start_clearance(name)
		frappe.set_user("Administrator")
		self.assertNotEqual(out["employee_separation"], old_sep)
		self.assertFalse(out["exit_interview"])  # HRMS allows one open interview: the old one is not linked
		self.assertEqual(frappe.db.count("Employee Separation", {"employee": emp}), 2)

	def _cancel_separation(self, name):
		sep = frappe.db.get_value("Resignation", name, "employee_separation")
		frappe.get_doc("Employee Separation", sep).cancel()
		return sep

	def test_cancelled_separation_restarts_clearance(self):
		name = self._clearance(lwd=today())
		old = self._cancel_separation(name)
		frappe.set_user(self.hr_manager)
		with self.assertRaises(frappe.ValidationError):
			rexit.mark_relieved(name)  # an empty clearance is not a done one
		from future.hr.resignation import desk

		self.assertTrue(desk.form_state(name)["can_restart_clearance"])
		frappe.set_user(self.hr_user)
		out = rexit.start_clearance(name)
		self.assertEqual(out["status"], "Exit Clearance")
		self.assertNotEqual(out["employee_separation"], old)
		self.assertEqual(
			frappe.db.get_value("Employee Separation", out["employee_separation"], "docstatus"), 1
		)
		self.assertEqual(len(rexit.clearance_tasks(name)), 2)
		self._complete_tasks(name)
		frappe.set_user(self.hr_manager)
		self.assertFalse(desk.form_state(name)["can_restart_clearance"])
		self.assertEqual(rexit.mark_relieved(name)["status"], "Relieved")

	def test_cancelled_separation_relinks_a_newer_one(self):
		name = self._clearance(lwd=today())
		self._cancel_separation(name)
		emp = frappe.db.get_value("Resignation", name, "employee")
		newer = frappe.get_doc(
			{
				"doctype": "Employee Separation",
				"employee": emp,
				"company": seed.COMPANY,
				"boarding_begins_on": today(),
			}
		).insert(ignore_permissions=True)
		frappe.set_user(self.hr_user)
		self.assertEqual(rexit.clearance_tasks(name), [])
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("Resignation", name, "employee_separation"), newer.name)
		self.assertFalse(rexit.needs_new_separation(frappe.get_doc("Resignation", name)))

	def test_start_clearance_refused_in_clearance_while_separation_lives(self):
		name = self._clearance()
		frappe.set_user(self.hr_user)
		with self.assertRaises(frappe.ValidationError):
			rexit.start_clearance(name)

	def test_start_clearance_without_template_returns_message(self):
		name = self._approved()
		frappe.set_user(self.hr_user)
		out = rexit.start_clearance(name)
		frappe.set_user("Administrator")
		self.assertIn("No clearance activities were recorded for this employee.", self._warnings(name))
		self.assertEqual(out["message"], f"Add clearance activities to {out['employee_separation']}")
		self.assertEqual(
			frappe.db.get_value("Employee Separation", out["employee_separation"], "docstatus"), 1
		)
		self.assertEqual(out["status"], "Exit Clearance")

	def _warnings(self, name):
		frappe.set_user(self.hr_manager)
		try:
			return rexit.relieve_warnings(frappe.get_doc("Resignation", name))
		finally:
			frappe.set_user("Administrator")

	def test_start_clearance_refused_on_own_resignation(self):
		name = self._approved()
		frappe.get_doc("User", self.emp_user).add_roles("HR User")
		frappe.set_user(self.emp_user)
		with self.assertRaises(frappe.PermissionError):
			rexit.start_clearance(name)

	def test_start_clearance_needs_hr_and_right_status(self):
		name = self._approved()
		frappe.set_user(self.emp_user)
		with self.assertRaises(frappe.PermissionError):
			rexit.start_clearance(name)
		frappe.set_user(self.hr_user)
		rexit.start_clearance(name)
		with self.assertRaises(frappe.ValidationError):
			rexit.start_clearance(name)

	def test_waive_goes_straight_to_clearance(self):
		self._template()
		name = self._approved(waive=1)
		self.assertEqual(self._status(name), "Exit Clearance")
		self.assertTrue(frappe.db.get_value("Resignation", name, "employee_separation"))
		self.assertTrue(frappe.db.get_value("Resignation", name, "exit_interview"))

	def test_warnings_preview_in_exit_clearance(self):
		doc = self._chain()
		frappe.set_user(self.hr_user)
		flow.start_review(doc.name)
		frappe.set_user(self.hr_manager)
		flow.approve(doc.name)
		self.assertEqual(self._form_state(self.hr_manager, doc.name)["warnings_preview"], [])
		frappe.set_user(self.hr_user)
		rexit.start_clearance(doc.name)
		frappe.set_user("Administrator")
		state = self._form_state(self.hr_manager, doc.name)
		self.assertIn("Full and Final Statement is not made.", state["warnings_preview"])
		self.assertIn("Exit interview is not submitted.", state["warnings_preview"])
		self.assertEqual(self._form_state(self.hr_user, doc.name)["warnings_preview"], [])

	def _form_state(self, user, name):
		from future.hr.resignation import desk

		frappe.set_user(user)
		try:
			return desk.form_state(name)
		finally:
			frappe.set_user("Administrator")

	# relieve

	def test_relieve_before_lwd_refused(self):
		name = self._clearance()
		frappe.set_user(self.hr_manager)
		with self.assertRaises(frappe.ValidationError):
			rexit.mark_relieved(name)
		self.assertEqual(self._status(name), "Exit Clearance")

	def test_relieve_with_open_task_refused(self):
		name = self._clearance(lwd=today())
		frappe.set_user(self.hr_manager)
		with self.assertRaises(frappe.ValidationError):
			rexit.mark_relieved(name)

	def _complete_tasks(self, name, status="Completed"):
		for row in rexit.clearance_tasks(name):
			frappe.db.set_value("Task", row["task"], "status", status)

	def test_relieve_sets_employee_left_and_warns_without_fnf(self):
		name = self._clearance(lwd=today())
		self._complete_tasks(name)
		frappe.set_user(self.hr_manager)
		out = rexit.mark_relieved(name)
		frappe.set_user("Administrator")
		self.assertEqual(out["status"], "Relieved")
		emp = frappe.db.get_value("Resignation", name, "employee")
		self.assertEqual(frappe.db.get_value("Employee", emp, "status"), "Left")
		self.assertEqual(getdate(frappe.db.get_value("Employee", emp, "relieving_date")), getdate(today()))
		self.assertTrue(all(isinstance(w, str) for w in out["warnings"]))
		self.assertEqual(len(out["warnings"]), 2)

	def test_relieve_blocked_while_subordinates_report(self):
		name = self._clearance(lwd=today())
		self._complete_tasks(name)
		emp = frappe.db.get_value("Resignation", name, "employee")
		self._emp("Sub", reports_to=emp)
		frappe.set_user(self.hr_manager)
		with self.assertRaises(frappe.ValidationError):
			rexit.mark_relieved(name)
		frappe.set_user("Administrator")
		self.assertEqual(self._status(name), "Exit Clearance")
		self.assertEqual(frappe.db.get_value("Employee", emp, "status"), "Active")

	def test_create_fnf_only_after_approval(self):
		doc = self._chain()
		frappe.set_user(self.hr_manager)
		with self.assertRaises(frappe.ValidationError):
			rexit.create_fnf(doc.name)

	def test_relieve_accepts_cancelled_tasks_and_needs_manager(self):
		name = self._clearance(lwd=today())
		self._complete_tasks(name, "Cancelled")
		frappe.set_user(self.hr_user)
		with self.assertRaises(frappe.PermissionError):
			rexit.mark_relieved(name)
		frappe.set_user(self.hr_manager)
		self.assertEqual(rexit.mark_relieved(name)["status"], "Relieved")

	# F&F

	def _fnf(self, name):
		frappe.set_user(self.hr_manager)
		data = rexit.create_fnf(name)
		frappe.set_user("Administrator")
		self.assertEqual(data["doctype"], "Full and Final Statement")
		self.assertTrue(data.get("__islocal"))
		self.assertFalse(data.get("name") and not data["name"].startswith("new-"))
		return frappe.get_doc(data)

	def _settle(self, fnf):
		for table in ("payables", "receivables"):
			for row in fnf.get(table):
				row.status = "Settled"
		fnf.save(ignore_permissions=True)

	def test_sync_fnf_sets_status(self):
		name = self._clearance(lwd=today())
		emp = frappe.db.get_value("Resignation", name, "employee")
		fnf = self._fnf(name)
		self.assertEqual(fnf.employee, emp)
		self.assertEqual(getdate(fnf.transaction_date), getdate(today()))
		fnf.insert(ignore_permissions=True)
		row = frappe.db.get_value("Resignation", name, ["full_and_final_statement", "fnf_status"], as_dict=1)
		self.assertEqual(row.full_and_final_statement, fnf.name)
		self.assertEqual(row.fnf_status, "Draft")
		self._settle(fnf)
		fnf.submit()
		self.assertEqual(frappe.db.get_value("Resignation", name, "fnf_status"), "Unpaid")
		fnf.db_set("status", "Paid")
		fnf.reload()
		rexit.sync_fnf(fnf)
		self.assertEqual(frappe.db.get_value("Resignation", name, "fnf_status"), "Paid")
		fnf.cancel()
		self.assertEqual(frappe.db.get_value("Resignation", name, "fnf_status"), "Cancelled")

	def test_fnf_paid_via_db_set_is_shown(self):
		name = self._clearance(lwd=today())
		fnf = self._fnf(name)
		fnf.insert(ignore_permissions=True)
		res = frappe.get_doc("Resignation", name)
		self.assertEqual(rexit.fnf_status_of(res), "Draft")
		self._settle(fnf)
		fnf.submit()
		fnf.db_set("status", "Paid")  # HRMS does this from a Journal Entry: no doc event
		self.assertEqual(rexit.fnf_status_of(res), "Paid")
		res.run_method("onload")
		self.assertEqual(res.fnf_status, "Paid")
		self.assertEqual(rexit.fnf_status_of(frappe.get_doc("Resignation", self._approved_other())), None)

	def _approved_other(self):
		return self._plain_approved("Other")

	def test_fnf_saved_after_relieving_is_linked(self):
		name = self._clearance(lwd=today())
		self._complete_tasks(name)
		frappe.set_user(self.hr_manager)
		rexit.mark_relieved(name)
		fnf = self._fnf(name)
		fnf.insert(ignore_permissions=True)
		row = frappe.db.get_value("Resignation", name, ["full_and_final_statement", "fnf_status"], as_dict=1)
		self.assertEqual(row.full_and_final_statement, fnf.name)
		self.assertEqual(row.fnf_status, "Draft")

	def test_sync_fnf_ignores_older_resignation(self):
		emp = self._emp("Rehire")
		old = self._resignation(emp)
		frappe.db.set_value("Resignation", old.name, "status", "Relieved")
		new = self._resignation(emp)
		frappe.db.set_value("Resignation", new.name, {"status": "Exit Clearance", "lwd": today()})
		frappe.db.set_value("Employee", emp, "relieving_date", today())
		first = frappe.get_doc(
			{
				"doctype": "Full and Final Statement",
				"employee": emp,
				"company": seed.COMPANY,
				"transaction_date": today(),
			}
		).insert(ignore_permissions=True)
		self.assertEqual(frappe.db.get_value("Resignation", new.name, "full_and_final_statement"), first.name)
		second = frappe.get_doc(
			{
				"doctype": "Full and Final Statement",
				"employee": emp,
				"company": seed.COMPANY,
				"transaction_date": today(),
			}
		).insert(ignore_permissions=True)
		self.assertEqual(frappe.db.get_value("Resignation", new.name, "full_and_final_statement"), first.name)
		self.assertFalse(frappe.db.get_value("Resignation", old.name, "full_and_final_statement"))
		self.assertNotEqual(first.name, second.name)

	def test_sync_fnf_without_open_resignation_does_nothing(self):
		emp = self._emp("Solo")
		fnf = frappe.new_doc("Full and Final Statement")
		fnf.employee = emp
		rexit.sync_fnf(fnf)  # no resignation: must not raise

	def test_relieve_warning_clears_when_fnf_paid(self):
		name = self._clearance(lwd=today())
		self._complete_tasks(name)
		fnf = self._fnf(name)
		fnf.insert(ignore_permissions=True)
		self._settle(fnf)
		fnf.submit()
		fnf.db_set("status", "Paid")
		fnf.reload()
		rexit.sync_fnf(fnf)
		frappe.set_user(self.hr_manager)
		out = rexit.mark_relieved(name)
		self.assertEqual(len(out["warnings"]), 1)  # only the exit interview is open

	# documents

	def test_issue_document_only_when_relieved(self):
		name = self._clearance(lwd=today())
		frappe.set_user(self.hr_manager)
		with self.assertRaises(frappe.ValidationError):
			rexit.issue_document(name, "relieving_letter")
		self._complete_tasks(name)
		rexit.mark_relieved(name)
		with self.assertRaises(frappe.ValidationError):
			rexit.issue_document(name, "nonsense")
		out = rexit.issue_document(name, "relieving_letter")
		self.assertEqual(out["relieving_letter_issued"], 1)
		self.assertEqual(out["experience_certificate_issued"], 0)
		out = rexit.issue_document(name, "experience_certificate")
		self.assertEqual(out["experience_certificate_issued"], 1)
		self.assertIn("relieving letter", " ".join(self._notes(self.emp_user, name)).lower())
		frappe.set_user(self.hr_user)
		with self.assertRaises(frappe.PermissionError):
			rexit.issue_document(name, "relieving_letter")

	def test_print_formats_render(self):
		name = self._approved()
		emp_name = frappe.db.get_value("Resignation", name, "employee_name")
		for fmt in rexit.PRINT_FORMATS.values():
			html = frappe.get_print("Resignation", name, fmt)
			self.assertIn(emp_name, html)
