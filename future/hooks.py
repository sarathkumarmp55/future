app_name = "future"
app_title = "Future"
app_publisher = "sarath"
app_description = "future"
app_email = "sarath@gmail.com"
app_license = "mit"


# fixtures = [
#     {
#         "dt": "Property Setter",
#         "filters": [
#             ["name", "in", (
#                 "Lead-status-options",
#             )]
#         ]
#     }
# ]





# Apps
# ------------------

# Future adds fields and logic to ERPNext (Lead, Opportunity, invoices) and Education
# (Student, Program, Program Enrollment), so those install first.
required_apps = ["frappe/erpnext", "frappe/education", "frappe/hrms"]

# Each item in the list will be shown as an app in the apps page
# add_to_apps_screen = [
# 	{
# 		"name": "future",
# 		"logo": "/assets/future/logo.png",
# 		"title": "future",
# 		"route": "/future",
# 		"has_permission": "future.api.permission.has_app_permission"
# 	}
# ]

# Includes in <head>
# ------------------

# include js, css files in header of desk.html
# app_include_css = "/assets/future/css/future.css"
# app_include_js = "/assets/future/js/future.js"
app_include_js = ["hrms_datatable_fix.bundle.js", "salary_privacy.bundle.js"]

# include js, css files in header of web template
# web_include_css = "/assets/future/css/future.css"
# web_include_js = "/assets/future/js/future.js"

# include custom scss in every website theme (without file extension ".scss")
# website_theme_scss = "future/public/scss/website"

# include js, css files in header of web form
# webform_include_js = {"doctype": "public/js/doctype.js"}
# webform_include_css = {"doctype": "public/css/doctype.css"}

# include js in page
# page_js = {"page" : "public/js/file.js"}

# include js in doctype views
# doctype_tree_js = {"doctype" : "public/js/doctype_tree.js"}
# doctype_calendar_js = {"doctype" : "public/js/doctype_calendar.js"}

