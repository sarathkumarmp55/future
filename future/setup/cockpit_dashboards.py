"""The Future cockpit dashboards: one Custom HTML Block per dashboard, at the top of its workspace.

The workspaces belong to ERPNext / HRMS (not forked), so the blocks are added on every migrate:
idempotent, and a dashboard comes back if an app update re-syncs its workspace. The block holds only
the style and a two-line script; the engine (public/js/future_cockpit.js) and what each dashboard
shows (public/js/future_cockpit_configs.js) ship with the app, so an update needs no block edit."""

import json
import os

import frappe

# key (FutureCockpit.configs.<key>) -> (block name, workspace)
DASHBOARDS = {
	"executive": ("Future Executive Dashboard", "Home"),
	"sales": ("Future Sales Dashboard", "Selling"),
	"crm": ("Future CRM Dashboard", "CRM"),
	"finance": ("Future Finance Dashboard", "Accounting"),
	"cash": ("Future Cash Dashboard", "Payments"),
	"expense": ("Future Expense Dashboard", "Expenses"),
	"people": ("Future People Dashboard", "Tenure"),
	"attendance": ("Future Attendance Dashboard", "Shift & Attendance"),
	"leave": ("Future Leave Dashboard", "Leaves"),
	"payroll": ("Future Payroll Dashboard", "Payroll"),
	"performance": ("Future Performance Dashboard", "Performance"),
	"recruitment": ("Future Recruitment Dashboard", "Recruitment"),
	"hr": ("Future HR Dashboard", "HR Setup"),
	"education": ("Future Education Dashboard", "Education"),
	"gst": ("Future GST Dashboard", "GST India"),
}
HTML = '<div class="tb"><div style="padding:30px;color:#8b9bb4">Loading dashboard…</div></div>'
SCRIPT = """frappe.require(["/assets/future/js/future_cockpit.js", "/assets/future/js/future_cockpit_configs.js"], () =>
	FutureCockpit.mount(root_element, "{key}")
);"""
STYLE_FILE = os.path.join(os.path.dirname(os.path.dirname(__file__)), "dashboards", "cockpit.css")


def ensure():
	if not frappe.db.exists("DocType", "Custom HTML Block"):
		return
	with open(STYLE_FILE) as f:
		style = f.read()
	for key, (block, workspace) in DASHBOARDS.items():
		_ensure_block(block, key, style)
		if frappe.db.exists("Workspace", workspace):
			_ensure_on_workspace(block, workspace, f"future-cockpit-{key}")


def _ensure_block(block: str, key: str, style: str):
	values = {"html": HTML, "script": SCRIPT.format(key=key), "style": style, "private": 0}
	if frappe.db.exists("Custom HTML Block", block):
		doc = frappe.get_doc("Custom HTML Block", block)
		if all(doc.get(k) == v for k, v in values.items()):
			return
		doc.update(values)
		doc.save(ignore_permissions=True)
	else:
		doc = frappe.new_doc("Custom HTML Block")
		doc.update(values)
		doc.insert(ignore_permissions=True, set_name=block)


def _ensure_on_workspace(block: str, workspace: str, block_id: str):
	ws = frappe.get_doc("Workspace", workspace)
	changed = False
	if not any(r.custom_block_name == block for r in ws.get("custom_blocks") or []):
		ws.append("custom_blocks", {"custom_block_name": block, "label": block})
		changed = True
	try:
		content = json.loads(ws.content or "[]")
	except ValueError:
		content = []
	if not any(
		b.get("type") == "custom_block" and b.get("data", {}).get("custom_block_name") == block
		for b in content
	):
		content.insert(
			0, {"id": block_id, "type": "custom_block", "data": {"custom_block_name": block, "col": 12}}
		)
		ws.content = json.dumps(content)
		changed = True
	if changed:
		ws.flags.ignore_links = True
		ws.save(ignore_permissions=True)
