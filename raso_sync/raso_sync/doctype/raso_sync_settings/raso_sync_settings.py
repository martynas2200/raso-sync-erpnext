from datetime import time as dt_time

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, get_time

from raso_sync.utils.scheduler_manager import create_or_update_scheduled_job, disable_scheduled_job

SETTINGS_DOCTYPE = "RASO Sync Settings"
DEFAULT_CLEANUP_DAYS = 7
MIN_INTERVAL_MINUTES = 10
MAX_INTERVAL_MINUTES = 1440


class RASOSyncSettings(Document):
	def validate(self):
		"""
		Validate settings before saving
		"""
		self.validate_interval("fetch_sales_interval_minutes", _("Fetch Sales Interval (Minutes)"))
		self.validate_interval("send_check_interval_minutes", _("Send Check Interval (Minutes)"))

	def validate_interval(self, fieldname: str, label: str):
		interval = getattr(self, fieldname, None)
		if interval is None:
			return
		if interval != 0 and not MIN_INTERVAL_MINUTES <= interval <= MAX_INTERVAL_MINUTES:
			frappe.throw(
				_("{0} must be either 0 (disabled) or between {1} and {2} minutes").format(
					label, MIN_INTERVAL_MINUTES, MAX_INTERVAL_MINUTES
				)
			)

	def on_update(self):
		"""
		Update scheduler jobs when settings are saved
		"""
		self.update_scheduler(
			interval="fetch_sales_interval_minutes",
			method="raso_sync.tasks.fetch.execute_fetch_task",
		)
		self.update_scheduler(
			interval="send_check_interval_minutes",
			method="raso_sync.tasks.send.process_queued_marks",
		)
		self.update_scheduler(
			time_string="full_sync_time",
			method="raso_sync.tasks.full_sync.execute_full_sync_task",
		)

	@staticmethod
	def get_settings():
		"""
		Returns the RASO Sync Settings as a dict
		If settings don't exist, creates default settings
		"""
		try:
			settings = frappe.get_doc("RASO Sync Settings")
			return settings
		except frappe.DoesNotExistError:
			settings = frappe.new_doc("RASO Sync Settings")
			settings.insert(ignore_permissions=True)
			return settings

	@staticmethod
	def get_cleanup_days():
		"""Days after the end date before an ended discount is removed. 0 keeps it forever."""
		value = frappe.db.get_single_value(SETTINGS_DOCTYPE, "discount_cleanup_days")
		return cint(value) if value is not None else DEFAULT_CLEANUP_DAYS

	@staticmethod
	def get_item_group_sync_root():
		"""Configured Sync Root Item Group row: ``name``, ``lft``, ``rgt``, ``raso_id``."""
		root_name = frappe.db.get_single_value(SETTINGS_DOCTYPE, "root_item_group")
		if not root_name:
			frappe.throw(_("Configure the Sync Root Item Group in RASO Sync Settings."))

		root = frappe.db.get_value("Item Group", root_name, ["name", "lft", "rgt", "raso_id"], as_dict=True)
		if not root or not root.get("lft") or not root.get("rgt"):
			frappe.throw(
				_(
					"Configured Sync Root Item Group {0} was not found or has no nested-set bounds (lft/rgt)."
				).format(root_name)
			)

		return root

	@staticmethod
	def update_last_sale_import():
		"""
		Update the last sale import timestamp
		"""
		frappe.db.set_value(
			"RASO Sync Settings",
			"RASO Sync Settings",
			"last_sale_import",
			frappe.utils.now(),
		)
		frappe.publish_realtime("raso_sync_status_update", {"last_sale_import": frappe.utils.now()})

	@staticmethod
	def update_last_data_export():
		"""
		Update the last data export timestamp
		"""
		frappe.db.set_value(
			"RASO Sync Settings",
			"RASO Sync Settings",
			"last_data_export",
			frappe.utils.now(),
		)
		frappe.publish_realtime("raso_sync_status_update", {"last_data_export": frappe.utils.now()})

	@staticmethod
	def get_payment_method_mapping(payment_code: str):
		"""
		Get the Frappe payment method for a RASO payment code
		"""
		settings = RASOSyncSettings.get_settings()

		# Check if there's a custom mapping
		for mapping in settings.payment_mappings:
			if mapping.raso_payment_code == payment_code:
				return mapping.frappe_payment_method

		frappe.log_error("Missing payment mapping", f"RASO payment code: {payment_code}")

		# ---- try to fallback ----------------------------------------
		default_mappings = {
			"0": "Cash",
			"2": "Credit Card",
		}

		default_payment_method = default_mappings.get(payment_code, "Other")

		# Check if the default mapping even exists in Frappe DB
		frappe_payment_methods = [pm.name for pm in frappe.get_all("Mode of Payment")]
		if frappe_payment_methods:
			if default_payment_method in frappe_payment_methods:
				return default_payment_method
			else:
				frappe.log_error(
					"Fallback failed - missing Payment Method",
					f"Payment Method '{default_payment_method}' for RASO code '{payment_code}' is missing.",
				)
				return None
		return None

	@staticmethod
	def get_sales_person_from_employee(employee_code):
		"""
		Get the sales person linked to a RASO employee code
		"""
		settings = RASOSyncSettings.get_settings()

		for mapping in settings.employee_mappings:
			if mapping.raso_employee_code == employee_code:
				return mapping.sales_person

		return None

	def update_scheduler(self, method: str, interval: str | None = None, time_string: str | None = None):
		"""
		Create or update a scheduler job.
		If the interval is 0 or None, disables the scheduler.

		Args:
		    method: The method to be called by the scheduler
		    interval: Field name containing the interval in minutes
		    time_string: Field name containing the time string (HH:MM format) to convert to cron
		"""
		# Get the actual value from the field name
		time_value = getattr(self, time_string, None) if time_string else None
		interval_value = getattr(self, interval, None) if interval else None

		parsed_time = get_time(time_value) if time_value else None

		if parsed_time and parsed_time != dt_time.min:
			# Time string-based scheduling
			try:
				cron_expression = f"{parsed_time.minute} {parsed_time.hour} * * *"
				create_or_update_scheduled_job(
					method=method,
					cron_format=cron_expression,
				)
			except Exception as e:
				frappe.log_error(f"Error setting {method} scheduler: {e}", "Scheduler Update")
				disable_scheduled_job(method)
		elif interval_value and int(interval_value) > 0:
			create_or_update_scheduled_job(
				method=method,
				interval=int(interval_value),
			)
		else:
			disable_scheduled_job(method)
