from frappe.tests import IntegrationTestCase

from future.mobile.utils.color import contrast_ratio


class TestContrastRatio(IntegrationTestCase):
	def test_known_ratios(self):
		cases = [
			("#FFFFFF", "#000000", 21.0),
			("#0070AB", "#FFFFFF", 5.38),
			("#8A1538", "#FFFFFF", 9.35),
			("#F5B841", "#FFFFFF", 1.78),
			("#65B4E9", "#141417", 8.11),
			("#0070AB", "#141417", 3.42),
		]
		for a, b, expected in cases:
			with self.subTest(a=a, b=b):
				self.assertAlmostEqual(contrast_ratio(a, b), expected, places=2)

	def test_case_insensitive_and_symmetric(self):
		self.assertAlmostEqual(
			contrast_ratio("#0070ab", "#ffffff"), contrast_ratio("#FFFFFF", "#0070AB"), places=6
		)

	def test_invalid_format_raises(self):
		for bad in ("red", "#FFF", "0070AB", "#GGGGGG", "", None):
			with self.subTest(bad=bad), self.assertRaises(ValueError):
				contrast_ratio(bad, "#FFFFFF")