# Document Events
# ---------------
# Future Connect: a request's employee is fixed once it exists (outside HR): before_validate, so it
# answers before HRMS's own validate (which may refuse the move with its own message) and the other guards.
_REQUEST_EMPLOYEE_GUARD = "future.mobile.utils.approvers.guard_request_employee"
# Future Connect approval chain (future/mobile/connect/chain.py): a new request goes to level 1
# before HRMS's own validate (which may require an approver); the guard runs last in validate.
_CHAIN_START = "future.mobile.connect.chain.start"
_CHAIN_VALIDATE = "future.mobile.connect.chain.validate"
_CHAIN_ONLOAD = "future.mobile.connect.chain.set_desk_onload"
doc_events = {
    # Salary privacy guards (no-ops until Salary Privacy Settings is enabled). See future/hr/salary_privacy.py.
    "*": {
        "validate": "future.hr.salary_privacy.on_validate",
        "on_trash": "future.hr.salary_privacy.on_trash",
        "onload": "future.hr.salary_privacy.on_load",
    },
    # Employee Access: restricted users' HR reports run live, through the guard (future.hr.access.reports)
    "Prepared Report": {"before_insert": "future.hr.access.reports.refuse_prepared_report"},
    # Import: Link values written as a title (a user's full name) map to that record (future/data_import_names.py)
    "Data Import": {"validate": "future.data_import_names.fill_title_mappings"},
    "Compensatory Leave Request": {
        "before_validate": _CHAIN_START,
        "validate": _CHAIN_VALIDATE,
        "onload": _CHAIN_ONLOAD,
        "after_insert": "future.mobile.connect.chain.after_insert",
        "before_submit": [
            "future.mobile.connect.allocations.remember_comp_off",
            "future.mobile.connect.chain.block_rejected_submit",
        ],
        "on_submit": "future.mobile.connect.allocations.apply_comp_off_expiry",
    },
    "Full and Final Statement": {
        "on_update": "future.hr.resignation.exit.sync_fnf",
        "on_submit": "future.hr.resignation.exit.sync_fnf",
        "on_cancel": "future.hr.resignation.exit.sync_fnf",
        "on_update_after_submit": "future.hr.resignation.exit.sync_fnf",
    },
    "Leave Allocation": {"validate": "future.mobile.connect.allocations.set_comp_off_expiry"},
    # Performance: the cycle going In Progress creates the scorecards (future/hr/performance/flow.py).
    "Appraisal Cycle": {"on_update": "future.hr.performance.flow.on_cycle_update"},
    # the appraisee's goals in the cycle, shown on the form (future/hr/goals/appraisal.py)
    "Performance Appraisal": {"onload": "future.hr.goals.appraisal.set_onload"},
    # Goals: progress from target/achieved; HRMS's auto-Completed held until closed (future/hr/goals/flow.py).
    "Goal": {
        "validate": "future.hr.goals.flow.on_goal_validate",
        "onload": "future.hr.goals.desk.set_onload",
    },
    # MRF: replacement, JD and TAT on Job Requisition; the Desk banner and HR buttons (future/hr/mrf/flow.py).
    "Job Requisition": {
        "validate": "future.hr.mrf.flow.on_validate",
        "onload": "future.hr.mrf.flow.set_onload",
        "on_update": "future.hr.mrf.flow.on_update",
    },
    "Version": {"before_insert": "future.hr.resignation.permissions.strip_private_changes"},
    "Program Enrollment": {
        "validate": "future.admissions.enrollment_validate",
        "on_submit": "future.hostel_management.on_enrollment_change",
        "on_cancel": "future.hostel_management.on_enrollment_change",
        "on_update_after_submit": [
            "future.admissions.enrollment_after_submit_update",
            "future.hostel_management.on_enrollment_change",
        ],
    },
    "Payment Approval Log": {
        "on_submit": "future.admissions.on_pal_submit",
        "on_cancel": "future.admissions.on_pal_cancel",
    },
    "Opportunity": {
        "before_insert": "future.lead_stages.validate_opportunity_from_lead",
        "validate": [
            "future.lead_stages.validate_opportunity_reasons",
            "future.lead_stages.set_opportunity_discount",
        ],
    },
    "Notification Log": {
        "before_insert": ["future.notifications.throttle_assignment_email"],
        # Future Connect: announcements mirrored to the app's notification feed.
        "after_insert": ["future.mobile.notifications.events.mirror_alert"],
    },
    "ToDo": {
        "validate": "future.lead_management.validate_todo_assignment",
        "after_insert": "future.lead_management.on_todo_insert",
        "on_update": "future.lead_management.on_todo_update",
    },
    "Lead": {
        "before_insert": "future.events.lead_created_by.set_created_by",
        "after_insert": "future.notifications.on_lead_insert",
        "validate": [
            "future.events.lead.validate_mobile_no_unique",
            "future.lead_stages.validate_lead_reasons",
        ],
        "on_update": [
            "future.events.lead.on_update",
            "future.lead_management.on_lead_update",
        ],
    },
    # ---- Future Connect mobile API (future/mobile, ported from hr_api) ----
    "OAuth Bearer Token": {
        "after_insert": "future.mobile.auth.revoke_superseded_token",
    },
    "User": {
        "on_trash": "future.mobile.push.devices.delete_user_devices",
        # Modules follow the role profile (Role Profile > Modules).
        "validate": "future.setup.crm_access.apply_role_profile_modules",
    },
    # The mobile OAuth Client skips its consent page only while social login is on.
    "Social Login Key": {
        "on_update": "future.mobile.auth.sync_consent_skip",
        "on_trash": "future.mobile.auth.sync_consent_skip",
    },
    "Leave Application": {
        "before_validate": [_REQUEST_EMPLOYEE_GUARD, _CHAIN_START],
        "validate": [
            "future.mobile.utils.approvers.validate_leave_approver",
            "future.mobile.utils.approvers.guard_withdrawn_leave",
            "future.mobile.connect.rules.validate_leave_application",
            _CHAIN_VALIDATE,
        ],
        "onload": _CHAIN_ONLOAD,
    },
    "Attendance Request": {
        "before_validate": [_REQUEST_EMPLOYEE_GUARD, _CHAIN_START],
        "validate": [
            "future.mobile.utils.approvers.guard_attendance_rejection",
            "future.mobile.connect.rules.validate_attendance_request",
            _CHAIN_VALIDATE,
        ],
        "onload": _CHAIN_ONLOAD,
        "after_insert": "future.mobile.connect.chain.after_insert",
        "on_trash": "future.mobile.utils.approvers.guard_attendance_request_delete",
        "after_delete": "future.mobile.kinds.base.remove_request_references",
    },
    "Shift Request": {
        "before_validate": _REQUEST_EMPLOYEE_GUARD,
        "validate": [
            "future.mobile.utils.approvers.validate_shift_approver",
            "future.mobile.utils.approvers.validate_shift_request_status",
        ],
    },
    "Expense Claim": {
        # Travel policy (switch on): price travel lines and apply the sanction rule before HRMS totals;
        # then the chain starts (or follows the lines' travel approval levels) from the priced lines.
        "before_validate": [_REQUEST_EMPLOYEE_GUARD, "future.hr.travel.claim.before_validate", _CHAIN_START],
        "validate": [
            "future.mobile.utils.approvers.validate_expense_approver",
            "future.mobile.utils.approvers.guard_claim_payment_terms",
            "future.mobile.utils.approvers.guard_expense_approval_status",
            "future.mobile.utils.approvers.guard_decided_claim_items",
            _CHAIN_VALIDATE,
        ],
        "onload": [_CHAIN_ONLOAD, "future.hr.travel.claim.set_onload"],
        # Travel approval levels: a re-route's old share and new approver; levels nobody holds, for HR.
        "on_update": [
            "future.mobile.connect.chain.finish_reroute",
            "future.hr.travel.routing.note_missing_levels",
        ],
        "on_trash": "future.mobile.utils.approvers.guard_expense_claim_delete",
        "after_delete": "future.mobile.kinds.base.remove_request_references",
    },
    # Travel policy (switch on): pre-approval by the travel matrix's levels through the chain, on the draft;
    # the final approval submits it and creates the Employee Advance (future/hr/travel/request.py).
    "Travel Request": {
        "before_validate": [
            # the request employee guard, only where the policy governs the request (stock stays stock)
            "future.hr.travel.request.guard_employee",
            "future.hr.travel.request.before_validate",
            _CHAIN_START,
        ],
        "validate": ["future.hr.travel.request.validate", _CHAIN_VALIDATE],
        "onload": [_CHAIN_ONLOAD, "future.hr.travel.request.set_onload"],
        "after_insert": "future.mobile.connect.chain.after_insert",
        "before_submit": "future.hr.travel.request.before_submit",
        "on_submit": "future.hr.travel.request.on_submit",
        "on_cancel": "future.hr.travel.request.on_cancel",
        "on_update": [
            "future.mobile.connect.chain.finish_reroute",
            "future.hr.travel.routing.note_missing_levels",
        ],
    },
    "Employee Advance": {
        "before_validate": _REQUEST_EMPLOYEE_GUARD,
        # Travel policy (TR-48): only the approval flow, HR or Accounts link an advance to a Travel Request.
        "validate": "future.hr.travel.request.guard_employee_advance",
        "on_trash": "future.mobile.utils.approvers.guard_employee_advance_delete",
        "after_delete": "future.mobile.kinds.base.remove_request_references",
    },
    "Employee": {
        # Employee ID from the Group (Future HR Settings > Employee ID by Group), e.g. FTR00376.
        "autoname": "future.hr.employee_id.autoname",
        # Employee Access: no self User Permissions for a new hire while the switch is on
        "before_insert": "future.hr.access.switch.before_employee_insert",
        # Employee Access: restricted users never rename an Employee (links would follow)
        "before_rename": "future.hr.access.profile.guard_employee_rename",
        "validate": [
            "future.mobile.utils.approvers.validate_employee_routing",
            # a Group change that changes the Employee ID goes through change_group (form popup)
            "future.hr.employee_id.validate",
            # Employee Access: a restricted user's own record changes only in the self-edit fields
            "future.hr.access.profile.validate_employee_edit",
            # Travel policy (switch on): a blank grade takes the designation's grade
            "future.hr.travel.policy.fill_grade",
        ],
        "on_update": [
            "future.mobile.utils.approvers.reroute_after_employee_change",
            # Future Connect approval chain: open chain requests follow a change of their levels.
            "future.mobile.connect.chain.repoint_after_employee_change",
        ],
    },
    "Department": {
        "validate": "future.mobile.utils.approvers.validate_department_routing",
        "on_update": "future.mobile.utils.approvers.reroute_after_department_change",
        "before_rename": "future.mobile.utils.approvers.guard_department_merge",
        "after_rename": "future.mobile.utils.approvers.after_department_rename",
    },
    "PWA Notification": {
        "before_insert": "future.mobile.notifications.events.classify",
        # Push through the relay after commit; never fails the insert.
        "after_insert": "future.mobile.push.sender.on_notification_insert",
    },
    "Department Approver": {
        "validate": "future.mobile.utils.approvers.guard_department_approver_row",
        "on_trash": "future.mobile.utils.approvers.guard_department_approver_row",
        "on_update": "future.mobile.utils.approvers.reroute_after_department_approver_change",
        "after_delete": "future.mobile.utils.approvers.reroute_after_department_approver_change",
    },
}

