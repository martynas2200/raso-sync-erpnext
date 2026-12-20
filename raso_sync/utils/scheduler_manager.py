"""
Scheduler Management Utilities for RASO Sync
Provides helper functions to manage dynamic scheduler jobs based on settings.
"""

import frappe

MINUTES_IN_HOUR = 60
MINUTES_IN_WHOLE_DAY = 1440


def _get_scheduled_job_by_method(method_path: str):
	name = frappe.db.get_value("Scheduled Job Type", {"method": method_path}, "name")
	if name:
		return frappe.get_doc("Scheduled Job Type", name)
	return None


def cron_format_every_n_minutes(n):
	"""
	Generate a cron format string for every n minutes.
	For intervals > 59 minutes, approximates using hour-based scheduling.
	"""
	if n == MINUTES_IN_WHOLE_DAY:
		return "0 0 * * *"

	if n < MINUTES_IN_HOUR:
		# Direct minute-based cron
		return f"*/{n} * * * *"

	hours = n // 60
	minutes = n % 60
	return f"{minutes} */{hours} * * *"


def create_or_update_scheduled_job(method, interval=0, enabled=True, cron_format=None):
	"""
	Create or update a Scheduled Job Type with the given parameters.
	``cron_format`` overrides ``interval`` when provided.
	"""
	try:
		# Validate and convert interval, then build cron format
		interval_int = int(interval)
		if cron_format is not None and cron_format.strip() != "":
			cron_format = cron_format.strip()
		elif interval_int <= 0:
			raise ValueError("Interval must be a positive integer (minutes)")
		else:
			cron_format = cron_format_every_n_minutes(interval_int)

		job = _get_scheduled_job_by_method(method)
		if not job:
			job = frappe.new_doc("Scheduled Job Type")
			job.update(
				{
					"method": method,
					"frequency": "Cron",
					"cron_format": cron_format,
					"stopped": 0 if enabled else 1,
				}
			)
			job.insert(ignore_permissions=True)

			return {"status": "created", "enabled": enabled, "cron_format": cron_format}

		stopped_value = 0 if enabled else 1
		has_changes = job.cron_format != cron_format or job.stopped != stopped_value

		if has_changes:
			job.cron_format = cron_format
			job.stopped = stopped_value
			job.save(ignore_permissions=True)
			return {"status": "updated", "enabled": enabled, "cron_format": cron_format}
		else:
			return {"status": "unchanged", "enabled": enabled, "cron_format": cron_format}

	except Exception as e:
		frappe.log_error("RASO: Scheduler Manager", f"Error creating/updating scheduled job {method}: {e}")
		raise


def disable_scheduled_job(method):
	name = frappe.db.get_value("Scheduled Job Type", {"method": method}, "name")
	if not name:
		return False
	job = frappe.get_doc("Scheduled Job Type", name)
	job.stopped = 1
	job.save(ignore_permissions=True)
	return True


def enable_scheduled_job(method):
	name = frappe.db.get_value("Scheduled Job Type", {"method": method}, "name")
	if not name:
		return False
	job = frappe.get_doc("Scheduled Job Type", name)
	job.stopped = 0
	job.save(ignore_permissions=True)
	return True


def delete_scheduled_job(method):
	name = frappe.db.get_value("Scheduled Job Type", {"method": method}, "name")
	if not name:
		return False
	frappe.delete_doc("Scheduled Job Type", name, ignore_permissions=True)
	return True


def get_job_status(method):
	name = frappe.db.get_value("Scheduled Job Type", {"method": method}, "name")
	if not name:
		return None
	job = frappe.get_doc("Scheduled Job Type", name)
	return {
		"name": job.name,
		"method": job.method,
		"frequency": job.frequency,
		"cron_format": job.cron_format,
		"enabled": not job.stopped,
		"last_execution": job.last_execution,
		"next_execution": job.next_execution,
	}
