from unittest import mock

import frappe

from future.hr.performance import permissions, policy, scoring
from future.hr.performance.tests.utils import (
	DESIGNATION,
	FIELDS,
	SETTINGS,
	PerformanceTestCase,
	demo_rows,
)


class TestScoring(PerformanceTestCase):
	def test_score_demo_values(self):
		self.assertEqual(scoring.score(4, 15), 12.0)
		self.assertEqual(scoring.score(5, 15), 15.0)
		self.assertEqual(scoring.score(3, 25), 15.0)
		self.assertEqual(scoring.score(None, 15), 0)
		self.assertEqual(scoring.score(0, 15), 0)
		self.assertEqual(scoring.score(3, 10), 6.0)

	def test_totals_match_demo(self):
		totals = scoring.totals(demo_rows(), 50)
		self.assertEqual(
			totals,
			{
				"self_quantitative": 84.0,
				"self_qualitative": 88.0,
				"self_overall": 86.0,
				"appraiser_quantitative": 72.0,
				"appraiser_qualitative": 75.0,
				"appraiser_overall": 73.5,
			},
		)
		# unrated rows score 0
		unrated = scoring.totals(demo_rows(rated=False), 50)
		self.assertEqual(set(unrated.values()), {0})

	def test_overall_uses_setting(self):
		self.assertEqual(scoring.totals(demo_rows(), 60)["self_overall"], 85.6)
		# the appraisal computes with the setting
		self._org()
		self.set_settings(appraisal_quantitative_weight=60)
		doc = self._appraisal(self.emp, rows=demo_rows())
		self.assertEqual(doc.self_overall, 85.6)
		self.assertEqual(doc.appraiser_overall, 73.2)
		self.assertEqual(doc.rows[0].self_score, 12.0)
		self.assertEqual(doc.rows[0].appraiser_score, 9.0)

	def test_template_weights_must_total_100(self):
		rows = [
			{"section": "Quantitative", "indicator": "A", "weight": 60},
			{"section": "Quantitative", "indicator": "B", "weight": 30},
		]
		with self.assertRaisesRegex(frappe.ValidationError, "Quantitative.*100"):
			self._template("Short", rows=rows)
		rows[1]["weight"] = 40
		rows.append({"section": "Qualitative", "indicator": "C", "weight": 99.5})
		with self.assertRaisesRegex(frappe.ValidationError, "Qualitative.*100"):
			self._template("Short Qual", rows=rows)
		rows[2]["weight"] = 100
		self.assertTrue(self._template("Fine", rows=rows).name)
		# a template needs both sections: the overall score weighs both
		with self.assertRaisesRegex(frappe.ValidationError, "Qualitative.*both sections"):
			self._template("Quant Only", rows=rows[:2], designations=())
		with self.assertRaisesRegex(frappe.ValidationError, "Quantitative.*both sections"):
			self._template("Qual Only", rows=rows[2:], designations=())

	def test_designation_in_two_templates_refused(self):
		first = self._template("First")
		with self.assertRaisesRegex(frappe.ValidationError, DESIGNATION):
			self._template("Second")
		# a disabled template may share it, but cannot be enabled while the first is
		second = self._template("Second Off", enabled=0)
		second.enabled = 1
		with self.assertRaisesRegex(frappe.ValidationError, DESIGNATION):
			second.save(ignore_permissions=True)
		self.assertEqual(policy.template_for(DESIGNATION), first.name)
		first.enabled = 0
		first.save(ignore_permissions=True)
		self.assertIsNone(policy.template_for(DESIGNATION))
		second.reload()
		second.enabled = 1
		second.save(ignore_permissions=True)
		self.assertEqual(policy.template_for(DESIGNATION), second.name)

	def test_appraiser_for_rm_then_hod_then_none(self):
		self._org()
		# the RM first
		self.assertEqual(policy.appraiser_for(self.emp), self.rm_emp)
		# no RM: the HOD, walking up from a department without one
		frappe.db.set_value("Employee", self.emp, "reports_to", None)
		self.assertEqual(policy.appraiser_for(self.emp), self.hod_emp)
		# the HOD is never their own appraiser; nobody above them
		self.assertIsNone(policy.appraiser_for(self.hod_emp))
		# no department and no RM
		self.assertIsNone(policy.appraiser_for(self.rm_emp))
		self.assertIsNone(policy.appraiser_for("No Such Employee"))
		# only an Active RM or HOD: an inactive one is passed over (the walk goes on up)
		frappe.db.set_value("Employee", self.emp, "reports_to", self.rm_emp)
		frappe.db.set_value("Employee", self.rm_emp, "status", "Left")
		self.assertEqual(policy.appraiser_for(self.emp), self.hod_emp)
		frappe.db.set_value("Employee", self.hod_emp, "status", "Inactive")
		self.assertIsNone(policy.appraiser_for(self.emp))

	def test_raw_status_write_refused_without_flow(self):
		self._org()
		with self.assertRaisesRegex(frappe.ValidationError, "Not Started"):
			frappe.get_doc(
				{
					"doctype": "Performance Appraisal",
					"employee": self.emp,
					"appraisal_cycle": self.cycle,
					"status": "Completed",
				}
			).insert(ignore_permissions=True)
		doc = self._appraisal(self.emp)
		self.assertEqual(doc.status, "Not Started")
		self.assertTrue(doc.name.startswith("PA-"))
		for change in (
			lambda d: d.set("status", "Completed"),
			lambda d: d.rows[0].set("self_rating", 4),
			lambda d: d.set("self_overall", 90),
			lambda d: d.set("employee", self.other_emp),
		):
			fresh = frappe.get_doc("Performance Appraisal", doc.name)
			change(fresh)
			with self.assertRaises(frappe.ValidationError):
				fresh.save(ignore_permissions=True)
		# other fields save normally; the flow may change the rest
		fresh = frappe.get_doc("Performance Appraisal", doc.name)
		fresh.hr_remarks = "Noted"
		fresh.save(ignore_permissions=True)
		fresh.flags.from_flow = True
		fresh.status = "Self Submitted"
		fresh.rows[0].self_rating = 4
		fresh.save(ignore_permissions=True)
		self.assertEqual(fresh.self_quantitative, 12.0)
		# a rating outside 1-5 is refused even from the flow
		fresh.rows[0].self_rating = 6
		with self.assertRaises(frappe.ValidationError):
			fresh.save(ignore_permissions=True)
		# one per employee per cycle
		with self.assertRaises(frappe.ValidationError):
			self._appraisal(self.emp)

	def _visible(self, user, names):
		cond = permissions.query_conditions(user) or "1=1"
		return set(
			frappe.db.sql_list(
				f"select name from `tabPerformance Appraisal` where name in %s and ({cond})", (tuple(names),)
			)
		)

	def _can(self, user, name, ptype="read"):
		return bool(frappe.has_permission("Performance Appraisal", ptype, doc=name, user=user))

	def _move(self, doc, status):
		doc.reload()
		doc.flags.from_flow = True
		doc.status = status
		doc.save(ignore_permissions=True)

	def test_permissions_employee_own_appraiser_hod_hr(self):
		self._org()
		# scope only here; the appraisee's own view before Completed is test_own_appraisal_hidden_until_completed
		self.set_settings(appraisal_show_appraiser_before_completed=1)
		mine = self._appraisal(self.emp, appraiser=self.rm_emp)
		theirs = self._appraisal(self.other_emp)
		self.assertEqual(mine.appraiser_user, self.rm_user)

		def visible(user):
			cond = permissions.query_conditions(user) or "1=1"
			return set(
				frappe.db.sql_list(
					f"select name from `tabPerformance Appraisal` where name in %s and ({cond})",
					((mine.name, theirs.name),),
				)
			)

		both = {mine.name, theirs.name}
		self.assertEqual(visible(self.emp_user), {mine.name})
		self.assertEqual(visible(self.other_user), {theirs.name})
		self.assertEqual(visible(self.rm_user), {mine.name})
		self.assertEqual(visible(self.hod_user), {mine.name})
		self.assertEqual(visible(self.hr_user), both)
		self.assertEqual(visible(self.mgmt_user), both)

		def can(user, doc, ptype="read"):
			return bool(frappe.has_permission("Performance Appraisal", ptype, doc=doc.name, user=user))

		self.assertTrue(can(self.emp_user, mine))
		self.assertFalse(can(self.emp_user, theirs))
		self.assertFalse(can(self.emp_user, mine, "write"))
		self.assertTrue(can(self.rm_user, mine))
		self.assertFalse(can(self.rm_user, theirs))
		self.assertFalse(can(self.rm_user, mine, "write"))
		self.assertTrue(can(self.hod_user, mine))
		self.assertFalse(can(self.hod_user, theirs))
		self.assertTrue(can(self.mgmt_user, theirs))
		self.assertFalse(can(self.mgmt_user, theirs, "write"))
		self.assertTrue(can(self.hr_user, theirs))
		self.assertTrue(can(self.hr_user, theirs, "write"))
		self.assertTrue(policy.is_hr(self.hr_user))
		self.assertFalse(policy.is_hr(self.mgmt_user))
		self.assertTrue(policy.is_management(self.mgmt_user))
		self.assertFalse(policy.is_management(self.hr_user))

	def test_roles_and_work_locations_seeded_after_migrate(self):
		self.set_settings(
			performance_management_role="Perftest Management", mrf_requester_role="Perftest Requester"
		)
		self.roles += ["Perftest Management", "Perftest Requester"]
		self._emp("Kochi", custom_work_location="  Perftest Kochi ")
		self._emp("Kochi Two", custom_work_location="Perftest Kochi")
		self._emp("Calicut", custom_work_location="Perftest Calicut")
		self._emp("Calicut Two", custom_work_location="\u00a0Perftest\u00a0 Calicut\u00a0")
		self._emp("Broken", custom_work_location="Perftest Broken")
		self.work_locations += ["Perftest Kochi", "Perftest Calicut", "Perftest Broken"]
		frappe.db.delete("MRF TAT Rule", {"parent": SETTINGS, "parenttype": SETTINGS})
		real_get_doc = frappe.get_doc

		def get_doc(*args, **kwargs):
			if args and isinstance(args[0], dict) and args[0].get("location") == "Perftest Broken":
				raise frappe.ValidationError("odd data")
			return real_get_doc(*args, **kwargs)

		# one location that cannot be made is logged and skipped; the migrate goes on
		with mock.patch("frappe.get_doc", side_effect=get_doc), mock.patch("frappe.log_error") as logged:
			policy.after_migrate()
		logged.assert_called_once()
		self.assertFalse(frappe.db.exists("Work Location", "Perftest Broken"))
		self.assertTrue(frappe.db.exists("Role", "Perftest Management"))
		self.assertTrue(frappe.db.exists("Role", "Perftest Requester"))
		self.assertTrue(frappe.db.get_value("Work Location", "Perftest Kochi", "enabled"))
		self.assertTrue(frappe.db.exists("Work Location", "Perftest Calicut"))
		rules = frappe.get_all(
			"MRF TAT Rule",
			filters={"parent": SETTINGS, "parenttype": SETTINGS, "parentfield": "mrf_tat_rules"},
			fields=["designation", "category", "days"],
			order_by="idx",
		)
		self.assertEqual(
			[(r.designation, r.category, r.days) for r in rules],
			[(None, "Executive", 30), (None, "Associate Manager", 30), (None, "Managerial", 90)],
		)
		# a second run leaves a table with rows (and existing locations) alone
		frappe.db.set_value("MRF TAT Rule", {"parent": SETTINGS, "category": "Managerial"}, "days", 60)
		policy.after_migrate()
		self.assertEqual(frappe.db.count("MRF TAT Rule", {"parent": SETTINGS, "parenttype": SETTINGS}), 3)
		self.assertEqual(
			frappe.db.get_value("MRF TAT Rule", {"parent": SETTINGS, "category": "Managerial"}, "days"), 60
		)
		# (the one skipped before is made now)
		self.assertEqual(frappe.db.count("Work Location", {"name": ("like", "Perftest%")}), 3)
		self.assertEqual(policy.settings().mrf_tat_rules[2].days, 60)

	def test_settings_defaults(self):
		frappe.db.sql("delete from tabSingles where doctype=%s and field in %s", (SETTINGS, FIELDS))
		frappe.clear_document_cache(SETTINGS, SETTINGS)
		conf = policy.settings()
		self.assertEqual(conf.performance_enabled, 0)
		self.assertEqual(conf.goals_enabled, 0)
		self.assertEqual(conf.mrf_enabled, 0)
		self.assertEqual(conf.performance_management_role, "Management")
		self.assertEqual(conf.mrf_requester_role, "MRF Requester")
		self.assertEqual(conf.appraisal_quantitative_weight, 50.0)
		self.assertEqual(conf.appraisal_reminder_days, 3)
		self.assertEqual(conf.appraisal_show_appraiser_before_completed, 0)
		for feature in ("performance", "goals", "mrf"):
			with self.assertRaisesRegex(frappe.PermissionError, "Not enabled"):
				policy.require_enabled(feature)
		self.set_settings(goals_enabled=1)
		policy.require_enabled("goals")
		with self.assertRaises(ValueError):
			policy.require_enabled("payroll")
		# a weight outside 0-100 is refused on save
		settings = frappe.get_single(SETTINGS)
		settings.appraisal_quantitative_weight = 120
		with self.assertRaisesRegex(frappe.ValidationError, "between 0 and 100"):
			settings.save(ignore_permissions=True)

	def test_own_appraisal_hidden_until_completed(self):
		self._org()
		self.set_settings(appraisal_show_appraiser_before_completed=0)
		mine = self._appraisal(self.emp, appraiser=self.rm_emp)
		names = [mine.name]
		for status in ("Not Started", "Self Submitted", "Appraiser Submitted"):
			if status != "Not Started":
				self._move(mine, status)
			self.assertEqual(self._visible(self.emp_user, names), set(), status)
			self.assertFalse(self._can(self.emp_user, mine.name), status)
			# the other readers are unchanged
			for user in (self.rm_user, self.hod_user, self.hr_user, self.mgmt_user):
				self.assertEqual(self._visible(user, names), {mine.name}, (status, user))
				self.assertTrue(self._can(user, mine.name), (status, user))
		self._move(mine, "Completed")
		self.assertEqual(self._visible(self.emp_user, names), {mine.name})
		self.assertTrue(self._can(self.emp_user, mine.name))
		self.assertFalse(self._can(self.emp_user, mine.name, "write"))
		# with the setting on, the appraisee opens it at any status
		self.set_settings(appraisal_show_appraiser_before_completed=1)
		for status in ("Not Started", "Self Submitted", "Appraiser Submitted"):
			self._move(mine, status)
			self.assertEqual(self._visible(self.emp_user, names), {mine.name}, status)
			self.assertTrue(self._can(self.emp_user, mine.name), status)

	def _rows_seen(self, user, names):
		"""The parents of the Performance Appraisal Rows the user can list, by every list path."""
		from frappe.model.db_query import DatabaseQuery

		doctype = "Performance Appraisal Row"
		args = {"filters": {"parent": ("in", names)}, "fields": ["parent", "appraiser_rating"]}
		seen = set()
		frappe.set_user(user)
		try:
			for parent_doctype in ("Performance Appraisal", None):
				for fetch in (
					lambda parent_doctype=parent_doctype: frappe.get_list(
						doctype, parent_doctype=parent_doctype, **args
					),
					lambda parent_doctype=parent_doctype: DatabaseQuery(doctype).execute(
						parent_doctype=parent_doctype, user=user, **args
					),
				):
					try:
						seen.update(r.parent for r in fetch())
					except frappe.PermissionError:
						pass
		finally:
			frappe.set_user("Administrator")
		return seen

	def test_appraisal_rows_follow_appraisal_visibility(self):
		self._org()
		self.set_settings(appraisal_show_appraiser_before_completed=0)
		mine = self._appraisal(self.emp, appraiser=self.rm_emp, rows=demo_rows())
		theirs = self._appraisal(self.other_emp, rows=demo_rows())
		names = [mine.name, theirs.name]
		self._move(mine, "Appraiser Submitted")
		# the appraisee sees no rows (and so no appraiser ratings) before Completed, never another's
		self.assertEqual(self._rows_seen(self.emp_user, names), set())
		self.assertEqual(self._rows_seen(self.other_user, names), set())
		self.assertEqual(self._rows_seen(self.rm_user, names), {mine.name})
		self.assertEqual(self._rows_seen(self.hr_user, names), set(names))
		self._move(mine, "Completed")
		self.assertEqual(self._rows_seen(self.emp_user, names), {mine.name})

	def test_management_role_from_settings(self):
		self._org()
		mine = self._appraisal(self.emp, appraiser=self.rm_emp)
		theirs = self._appraisal(self.other_emp)
		names = [mine.name, theirs.name]
		self.roles += ["Perftest Board", "Perftest Council"]
		policy.ensure_role("Perftest Board")
		board = self._user("Board", ("Perftest Board",))

		def has_read(role):
			return frappe.db.get_value(
				"Custom DocPerm",
				{"parent": "Performance Appraisal", "role": role, "permlevel": 0},
				["read", "report", "print", "write"],
				as_dict=True,
			)

		# not the management role yet: no rule, nothing visible
		self.assertIsNone(has_read("Perftest Board"))
		self.assertFalse(self._can(board, theirs.name))
		# saving the settings with a new role gives that role read access
		settings = frappe.get_single(SETTINGS)
		settings.performance_management_role = "Perftest Board"
		settings.save(ignore_permissions=True)
		self.assertEqual(dict(has_read("Perftest Board")), {"read": 1, "report": 1, "print": 1, "write": 0})
		self.assertTrue(policy.is_management(board))
		self.assertEqual(self._visible(board, names), set(names))
		self.assertTrue(self._can(board, mine.name))
		self.assertTrue(self._can(board, theirs.name))
		self.assertFalse(self._can(board, theirs.name, "write"))
		# the standard rules were kept when the custom ones took over
		self.assertTrue(self._can(self.hr_user, theirs.name, "write"))
		self.assertTrue(self._can(self.rm_user, mine.name))
		# after_migrate does the same for a role set without a save
		self.set_settings(performance_management_role="Perftest Council")
		policy.ensure_roles()
		self.assertTrue(frappe.db.exists("Role", "Perftest Council"))
		self.assertEqual(has_read("Perftest Council").read, 1)
		self.assertFalse(policy.is_management(board))
		self.assertFalse(self._can(board, theirs.name))