# Permission Query Conditions
# ---------------------------
# Salespeople compete, so Leads and Opportunities are private to the people
# working them and their managers. See future/permissions/visibility.py.
_SLIP_CHILD_CONDITIONS = "future.mobile.utils.payslip_access.child_query_conditions"
permission_query_conditions = {
    # Salary Privacy first; Employee Access (future.hr.access) narrows employee-linked doctypes
    "*": [
        "future.hr.salary_privacy.query_conditions",
        "future.hr.access.permissions.query_conditions",
    ],
    "HR Policy": "future.future.doctype.hr_policy.hr_policy.query_conditions",
    "Employee Referral": "future.hr.referral.query_conditions",
    "Lead": "future.permissions.visibility.lead_query_conditions",
    "Opportunity": "future.permissions.visibility.opportunity_query_conditions",
    "Contact": "future.permissions.visibility.contact_query_conditions",
    "Address": "future.permissions.visibility.address_query_conditions",
    "Lead Handover": "future.permissions.visibility.handover_query_conditions",
    "Discount Approval Log": "future.permissions.visibility.discount_log_query_conditions",
    "Fee Refund Request": "future.permissions.visibility.refund_query_conditions",
    "Fee Transfer Request": "future.permissions.visibility.transfer_query_conditions",
    # Future Connect: Salary Slip isolation (future.mobile.utils.payslip_access) on top of salary
    # privacy's "*" rule; both can only narrow. The slip's child tables (payslip_access.SLIP_CHILD_TABLES).
    "Salary Slip": "future.mobile.utils.payslip_access.query_conditions",
    "Salary Detail": _SLIP_CHILD_CONDITIONS,
    "Salary Slip Leave": _SLIP_CHILD_CONDITIONS,
    "Salary Slip Timesheet": _SLIP_CHILD_CONDITIONS,
    "Salary Slip Loan": _SLIP_CHILD_CONDITIONS,
    "PWA Notification": "future.mobile.notifications.permissions.pwa_notification_query",
    "Resignation": "future.hr.resignation.permissions.query_conditions",
    "Tenure Review": "future.hr.tenure.permissions.query_conditions",
    "Performance Appraisal": "future.hr.performance.permissions.query_conditions",
    # child tables listed on their own (no parent_doctype join) follow their parent's rule
    "Performance Appraisal Row": "future.hr.performance.permissions.row_query_conditions",
    "Goal": "future.hr.goals.permissions.goal_query_conditions",
    "Goal Update": "future.hr.goals.permissions.update_query_conditions",
    "Goal Assignment": "future.hr.goals.permissions.assignment_query_conditions",
    # Employee Access: a profile change request is for its employee and HR only
    "Employee Profile Request": "future.hr.access.profile.request_query_conditions",
}

