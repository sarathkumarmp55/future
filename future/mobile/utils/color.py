import re

_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


def _linear(channel: int) -> float:
	c = channel / 255
	return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4


def _luminance(hex_colour: str) -> float:
	if not isinstance(hex_colour, str) or not _HEX.match(hex_colour):
		raise ValueError(f"Expected #RRGGBB colour, got {hex_colour!r}")
	r, g, b = (int(hex_colour[i : i + 2], 16) for i in (1, 3, 5))
	return 0.2126 * _linear(r) + 0.7152 * _linear(g) + 0.0722 * _linear(b)


def contrast_ratio(a: str, b: str) -> float:
	"""WCAG 2.1 contrast ratio between two #RRGGBB colours."""
	la, lb = _luminance(a), _luminance(b)
	hi, lo = max(la, lb), min(la, lb)
	return (hi + 0.05) / (lo + 0.05)
