import frappe
from frappe import _

SUPPORTED_LANGUAGES = ("en", "ar")


@frappe.whitelist(methods=["POST"])
def set_language(lang: str) -> dict:
	"""Set the signed-in user's UI language."""
	if lang not in SUPPORTED_LANGUAGES:
		frappe.throw(_("Unsupported language."), frappe.ValidationError)
	frappe.db.set_value("User", frappe.session.user, "language", lang)
	frappe.clear_cache(user=frappe.session.user)
	return {"language": lang}