has_permission = {
    "*": [
        "future.hr.salary_privacy.has_permission",
        "future.hr.access.permissions.has_permission",
    ],
    "Lead": "future.permissions.visibility.lead_has_permission",
    "Opportunity": "future.permissions.visibility.opportunity_has_permission",
    "Contact": "future.permissions.visibility.contact_has_permission",
    "Address": "future.permissions.visibility.address_has_permission",
    "Lead Handover": "future.permissions.visibility.handover_has_permission",
    "Discount Approval Log": "future.permissions.visibility.owner_has_permission",
    "Fee Refund Request": "future.permissions.visibility.owner_has_permission",
    "Fee Transfer Request": "future.permissions.visibility.owner_has_permission",
    # Future Connect (future/mobile)
    "Salary Slip": "future.mobile.utils.payslip_access.has_permission",
    "PWA Notification": "future.mobile.notifications.permissions.pwa_notification_has_permission",
    "HR Policy": "future.future.doctype.hr_policy.hr_policy.has_permission",
    "Resignation": "future.hr.resignation.permissions.has_permission",
    "Tenure Review": "future.hr.tenure.permissions.has_permission",
    "Performance Appraisal": "future.hr.performance.permissions.has_permission",
    "Goal": "future.hr.goals.permissions.goal_has_permission",
    "Goal Assignment": "future.hr.goals.permissions.assignment_has_permission",
    "Employee Referral": "future.hr.referral.has_permission",
    "Employee Profile Request": "future.hr.access.profile.request_has_permission",
}

