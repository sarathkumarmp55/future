"""The Future Connect resignation endpoints (connect.resignation): policy, submit, mine, clarification
answers and the issued documents. Every user, employee, file and resignation is the test's own."""

import json
from unittest import mock

import frappe
from frappe.utils import add_days, add_to_date, today

from future.hr.resignation import exit as exit_flow
from future.hr.resignation import flow
from future.hr.resignation.tests.utils import SETTINGS, ResignationTestCase
from future.mobile.connect import resignation as api

DICT_KEYS = {
	"name",
	"status",
	"resignation_date",
	"proposed_lwd",
	"reason",
	"letter",
	"notice_days",
	"lwd",
	"notice_waived",
	"hr_remark",
	"stages",
	"clarifications",
	"clearance",
	"fnf_status",
	"documents",
}
STAGES = [
	"Submitted",
	"Under Review",
	"Pending Approval",
	"Approved",
	"Notice Period",
	"Exit Clearance",
	"Relieved",
]


class TestConnectResignation(ResignationTestCase):
	def setUp(self):
		super().setUp()
		self.files = []
		self._enable(1)
		self._org()

	def tearDown(self):
		frappe.set_user("Administrator")
		for name in self.files:
			frappe.delete_doc("File", name, force=True, ignore_permissions=True)
		super().tearDown()

	def _enable(self, value):
		settings = frappe.get_single(SETTINGS)
		settings.resignation_enabled = value
		settings.save(ignore_permissions=True)

	def _letter(self, owner):
		doc = frappe.get_doc(
			{"doctype": "File", "file_name": f"rsg-{owner}-{len(self.files)}.txt", "content": b"I resign"}
		)
		doc.insert(ignore_permissions=True)
		frappe.db.set_value("File", doc.name, "owner", owner, update_modified=False)
		self.files.append(doc.name)
		return doc.file_url

	def _submit(self, **kwargs):
		frappe.set_user(self.emp_user)
		args = {
			"resignation_date": today(),
			"proposed_lwd": add_days(today(), 30),
			"reason": "Moving abroad",
			**kwargs,
		}
		return api.submit(**args)

	def _to_pending_approval(self, name):
		frappe.set_user(self.hr_user)
		flow.start_review(name)
		flow.send_for_recommendation(name)
		flow.recommend(name, self.rm_user, "approve", "Good")
		flow.recommend(name, self.hod_user, "approve", "Fine")

	# policy

	def test_policy_disabled(self):
		self._enable(0)
		frappe.set_user(self.emp_user)
		out = api.policy()
		self.assertFalse(out["enabled"])
		self.assertIsNone(out["open"])

	def test_policy_shows_notice_days(self):
		frappe.set_user(self.emp_user)
		out = api.policy()
		self.assertTrue(out["enabled"])
		self.assertEqual(out["notice_days"], 30)
		frappe.set_user(self.hod_user)
		self.assertEqual(api.policy()["notice_days"], 90)

	def test_policy_shows_open_resignation(self):
		out = self._submit()
		frappe.set_user(self.emp_user)
		self.assertEqual(api.policy()["open"]["name"], out["name"])

	# submit

	def test_submit_creates_and_notifies_hr(self):
		letter = self._letter(self.emp_user)
		out = self._submit(letter=letter)
		self.assertEqual(set(out), DICT_KEYS)
		self.assertEqual(out["status"], "Submitted")
		self.assertEqual(out["letter"], letter)
		self.assertEqual(out["reason"], "Moving abroad")
		self.assertEqual([s["status"] for s in out["stages"]], STAGES)
		self.assertEqual(out["stages"][0]["state"], "current")
		message = f"{frappe.db.get_value('Employee', self.emp, 'employee_name')} submitted a resignation."
		for user in (self.hr_manager, self.hr_user):
			self.assertIn(message, self._notes(user, out["name"]))

	def test_submit_refused_when_disabled(self):
		self._enable(0)
		with self.assertRaises(frappe.ValidationError):
			self._submit()
		self.assertFalse(frappe.db.exists("Resignation", {"employee": self.emp}))

	def test_submit_refuses_someone_elses_file(self):
		letter = self._letter(self.hr_user)
		with self.assertRaises(frappe.ValidationError):
			self._submit(letter=letter)
		self.assertFalse(frappe.db.exists("Resignation", {"employee": self.emp}))

	def test_submit_twice_one_open(self):
		self._submit()
		with self.assertRaises(frappe.ValidationError):
			self._submit()
		self.assertEqual(frappe.db.count("Resignation", {"employee": self.emp}), 1)

	def test_submit_locks_the_employee_row(self):
		real = frappe.db.get_value
		locked = []

		def spy(*args, **kwargs):
			if args and args[0] == "Employee" and kwargs.get("for_update"):
				locked.append(args[1])
			return real(*args, **kwargs)

		with mock.patch.object(frappe.db, "get_value", spy):
			self._submit()
		self.assertIn(self.emp, locked)

	# mine

	def test_mine_hides_rm_hod_remarks(self):
		out = self._submit()
		frappe.set_user(self.hr_user)
		flow.start_review(out["name"])
		flow.send_for_recommendation(out["name"])
		flow.recommend(out["name"], self.rm_user, "reject", "rm-secret-remark")
		frappe.set_user(self.emp_user)
		mine = api.mine()
		text = json.dumps(mine, default=str)
		self.assertNotIn("rm-secret-remark", text)
		for key in ("rm_remark", "hod_remark", "rm_user", "hod_user", "rm_recommendation"):
			self.assertNotIn(key, text)
		self.assertEqual(len(mine), 1)
		self.assertEqual(set(mine[0]), DICT_KEYS)

	def test_mine_newest_first(self):
		first = self._resignation(self.emp)
		frappe.db.set_value("Resignation", first.name, "status", "Rejected")
		second = self._resignation(self.emp)
		frappe.set_user(self.emp_user)
		self.assertEqual([r["name"] for r in api.mine()], [second.name, first.name])

	def test_stages_for_rejected(self):
		out = self._submit()
		self._to_pending_approval(out["name"])
		frappe.set_user(self.hr_manager)
		flow.reject(out["name"], "Cannot spare you")
		frappe.set_user(self.emp_user)
		stages = api.mine()[0]["stages"]
		self.assertEqual(
			[(s["status"], s["state"]) for s in stages],
			[
				("Submitted", "done"),
				("Under Review", "done"),
				("Pending Approval", "done"),
				("Rejected", "current"),
			],
		)
		self.assertTrue(stages[0]["at"])

	def test_stages_follow_the_status(self):
		out = self._submit()
		frappe.set_user(self.emp_user)
		stages = api.mine()[0]["stages"]
		self.assertEqual(stages[0]["state"], "current")
		self.assertTrue(all(s["state"] == "todo" for s in stages[1:]))
		self._to_pending_approval(out["name"])
		frappe.set_user(self.emp_user)
		states = [s["state"] for s in api.mine()[0]["stages"]]
		self.assertEqual(states, ["done", "done", "current", "todo", "todo", "todo", "todo"])

	def test_stages_skip_waived_notice(self):
		name = self._submit()["name"]
		self._to_pending_approval(name)
		frappe.set_user(self.hr_manager)
		flow.approve(name, waive=1)
		frappe.set_user(self.emp_user)
		stages = api.mine()[0]["stages"]
		self.assertEqual(
			[s["state"] for s in stages], ["done", "done", "done", "done", "skipped", "current", "todo"]
		)
		self.assertIsNone(stages[4]["at"])

	def test_stages_skip_pending_approval_when_approved_from_review(self):
		name = self._submit()["name"]
		frappe.set_user(self.hr_user)
		flow.start_review(name)
		frappe.set_user(self.hr_manager)
		flow.approve(name)
		frappe.set_user(self.emp_user)
		states = [s["state"] for s in api.mine()[0]["stages"]]
		self.assertEqual(states, ["done", "done", "skipped", "current", "todo", "todo", "todo"])

	def test_stages_for_rejected_from_review(self):
		name = self._submit()["name"]
		frappe.set_user(self.hr_user)
		flow.start_review(name)
		frappe.set_user(self.hr_manager)
		flow.reject(name, "Cannot spare you")
		frappe.set_user(self.emp_user)
		self.assertEqual(
			[s["status"] for s in api.mine()[0]["stages"]], ["Submitted", "Under Review", "Rejected"]
		)

	def test_stages_ignore_versions_of_a_deleted_namesake(self):
		name = self._submit()["name"]
		creation = frappe.db.get_value("Resignation", name, "creation")
		stale = frappe.get_doc(
			{
				"doctype": "Version",
				"ref_doctype": "Resignation",
				"docname": name,
				"data": json.dumps({"changed": [["status", "Submitted", "Approved"]]}),
			}
		).insert(ignore_permissions=True)
		frappe.db.sql(
			"update `tabVersion` set creation=%s where name=%s",
			(add_to_date(creation, days=-30), stale.name),
		)
		try:
			frappe.set_user(self.emp_user)
			stages = {s["status"]: s for s in api.mine()[0]["stages"]}
			self.assertIsNone(stages["Approved"]["at"])
		finally:
			frappe.set_user("Administrator")
			frappe.delete_doc("Version", stale.name, force=True, ignore_permissions=True)

	# clarification

	def test_answer_clarification_via_api(self):
		out = self._submit()
		frappe.set_user(self.hr_user)
		flow.start_review(out["name"])
		flow.request_clarification(out["name"], "Is there a counter offer?")
		frappe.set_user(self.emp_user)
		row = api.mine()[0]["clarifications"][0]
		self.assertEqual(row["question"], "Is there a counter offer?")
		self.assertIsNone(row["answer"])
		after = api.answer_clarification(out["name"], row["row"], "No")
		self.assertEqual(after["clarifications"][0]["answer"], "No")
		self.assertTrue(after["clarifications"][0]["answered_at"])

	# documents

	def _relieved_with_documents(self):
		"""Relieved through the real flow (the employee is then Left), the relieving letter issued."""
		name = self._submit()["name"]
		self._to_pending_approval(name)
		frappe.set_user(self.hr_manager)
		flow.approve(name, lwd=today())
		exit_flow.start_clearance(name)  # no template: no activities, relieving only warns
		exit_flow.mark_relieved(name)
		exit_flow.issue_document(name, "relieving_letter")
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("Employee", self.emp, "status"), "Left")
		return name

	def test_relieved_employee_sees_outcome_and_letter(self):
		name = self._relieved_with_documents()
		frappe.set_user(self.emp_user)
		mine = api.mine()
		self.assertEqual(mine[0]["name"], name)
		self.assertEqual(mine[0]["status"], "Relieved")
		self.assertEqual(
			(mine[0]["stages"][-1]["status"], mine[0]["stages"][-1]["state"]), ("Relieved", "current")
		)
		policy = api.policy()
		self.assertFalse(policy["enabled"])  # a relieved employee cannot resign again
		self.assertIsNone(policy["open"])
		with mock.patch("frappe.get_print", return_value=b"%PDF-1.4 stub"):
			api.document(name, "relieving_letter")
		self.assertEqual(frappe.local.response.filename, "Relieving Letter.pdf")
		# the other endpoints still need an active employee
		with self.assertRaises(frappe.PermissionError):
			self._submit()

	def test_left_employee_without_relieved_resignation_refused(self):
		frappe.db.set_value("Employee", self.emp, "status", "Left")
		frappe.set_user(self.emp_user)
		for call in (api.mine, api.policy):
			with self.assertRaises(frappe.PermissionError):
				call()

	def test_document_refused_before_relieved(self):
		name = self._submit()["name"]
		frappe.db.set_value("Resignation", name, {"status": "Notice Period", "relieving_letter_issued": 1})
		frappe.set_user(self.emp_user)
		with mock.patch("frappe.get_print", return_value=b"%PDF-1.4 stub") as render:
			with self.assertRaises(frappe.PermissionError):
				api.document(name, "relieving_letter")
		render.assert_not_called()

	def test_document_not_issued_403(self):
		name = self._relieved_with_documents()
		frappe.set_user(self.emp_user)
		with self.assertRaises(frappe.PermissionError):
			api.document(name, "experience_certificate")
		with self.assertRaises(frappe.PermissionError):
			api.document(name, "nonsense")
		docs = {d["kind"]: d for d in api.mine()[0]["documents"]}
		self.assertEqual(docs["relieving_letter"]["label"], "Relieving Letter")
		self.assertTrue(docs["relieving_letter"]["issued"])
		self.assertFalse(docs["experience_certificate"]["issued"])

	def test_document_issued_returns_pdf(self):
		name = self._relieved_with_documents()
		frappe.set_user(self.emp_user)
		# wkhtmltopdf here cannot resolve the test site's host name (it fetches the print assets from
		# it), so the render is stubbed; the endpoint's own work is the permission and the response
		with mock.patch("frappe.get_print", return_value=b"%PDF-1.4 stub") as render:
			api.document(name, "relieving_letter")
		self.assertEqual(render.call_args.args, ("Resignation", name))
		self.assertEqual(render.call_args.kwargs["print_format"], "Relieving Letter")
		self.assertTrue(render.call_args.kwargs["as_pdf"])
		self.assertTrue(frappe.local.response.filecontent.startswith(b"%PDF"))
		self.assertEqual(frappe.local.response.filename, "Relieving Letter.pdf")
		self.assertEqual(frappe.local.response.type, "download")

	def test_other_employee_cannot_read(self):
		name = self._relieved_with_documents()
		other_user = self._user("Other")
		self._emp("Other", other_user)
		for user in (other_user, self.rm_user, self.hod_user, self.hr_manager):
			frappe.set_user(user)
			if user == self.hr_manager:
				continue  # HR has no employee: connect_api itself refuses
			with self.assertRaises(frappe.PermissionError):
				api.document(name, "relieving_letter")
		frappe.set_user(other_user)
		self.assertEqual(api.mine(), [])
		frappe.set_user(self.hr_manager)
		with self.assertRaises(frappe.PermissionError):
			api.document(name, "relieving_letter")
