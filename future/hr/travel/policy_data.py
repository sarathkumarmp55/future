"""The client's Travel & Reimbursement Policy (FHP001, 01-07-2026) as data: the values Apply Travel
Defaults (future.hr.travel.defaults) seeds into Future HR Settings. HR edits the settings, not this file."""

from future.hr.travel.policy import ASSOCIATES, MIDDLE, PRIMARY, TOP

# Annexure 1: grade -> entries; an entry is its Annexure wording followed by the other names that
# match it (abbreviations, singulars, plurals). Designations are matched without regard to case or spacing.
ANNEXURE = {
	TOP: (
		("Chairman",),
		("Managing Director", "MD"),
		("CEO", "Chief Executive Officer"),
		("COO", "Chief Operating Officer"),
		("CFO", "Chief Financial Officer"),
		("CTO", "Chief Technology Officer"),
		("Director",),
		("Senior Vice President", "SVP"),
		("Vice President", "VP"),
		("Associate Vice President", "AVP"),
	),
	MIDDLE: (
		("General Manager", "GM"),
		("Deputy General Manager", "DGM"),
		("Associate General Manager", "AGM"),
	),
	PRIMARY: (
		("Senior Manager",),
		("Manager",),
		("Associate Manager",),
		("Assistant Manager",),
		("Academic Director",),
		("Academic/Zonal Head", "Academic Head", "Zonal Head"),
		("Academic/Zonal Coordinator", "Academic Coordinator", "Zonal Coordinator"),
		("Faculties", "Faculty"),
	),
	ASSOCIATES: (
		("Team Leads", "Team Lead", "Team Leader", "Team Leaders"),
		(
			"Senior Associates / Executives",
			"Senior Associate",
			"Senior Associates",
			"Senior Executive",
			"Senior Executives",
		),
		("Associates / Executives", "Associate", "Associates", "Executive", "Executives"),
		(
			"Junior Associates / Executives",
			"Junior Associate",
			"Junior Associates",
			"Junior Executive",
			"Junior Executives",
		),
	),
}

# City classification; each city followed by other names it goes by (and its metro area's cities).
# Any other city is category C.
CITIES = {
	"A": (
		("Bengaluru", "Bangalore"),
		("Chennai", "Madras"),
		(
			"Delhi NCR",
			"Delhi",
			"New Delhi",
			"Gurugram",
			"Gurgaon",
			"Noida",
			"Greater Noida",
			"Ghaziabad",
			"Faridabad",
		),
		("Hyderabad", "Secunderabad"),
		("Kolkata", "Calcutta"),
		("Mumbai", "Bombay", "Navi Mumbai", "Thane"),
		("Pune",),
		("Ahmedabad",),
	),
	"B": (
		("Kochi", "Cochin", "Ernakulam"),
		("Thiruvananthapuram", "Trivandrum"),
		("Kozhikode", "Calicut"),
		("Coimbatore",),
		("Mysuru", "Mysore"),
		("Indore",),
		("Jaipur",),
		("Lucknow",),
		("Bhubaneswar",),
		("Chandigarh",),
		("Nagpur",),
		("Visakhapatnam", "Vizag"),
		("Vijayawada",),
	),
}

# Local conveyance: (grade, vehicle, rate per km, km limit per day, odometer photos required).
# The policy groups Middle and Primary Management; Associates have no four-wheeler rate.
CONVEYANCE = (
	(TOP, "Four-Wheeler", 12, 100, 0),
	(TOP, "Two-Wheeler", 7, 50, 0),
	(MIDDLE, "Four-Wheeler", 10, 100, 1),
	(MIDDLE, "Two-Wheeler", 5, 50, 1),
	(PRIMARY, "Four-Wheeler", 10, 100, 1),
	(PRIMARY, "Two-Wheeler", 5, 50, 1),
	(ASSOCIATES, "Two-Wheeler", 6, 50, 1),
)