scheduler_events = {
    "hourly": ["future.lead_management.check_first_call_sla"],
    "cron": {
        # 7:30 every morning: each salesperson's follow-ups due today or overdue.
        "30 7 * * *": ["future.notifications.send_followup_emails"],
        # 00:05 on the 1st: this month's CL/SL for every active employee (Future Connect).
        "5 0 1 * *": ["future.mobile.connect.allocations.enqueue_monthly"],
    },
    "daily": [
        "future.lead_management.send_daily_digest",
        "future.hostel_management.refresh_all_occupancy",
        "future.admissions.refresh_overdue",
        "future.hr.salary_privacy.send_expiry_reminders",
        # Future Connect: idle/revoked mobile tokens, push devices without an Active mobile session.
        "future.mobile.auth.expire_idle_mobile_tokens",
        "future.mobile.auth.purge_revoked_mobile_tokens",
        "future.mobile.push.devices.prune_devices",
        "future.hr.resignation.exit.daily",
        "future.hr.tenure.daily.run",
        "future.hr.performance.daily.run",
        # Goals: Admissions / Fee Revenue figures from approved Payment Approval Logs (future/hr/goals/sources.py).
        "future.hr.goals.daily.run",
        # Goals: on the settings' reminder day, owners and HODs of goals not updated this month are reminded.
        "future.hr.goals.daily.remind",
        # MRF: approved requisitions past their TAT due date alert HR once (future/hr/mrf/daily.py).
        "future.hr.mrf.daily.run",
        # Earned Leave: first-anniversary and 1 January credits, when el_auto_credit is on (leave_policy.py).
        "future.mobile.connect.leave_policy.credit_earned_leave",
        # Travel policy: employees with a travel advance past the settlement days (future/hr/travel/settlement.py).
        "future.hr.travel.settlement.remind",
    ],
}

add_to_apps_screen = [
    {
        "name": app_name,
        "logo": "/assets/future/images/future-logo-red.png",
        "title": app_title,
        "route": "/desk/lead-dashboard",
    },
    {
        "name": app_name,
        "logo": "/assets/future/images/hostel-logo.svg",
        "title": "Hostels",
        "route": "/desk/hostel-dashboard",
        "has_permission": "future.hostel_management.can_open_hostels",
    },
]
# HR Addons has its own Apps-screen tile, Sidebar and rail in the separate `future_hr_addons` app:
# Frappe v16 reads only the first entry above. Its tile gate still calls
# `future.future_hr_addons.api.can_open_hr_addons`.

