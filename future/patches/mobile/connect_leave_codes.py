import frappe

from future.mobile.connect import codes

SETTINGS = "Future Connect Settings"


def execute():
	"""One Leave Codes row per Leave Type that has none: the mapped types keep CL/SL/EL/DOT/COFF,
	MCO is "MCO", the rest get initials (first three letters on a clash). Leave Without Pay types
	are skipped (the app shows LOP). Safe to run again."""
	settings = frappe.get_doc(SETTINGS)
	frappe.local.connect_settings = None
	taken = {r.code for r in settings.leave_codes}
	have = {r.leave_type for r in settings.leave_codes}
	mapped = {settings.get(field): code for field, code in codes.SETTING_CODES.items() if settings.get(field)}
	if settings.mco_leave_type:
		mapped[settings.mco_leave_type] = codes.MCO_CODE
	types = frappe.get_all("Leave Type", fields=["name", "is_lwp"], order_by="name asc")
	reserved = set(mapped.values()) | codes.RESERVED
	added = False
	# the mapped types first, so no other type's initials take their code
	for t in sorted(types, key=lambda t: t.name not in mapped):
		if t.name in have or t.is_lwp or t.name == "Leave Without Pay":
			continue
		code = mapped.get(t.name)
		if not code or code in taken:
			code = codes.initials(t.name, taken | reserved)
		taken.add(code)
		settings.append("leave_codes", {"leave_type": t.name, "code": code})
		added = True
	if added:
		settings.flags.ignore_permissions = True
		settings.flags.ignore_links = True  # other settings may name a leave type this site lacks
		settings.save()
