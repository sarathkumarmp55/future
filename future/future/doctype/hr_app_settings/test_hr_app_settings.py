import frappe
from frappe.tests import IntegrationTestCase


class TestHRAppSettings(IntegrationTestCase):
	def _settings(self, light=None, dark=None):
		doc = frappe.get_single("HR App Settings")
		doc.accent_light = light
		doc.accent_dark = dark
		return doc

	def test_light_only_rejected(self):
		with self.assertRaises(frappe.ValidationError):
			self._settings(light="#8A1538").save()

	def test_dark_only_rejected(self):
		with self.assertRaises(frappe.ValidationError):
			self._settings(dark="#65B4E9").save()

	def test_low_contrast_light_rejected_with_ratio(self):
		with self.assertRaises(frappe.ValidationError) as ctx:
			self._settings(light="#F5B841", dark="#65B4E9").save()
		self.assertIn("1.78", str(ctx.exception))

	def test_low_contrast_dark_rejected_with_ratio(self):
		with self.assertRaises(frappe.ValidationError) as ctx:
			self._settings(light="#8A1538", dark="#0070AB").save()
		self.assertIn("3.42", str(ctx.exception))

	def test_valid_pair_saves(self):
		self._settings(light="#8A1538", dark="#65B4E9").save()

	def test_both_empty_saves(self):
		self._settings().save()

	def test_malformed_colour_is_validation_error(self):
		with self.assertRaises(frappe.ValidationError) as ctx:
			self._settings(light="red", dark="#65B4E9").save()
		self.assertNotIsInstance(ctx.exception, ValueError)
		self.assertIn("#RRGGBB", str(ctx.exception))

	def test_whitespace_values_are_empty(self):
		doc = self._settings(light="   ", dark="  ")
		doc.save()
		self.assertFalse(doc.accent_light)
		self.assertFalse(doc.accent_dark)

	def test_whitespace_with_valid_other_rejected(self):
		with self.assertRaises(frappe.ValidationError):
			self._settings(light="  ", dark="#65B4E9").save()