# Svg Icons
# ------------------
# include app icons in desk
# app_include_icons = "future/public/icons.svg"

# Home Pages
# ----------

# application home page (will override Website Settings)
# home_page = "login"

# website user home page (by Role)
# role_home_page = {
# 	"Role": "home_page"
# }

# Generators
# ----------

# automatically create page for each record of this doctype
# website_generators = ["Web Page"]

# Jinja
# ----------

# add methods and filters to jinja environment
# jinja = {
# 	"methods": "future.utils.jinja_methods",
# 	"filters": "future.utils.jinja_filters"
# }
jinja = {
    # Appointment Letter print format (future.hr.appointment)
    "methods": ["future.hr.appointment.letter_context"],
}

# Installation
# ------------

# before_install = "future.install.before_install"
# after_install = "future.install.after_install"

# Future Connect (future/mobile): provision the app's OAuth Client, index refresh tokens and
# sessions and the leave approval queue, add its Custom Fields and Property Setters.
_MOBILE_SETUP = [
    "future.mobile.auth.ensure_oauth_client",
    "future.mobile.auth.ensure_refresh_token_index",
    "future.mobile.auth.ensure_session_index",
    "future.mobile.utils.approvers.ensure_leave_approver_index",
    "future.mobile.custom_fields.ensure_custom_fields",
    "future.mobile.custom_fields.ensure_property_setters",
    # Tenure Reviews: default probation and trainee employment types, into empty tables only.
    "future.hr.tenure.policy.seed_default_types",
    # After future.setup.install (salary privacy's role): Salary Viewer is a payslip admin role.
    "future.mobile.utils.payslip_access.ensure_salary_viewer_payslip_admin",
    # Future Connect approval chain: Employee level approvers, request level and trail.
    "future.mobile.connect.fields.ensure_connect_fields",
    # Travel policy: Expense Claim Type travel item, Department director, Employee travel flags.
    "future.hr.travel.fields.ensure_travel_fields",
]
after_install = ["future.setup.install.after_install", *_MOBILE_SETUP, "future.setup.crm_access.ensure_setup"]
after_migrate = [
    "future.setup.workspace.hide_unused_workspaces",
    "future.setup.install.after_migrate",
    *_MOBILE_SETUP,
    # Sales team access: Role Profile > Modules field, CRM roles, their profiles and permissions.
    "future.setup.crm_access.ensure_setup",
]

# Uninstallation
# ------------

# before_uninstall = "future.uninstall.before_uninstall"
# after_uninstall = "future.uninstall.after_uninstall"

# Integration Setup
# ------------------
# To set up dependencies/integrations with other apps
# Name of the app being installed is passed as an argument

# before_app_install = "future.utils.before_app_install"
# after_app_install = "future.utils.after_app_install"

# Integration Cleanup
# -------------------
# To clean up dependencies/integrations with other apps
# Name of the app being uninstalled is passed as an argument

# before_app_uninstall = "future.utils.before_app_uninstall"
# after_app_uninstall = "future.utils.after_app_uninstall"

# Desk Notifications
# ------------------
# See frappe.core.notifications.get_notification_config

# notification_config = "future.notifications.get_notification_config"

# Permissions
# -----------
# Permissions evaluated in scripted ways

# permission_query_conditions = {
# 	"Event": "frappe.desk.doctype.event.event.get_permission_query_conditions",
# }
#
# has_permission = {
# 	"Event": "frappe.desk.doctype.event.event.has_permission",
# }

# DocType Class
# ---------------
# Override standard doctype classes

override_doctype_class = {
    # Attendance for pay runs from the 24th to the 23rd (Future HR Settings).
    "Salary Slip": "future.hr.salary_slip.FutureSalarySlip",
    # a referral from the app has no email: the one-per-email check applies only when there is one.
    "Employee Referral": "future.hr.referral.FutureEmployeeReferral",
}

