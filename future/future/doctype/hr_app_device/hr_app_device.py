"""One row per app install that may receive push notifications (Plan 5 R9).

Rows are written only by future.mobile.api.v1.push (register/unregister) and pruned by
future.mobile.push.devices.prune_devices. The FCM token itself is never stored: `sealed_token` is the
relay's sealed form (only the relay can open it) and `token_sha256` its digest for de-duplication.
"""

from frappe.model.document import Document


class HRAppDevice(Document):
	pass
