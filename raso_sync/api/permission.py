import functools

import frappe

SYNC_ROLES = ("Raso Sync User", "System Manager")


def requires_sync_role(fn):
	"""Restrict a whitelisted endpoint to RASO sync users."""

	@functools.wraps(fn)
	def wrapper(*args, **kwargs):
		frappe.only_for(SYNC_ROLES)
		return fn(*args, **kwargs)

	return wrapper


def has_app_permission() -> bool:
	"""Whether the RASO Sync tile shows on the apps screen for the current user."""
	return frappe.has_permission("RASO Sync Settings", "read")