# Daily Allowance rules (Future HR Settings fields): DA by hours on each calendar day of the trip
# (under 6 h nil, 6-12 h 50 %, 12 h and above full) and the share of the day's DA each meal provided
# takes off.
DA_RULES = {
	"travel_da_half_day_hours": 6,
	"travel_da_full_day_hours": 12,
	"travel_da_half_day_pct": 50,
	"travel_meal_breakfast_pct": 20,
	"travel_meal_lunch_pct": 40,
	"travel_meal_dinner_pct": 40,
}
# The other numbers Apply Travel Defaults fills in (Future HR Settings fields), as DA_RULES.
SETTINGS_DEFAULTS = {
	**DA_RULES,
	"travel_settlement_working_days": 7,
	"travel_odometer_max_mb": 8,
}
# Settings whose 0 means "not set" (the server uses the default): Apply Travel Defaults fills a 0 too.
ZERO_IS_UNSET = frozenset({"travel_odometer_max_mb"})

CITY_CATEGORIES = ("A", "B", "C")
# per day (DA) and per night incl. taxes (hotel), by city category A / B / C
DA = {
	TOP: (1500, 1250, 1000),
	MIDDLE: (1000, 1000, 800),
	PRIMARY: (750, 600, 600),
	ASSOCIATES: (600, 500, 500),
}
HOTEL = {
	TOP: (8000, 6000, 4500),
	MIDDLE: (3500, 3000, 2500),
	PRIMARY: (2500, 2500, 2000),
	ASSOCIATES: (2000, 2000, 1750),
}

# Fare classes per mode, highest first: the canonical strings (the PDF's wording) the engine and the
# apps use. Bus classes do not form one ladder, so each grade's bus list is given in full below.
FARE_CLASSES = {
	"Air": ("Business", "Premium Economy", "Economy"),
	"Rail": ("AC 1-Tier", "AC 2-Tier", "AC 3-Tier", "AC Chair Car", "Sleeper", "Second Sitting / General"),
	"Bus": ("Volvo", "Multi-Axle", "AC Sleeper", "Semi-Sleeper", "AC Seater", "Non-AC Sleeper"),
}
NO_VANDE_BHARAT = "Excluding Vande Bharat trains"


def _from(mode, entitled):
	"""The entitled class and every cheaper class of the mode (ruling TR-1/TR-4: cumulative)."""
	classes = FARE_CLASSES[mode]
	return classes[classes.index(entitled) :]


# Travel entitlement matrix: grade -> mode -> classes allowed; (Air) classes needing approval
FARES = {
	TOP: {
		"Air": _from("Air", "Business"),
		"Rail": _from("Rail", "AC 1-Tier"),
		"Bus": ("Volvo", "Multi-Axle", "AC Sleeper", "Semi-Sleeper", "AC Seater", "Non-AC Sleeper"),
	},
	MIDDLE: {
		"Air": _from("Air", "Economy"),
		"Rail": _from("Rail", "AC 2-Tier"),
		"Bus": ("Volvo", "AC Sleeper", "Semi-Sleeper", "AC Seater", "Non-AC Sleeper"),
	},
	PRIMARY: {
		"Air": _from("Air", "Economy"),
		"Rail": _from("Rail", "AC 3-Tier"),
		"Bus": ("AC Sleeper", "Semi-Sleeper", "AC Seater", "Non-AC Sleeper"),
	},
	ASSOCIATES: {
		"Air": _from("Air", "Economy"),
		"Rail": _from("Rail", "Sleeper"),
		"Bus": ("AC Seater", "Semi-Sleeper", "Non-AC Sleeper"),
	},
}
# "Economy (Approval Required)"
FARE_APPROVAL = {(PRIMARY, "Air", "Economy"), (ASSOCIATES, "Air", "Economy")}
# "(Excluding Vande Bharat Trains)": the rows get the Excluding Vande Bharat check and the remark
FARE_NO_VANDE_BHARAT = {(PRIMARY, "Rail"), (ASSOCIATES, "Rail")}
FARE_REMARKS = {key: NO_VANDE_BHARAT for key in FARE_NO_VANDE_BHARAT}

# Approval matrix: nature -> approvers in order
APPROVALS = {
	"Local Conveyance": ("Reporting Manager / Department Head",),
	"Inland Travel": ("Department Head", "HR Head"),
	"Travel Advance": ("Department Head", "HR Head", "Finance Head"),
	"Policy Exception": ("HR Head", "Management"),
	"Upgrade": ("HR Head / Management",),
}
