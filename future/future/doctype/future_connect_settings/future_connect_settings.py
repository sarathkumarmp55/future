from frappe.model.document import Document


class FutureConnectSettings(Document):
	def on_update(self):
		from future.mobile.connect.context import clear_settings_cache

		clear_settings_cache()