# Document Events
# ---------------
# Hook on document methods and events

# doc_events = {
# 	"*": {
# 		"on_update": "method",
# 		"on_cancel": "method",
# 		"on_trash": "method"
# 	}
# }


doctype_js = {
    
    "Lead" : ["public/js/lead.js", "public/js/lead_handover_form.js", "public/js/assign_role_patch.js", "public/js/crm_activities_patch.js"],
    "Opportunity" : ["public/js/opportunity.js", "public/js/crm_activities_patch.js"],
    "Employee" : "public/js/employee.js",
    "Payment Entry" : "public/js/payment_entry.js",
    "Program" : "public/js/program.js",
    "Program Enrollment" : "public/js/program_enrollment.js",
    "Student" : "public/js/student.js",
    # Future Connect approval chain: Approve (level n of m) / Reject for the current level's approver.
    "Leave Application" : "public/js/connect_chain.js",
    "Attendance Request" : "public/js/connect_chain.js",
    "Compensatory Leave Request" : "public/js/connect_chain.js",
    # Travel policy: travel line fields, and no sanctioned-amount overwrite on travel lines.
    "Expense Claim" : ["public/js/connect_chain.js", "public/js/expense_claim_travel.js"],
    # Travel policy: Approve / Reject by level, and the trip sections only while the policy is on.
    "Travel Request" : ["public/js/connect_chain.js", "public/js/travel_request_travel.js"],
    # Performance: "Create Scorecards" on the HRMS Appraisal Cycle.
    "Appraisal Cycle" : "public/js/appraisal_cycle.js",
    # Goals: "Refresh" and "Calculated from" on Admissions / Fee Revenue goals.
    "Goal" : "public/js/goal.js",
    # MRF: HR Manager's Approve / Ask clarification / Reject and the TAT banner.
    "Job Requisition" : "public/js/job_requisition.js",
    
}

doctype_list_js = {
    # HOD and approval matrix import (future.hr.approval_matrix), HR Manager / System Manager.
    "Employee" : "public/js/employee_list_matrix.js",
    "Lead" : ["public/js/list_tiles.js", "public/js/lead_list.js", "public/js/lead_handover_list.js", "public/js/assign_role_patch.js"],
    "Opportunity" : ["public/js/list_tiles.js", "public/js/opportunity_list.js"],
    "Program Enrollment" : ["public/js/list_tiles.js", "public/js/program_enrollment_list.js"],
    "Discount Approval Log" : ["public/js/list_tiles.js", "public/js/money_lists.js"],
    "Fee Refund Request" : ["public/js/list_tiles.js", "public/js/money_lists.js"],
    "Fee Transfer Request" : ["public/js/list_tiles.js", "public/js/money_lists.js"],
    "Payment Approval Log" : ["public/js/list_tiles.js", "public/js/payment_approval_log_list.js"],
    "ToDo" : ["public/js/list_tiles.js", "public/js/followup_lists.js"],
    "Lead Handover" : ["public/js/list_tiles.js", "public/js/followup_lists.js", "public/js/lead_handover_list_status.js"],
    # Goals: Green / Amber / Red indicator.
    "Goal" : "public/js/goal_list.js",
}





# Scheduled Tasks
# ---------------

# scheduler_events = {
# 	"all": [
# 		"future.tasks.all"
# 	],
# 	"daily": [
# 		"future.tasks.daily"
# 	],
# 	"hourly": [
# 		"future.tasks.hourly"
# 	],
# 	"weekly": [
# 		"future.tasks.weekly"
# 	],
# 	"monthly": [
# 		"future.tasks.monthly"
# 	],
# }

# Testing
# -------

before_tests = "future.mobile.tests.seed.before_tests"

