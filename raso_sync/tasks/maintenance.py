from collections import Counter
from datetime import timedelta

import frappe
from frappe.utils import get_datetime, now_datetime
from frappe.utils.background_jobs import is_job_enqueued

from ..db.connection import mssql_session
from ..utils.app_logging import get_logger
from . import get_exports, process_export_record, update_export_status, with_msgprint_logging

logger = get_logger("raso_sync.fetch")
STUCK_PROCESSING_MINUTES = 60


def execute_maintenance_task():
	"""
	Enqueue the maintenance task to check and retry previous import errors.
	"""
	job_id = "raso_sync_maintenance_task_worker"

	if is_job_enqueued(job_id):
		return

	frappe.enqueue(
		"raso_sync.tasks.maintenance.execute_maintenance_task_worker",
		job_id=job_id,
		enqueue_after_commit=True,
		queue="long",
	)


def cleanup_expired_discounts() -> None:
	"""Delete discount campaigns and group rules that ended long ago."""
	from raso_sync.raso_sync.doctype.raso_group_discount.raso_group_discount import (
		cleanup_expired_group_discounts,
	)
	from raso_sync.raso_sync.doctype.raso_product_discount.raso_product_discount import (
		cleanup_expired_campaigns,
	)

	removed = {}
	for doctype, cleanup in (
		("RASO Product Discount", cleanup_expired_campaigns),
		("RASO Group Discount", cleanup_expired_group_discounts),
	):
		try:
			removed[doctype] = cleanup()
		except Exception:
			logger.warning("Could not clean up expired %s documents", doctype, exc_info=True)
			removed[doctype] = 0

	if any(removed.values()):
		logger.info("Removed expired discount documents: %s", removed)


@mssql_session
@with_msgprint_logging(logger)
def execute_maintenance_task_worker(inform_user=False):
	"""
	NEEDS TO BE ENQUEUED WITH JOB-ID: raso_sync_maintenance_task_worker

	Worker function that performs checking for previous import errors and retries processing them.

	:param inform_user: If True, sends log messages to users via frappe.msgprint
	"""
	logger.debug("Starting Maintenance Task")

	fetch_period = frappe.db.get_single_value("RASO Sync Settings", "fetch_sales_interval_minutes")
	if not fetch_period:
		logger.warning("Fetch period is not set. Skipping maintenance task.")
		return

	try:
		error_exports = check_for_errors_in_previous_imports()

		if error_exports:
			logger.info("Maintenance Task completed. Processed %d error records", len(error_exports))
		else:
			logger.debug("Maintenance Task completed. No error records found")

	except Exception as e:
		logger.exception("Maintenance Task")
		raise e  # job is marked as Failed.


def is_stuck_processing(export_record):
	changed = export_record.get("EditDate") or export_record.get("RecDate")
	if not changed:
		return False
	return get_datetime(changed) <= now_datetime() - timedelta(minutes=STUCK_PROCESSING_MINUTES)


def check_for_errors_in_previous_imports():
	"""
	Retry exports with Status 3 (Error), 4 (Partial Success), or 2 (Processing)
	left stuck past STUCK_PROCESSING_MINUTES.

	Returns the list of export records that were processed
	"""
	error_exports = get_exports(status=3) + get_exports(status=4)
	error_exports += [record for record in get_exports(status=2) if is_stuck_processing(record)]

	if not error_exports:
		return []

	logger.info("Found %d previous import errors to retry", len(error_exports))
	results = Counter()

	# Retry processing each error export
	for export_record in error_exports:
		sync_id = export_record.get("SyncDataExportId")

		try:
			status = process_export_record(export_record)
			results[status] += 1
		except Exception:
			results["failed"] += 1
			logger.exception("Error while retrying export %d record", sync_id)
			document = frappe.log_error("RASO Retry of Failed Export")
			error_name = document.name if document else ""
			message = f"See error log {error_name} for details in ERPNext."
			try:
				update_export_status(sync_id, status=3, message=message)
			except Exception:
				logger.error("Could not reset export %s to Error", sync_id)

	logger.info(
		"Maintenance task completed. Processed: %s, Success: %s, Partial: %s, Failed: %s",
		len(error_exports),
		results.get("success", 0),
		results.get("partial_success", 0),
		results.get("failed", 0),
	)

	return error_exports
