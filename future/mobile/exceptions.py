import frappe


class MobileSignInNotConfigured(frappe.ValidationError):
	"""The site has no mobile OAuth client or no default company yet."""


class SocialLoginNotAllowed(frappe.ValidationError):
	"""social_login_url refused: the provider is not an enabled Social Login Key, or redirect_to
	is not this site's OAuth authorize URL for the mobile client."""

	http_status_code = 417
