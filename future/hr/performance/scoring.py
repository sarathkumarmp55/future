"""Scorecard arithmetic (client demo): score = rating / 5 x weight; each section out of 100; overall =
quantitative x q% + qualitative x (100 - q)%, q from Future HR Settings. Two decimals throughout."""

from frappe.utils import cint, flt

QUANTITATIVE = "Quantitative"
QUALITATIVE = "Qualitative"
SECTIONS = (QUANTITATIVE, QUALITATIVE)
RATINGS = {
	1: "Poor",
	2: "Needs Improvement",
	3: "Meets Expectations",
	4: "Exceeds Expectations",
	5: "Outstanding",
}


def score(rating: int | None, weight: float) -> float:
	"""An unrated row (None or 0) scores 0."""
	return flt(cint(rating) / 5 * flt(weight), 2)


def overall(quantitative: float, qualitative: float, quant_weight: float) -> float:
	q = flt(quant_weight)
	return flt(flt(quantitative) * q / 100 + flt(qualitative) * (100 - q) / 100, 2)


def totals(rows: list[dict], quant_weight: float) -> dict:
	"""Section totals and overall for the self and the appraiser columns of a scorecard's rows."""
	result = {}
	for who in ("self", "appraiser"):
		section = {name: 0.0 for name in SECTIONS}
		for row in rows:
			if row.get("section") in section:
				section[row.get("section")] += score(row.get(f"{who}_rating"), row.get("weight"))
		result[f"{who}_quantitative"] = flt(section[QUANTITATIVE], 2)
		result[f"{who}_qualitative"] = flt(section[QUALITATIVE], 2)
		result[f"{who}_overall"] = overall(section[QUANTITATIVE], section[QUALITATIVE], quant_weight)
	return result
