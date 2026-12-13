"""Bulk "Assign To" from the Lead / Opportunity list, without flooding the job queue.

Frappe's add_multiple assigns record by record in the browser request and queues one
notification job (and one email) per record. Assigning a few thousand leads filled the job
queue ("Too many queued background jobs"), stopped the request half-way and used up the
daily email quota. Above Lead Settings > "Assign in Background Above (Records)", the
assignment runs as one background job: the same rules apply to every record (permissions,
team check in lead_management.validate_todo_assignment), each person gets one notification
for the whole batch, and the person who assigned gets a summary listing any failures.
"""

import json
from collections import Counter
from typing import Any

import frappe
from frappe import _
from frappe.desk.form import assign_to
from frappe.utils import cint

DOCTYPES = ("Lead", "Opportunity")
COMMIT_EVERY = 50


def _threshold():
	return cint(frappe.db.get_single_value("Lead Settings", "bulk_assign_background_after"))


@frappe.whitelist()
def add_multiple(args: dict[str, Any] | None = None):
	"""Override of frappe.desk.form.assign_to.add_multiple (see hooks.override_whitelisted_methods)."""
	if not args:
		args = frappe.local.form_dict
	args = frappe._dict(args)
	names = args.get("name")
	names = json.loads(names) if isinstance(names, str) else list(names or [])
	limit = _threshold()
	if args.get("doctype") not in DOCTYPES or not limit or len(names) <= limit:
		return assign_to.add_multiple(args)

	assignees = frappe.parse_json(args.get("assign_to")) or []
	if not assignees:
		frappe.throw(_("Choose who to assign to."))
	if not frappe.has_permission(args.doctype, "read"):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	payload = {k: v for k, v in args.items() if k not in ("name", "cmd")}
	frappe.enqueue(
		"future.bulk_assign.run",
		queue="long",
		timeout=3600,
		args=payload,
		names=names,
		user=frappe.session.user,
		enqueue_after_commit=True,
	)
	frappe.msgprint(
		_("Assigning {0} {1} in the background. You will get a notification when it is done.").format(
			len(names), _(args.doctype)
		),
		alert=True,
		indicator="blue",
	)
	# The Assign To dialog's role step (assign_role_patch.js) must not run before this job: it would
	# create a second open ToDo for the same person. The job does that step itself (see run).
	return {"queued": True}


def run(args, names, user):
	"""Background job: assign every record as `user`, one notification per assignee at the end."""
	frappe.set_user(user)
	doctype = args["doctype"]
	assigned, failed = Counter(), []
	original_notify = assign_to.notify_assignment

	def collect(assigned_by, allocated_to, doc_type, doc_name, action="CLOSE", description=None):
		if action == "ASSIGN" and allocated_to and allocated_to != assigned_by:
			assigned[allocated_to] += 1

	assign_to.notify_assignment = collect
	try:
		for i, name in enumerate(names, 1):
			frappe.db.savepoint("future_bulk_assign")
			try:
				assign_to.add(dict(args, name=name))
				_apply_role(doctype, name, args)
			except Exception as e:  # noqa: BLE001 - report the record, carry on with the rest
				frappe.db.rollback(save_point="future_bulk_assign")
				failed.append((name, frappe.utils.strip_html(str(e)) or e.__class__.__name__))
			frappe.local.message_log = []
			if i % COMMIT_EVERY == 0:
				frappe.db.commit()
				frappe.publish_progress(i * 100 / len(names), title=_("Assigning {0}").format(_(doctype)), description=f"{i} / {len(names)}")
	finally:
		assign_to.notify_assignment = original_notify
	frappe.db.commit()

	_notify_assignees(doctype, names, assigned, user)
	_notify_actor(doctype, names, assigned, failed, user)


def _apply_role(doctype, name, args):
	"""The Assign To dialog's Role (Lead User / Team Lead / Lead Manager), applied after the ToDo
	exists, exactly as future.api.set_lead_assignment_role does for small batches."""
	role = args.get("custom_role")
	if not role:
		return
	from future.api import set_lead_assignment_role

	for assignee in frappe.parse_json(args.get("assign_to")) or []:
		set_lead_assignment_role(doctype, [name], assignee, role)


def _notify_assignees(doctype, names, assigned, user):
	from frappe.desk.doctype.notification_log.notification_log import (
		enqueue_create_notification,
	)

	by = frappe.utils.get_fullname(user)
	for assignee, count in assigned.items():
		enqueue_create_notification(
			assignee,
			{
				"type": "Assignment",
				"document_type": doctype,
				"document_name": names[0],
				"subject": _("{0} assigned you {1} {2}").format(frappe.bold(by), count, _(doctype)),
				"from_user": user,
			},
		)


def _notify_actor(doctype, names, assigned, failed, user):
	from frappe.desk.doctype.notification_log.notification_log import (
		enqueue_create_notification,
	)

	done = sum(assigned.values())
	people = ", ".join(f"{frappe.utils.get_fullname(u)} ({c})" for u, c in assigned.most_common())
	subject = _("Bulk assign finished: {0} of {1} {2} assigned").format(done, len(names), _(doctype))
	lines = [people] if people else []
	if failed:
		reasons = Counter(reason for _name, reason in failed)
		lines.append(_("{0} not assigned:").format(len(failed)))
		lines += [f"{count} × {reason}" for reason, count in reasons.most_common(10)]
		lines.append(", ".join(name for name, _reason in failed[:30]) + (" …" if len(failed) > 30 else ""))
	enqueue_create_notification(
		user,
		{
			"type": "Alert",
			"document_type": doctype,
			"document_name": (failed[0][0] if failed else names[0]),
			"subject": subject,
			"email_content": "<br>".join(frappe.utils.escape_html(line) for line in lines),
			"from_user": user,
		},
	)
	frappe.publish_realtime(
		"msgprint",
		{"message": subject + ("<br>" + "<br>".join(frappe.utils.escape_html(x) for x in lines) if lines else ""), "title": _("Bulk Assign")},
		user=user,
	)
