from frappe.model.document import Document


class SocialPostLike(Document):
	def autoname(self):
		# One like per user and post: a second insert is a DuplicateEntryError.
		self.name = f"{self.post}-{self.user}"