# Overriding Methods
# ------------------------------
#
# Salary privacy: protected reports, System Console (see future/hr/salary_privacy.py)
override_whitelisted_methods = {
    "frappe.desk.query_report.run": "future.hr.salary_privacy.run_report",
    "frappe.desk.query_report.export_query": "future.hr.salary_privacy.export_report",
    # Employee Access: restricted users cannot save Custom Reports on governed reports
    "frappe.desk.query_report.save_report": "future.hr.access.reports.save_report",
    "frappe.desk.doctype.system_console.system_console.execute_code": "future.hr.salary_privacy.console_execute",
    "frappe.desk.doctype.system_console.system_console.show_processlist": "future.hr.salary_privacy.console_processlist",
    "frappe.desk.form.assign_to.add_multiple": "future.bulk_assign.add_multiple",
    "frappe.desk.form.assign_to.remove": "future.lead_management.remove_assignment",
    "frappe.desk.form.assign_to.remove_multiple": "future.lead_management.remove_multiple_assignments",
    # Future Connect social sign-in: sign-in policies, then the web session ends (future.mobile.oauth).
    # authorize: frappe 16 issues the code there when it skips consent; send the app on to approve.
    "frappe.integrations.oauth2.authorize": "future.mobile.oauth.authorize",
    "frappe.integrations.oauth2.approve": "future.mobile.oauth.approve",
    # Employee Access: restricted users' Employee searches filter only on safe fields
    # (future.hr.access.employee_search); everyone else gets the originals unchanged.
    "frappe.desk.search.search_link": "future.hr.access.employee_search.search_link",
    "frappe.desk.search.search_widget": "future.hr.access.employee_search.search_widget",
    "frappe.client.validate_link_and_fetch": "future.hr.access.employee_search.validate_link_and_fetch",
    "erpnext.controllers.queries.employee_query": "future.hr.access.employee_search.employee_query",
    "hrms.payroll.doctype.payroll_entry.payroll_entry.employee_query": (
        "future.hr.access.employee_search.payroll_employee_query"
    ),
}
before_request = ["future.hr.salary_privacy.before_request"]
# Runs inside validate_auth, after cookie, OAuth bearer, token and basic auth have set the user
# (before_request runs while the user is still Guest for bearer/token calls).
auth_hooks = ["future.mobile.connect.gate.before_request"]
on_login = "future.hr.salary_privacy.on_login"
boot_session = [
    "future.hr.salary_privacy.boot_session",
    "future.hr.tenure.desk.boot_session",
    "future.hr.performance.desk.boot_session",
]

# override_whitelisted_methods = {
# 	"frappe.desk.doctype.event.event.get_events": "future.event.get_events"
# }
#
# each overriding function accepts a `data` argument;
# generated from the base implementation of the doctype dashboard,
# along with any modifications made in other Frappe apps
# override_doctype_dashboards = {
# 	"Task": "future.task.get_dashboard_data"
# }

# exempt linked doctypes from being automatically cancelled
#
# auto_cancel_exempted_doctypes = ["Auto Repeat"]

# Ignore links to specified DocTypes when deleting documents
# -----------------------------------------------------------

# ignore_links_on_delete = ["Communication", "ToDo"]

# Request Events
# ----------------
# before_request = ["future.utils.before_request"]
# after_request = ["future.utils.after_request"]

# Job Events
# ----------
# before_job = ["future.utils.before_job"]
# after_job = ["future.utils.after_job"]

# User Data Protection
# --------------------

# user_data_fields = [
# 	{
# 		"doctype": "{doctype_1}",
# 		"filter_by": "{filter_by}",
# 		"redact_fields": ["{field_1}", "{field_2}"],
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_2}",
# 		"filter_by": "{filter_by}",
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_3}",
# 		"strict": False,
# 	},
# 	{
# 		"doctype": "{doctype_4}"
# 	}
# ]

# Authentication and authorization
# --------------------------------

# auth_hooks = [
# 	"future.auth.validate"
# ]

# Automatically update python controller files with type annotations for this app.
# export_python_type_annotations = True

# default_log_clearing_doctypes = {
# 	"Logging DocType Name": 30  # days to retain logs
# }

