"""Send Task (ERPNext -> RASO)"""

from dataclasses import dataclass
from typing import Any

import frappe
from frappe.utils.background_jobs import is_job_enqueued

from raso_sync.api.exporter import export_for_raso, format_xml_response
from raso_sync.raso_sync.doctype.raso_sync_settings.raso_sync_settings import RASOSyncSettings

from ..db.connection import mssql_session
from ..db.exceptions import RASOServerUnavailableError
from ..db.executor import ProcedureBuilder
from ..utils.app_logging import get_logger
from ..utils.system_notifications import notify_server_unavailable
from . import with_msgprint_logging

logger = get_logger("raso_sync.send")


@dataclass
class QueueMark:
	docname: str
	marked_at: Any

	def __json__(self) -> dict[str, Any]:
		"""Serializable form for frappe.as_json"""
		return {"docname": self.docname, "marked_at": self.marked_at}


# Supported export data types
RASO_TYPES = {
	"partners": 1,
	"good_groups": 2,
	"goods": 3,
	"good_prices": 4,
	"product_discounts": 5,
	"group_discounts": 6,
}

# Reverse mapping: export code -> RASO_TYPES key
CODE_TO_RASO_TYPE = {code: name for name, code in RASO_TYPES.items()}

# Mapping from ERPNext DocType to RASO_TYPES numeric codes
DOCTYPE_TO_RASO_TYPE = {
	"Customer": RASO_TYPES["partners"],
	"Item Group": RASO_TYPES["good_groups"],
	"Item": RASO_TYPES["goods"],
	"Item Price": RASO_TYPES["good_prices"],
	"RASO Group Discount": RASO_TYPES["group_discounts"],
	"RASO Product Discount": RASO_TYPES["product_discounts"],
}

# Reverse mapping: export code -> DocType
CODE_TO_DOCTYPE = {code: doctype for doctype, code in DOCTYPE_TO_RASO_TYPE.items()}
QUEUE_DOCTYPE = "RASO Sync Queue Doc"


def _resolve_export_type_code(exp_t):
	if isinstance(exp_t, str):
		return RASO_TYPES.get(exp_t)
	if isinstance(exp_t, int) and exp_t in CODE_TO_RASO_TYPE:
		return exp_t
	return None


def _export_code_to_key(exp_code: int) -> str | None:
	return CODE_TO_RASO_TYPE.get(exp_code)


def _normalize_export_types(export_type: str | int | list[str | int] | None) -> list[str]:
	if export_type is None or export_type == "all":
		raw_types = list(RASO_TYPES.keys())
	elif isinstance(export_type, str | int):
		raw_types = [export_type]
	elif not isinstance(export_type, list):
		raise TypeError("export_type must be a string, integer, list, or None.")
	else:
		raw_types = export_type

	types_to_export = []
	for exp_t in raw_types:
		code = _resolve_export_type_code(exp_t)
		if code is None:
			raise ValueError(f"Invalid export type: {exp_t}.")

		name = _export_code_to_key(code)
		if not name:
			raise ValueError(f"Could not normalize export type: {exp_t}.")

		if name not in types_to_export:
			types_to_export.append(name)

	return types_to_export


def _update_or_insert_queue_mark(doctype: str, docname: str, method: str) -> None:
	"""Helper function to update or insert a mark in the RASO Sync Queue Doc for a given document event."""

	previous_value = (
		frappe.db.get_value(
			QUEUE_DOCTYPE,
			{"source_doctype": doctype, "source_name": docname},
			["name", "has_delete", "last_event"],
			as_dict=True,
		)
		or {}
	)

	previous_has_delete = (
		previous_value.get("has_delete") or previous_value.get("last_event") == "after_delete"
	)
	value = {
		"source_doctype": doctype,
		"source_name": docname,
		"last_event": method,
		"marked_at": frappe.utils.now(),
		"has_delete": 1 if previous_has_delete or method == "after_delete" else 0,
	}
	existing_name = previous_value.get("name")

	if existing_name:
		frappe.db.set_value(QUEUE_DOCTYPE, existing_name, value, update_modified=False)
		return

	try:
		frappe.get_doc({"doctype": QUEUE_DOCTYPE, **value}).insert(ignore_permissions=True)
	except frappe.DuplicateEntryError:
		existing_name = frappe.db.get_value(
			QUEUE_DOCTYPE,
			{"source_doctype": doctype, "source_name": docname},
			"name",
		)
		if existing_name:
			frappe.db.set_value(QUEUE_DOCTYPE, existing_name, value, update_modified=False)


def _cleanup_persisted_queue_docs(
	doctype: str,
	marks: list[QueueMark],
) -> None:
	for mark in marks:
		docname = mark.docname
		marked_at = mark.marked_at
		if not isinstance(docname, str) or not docname:
			continue

		filters = {"source_doctype": doctype, "source_name": docname}
		if marked_at is not None:
			filters["marked_at"] = marked_at

		try:
			frappe.db.delete(QUEUE_DOCTYPE, filters)
			frappe.db.commit()
		except Exception as cleanup_error:
			logger.warning(
				"Queue mark retained after concurrent update for %s %s: %s", doctype, docname, cleanup_error
			)


def execute_send_task(
	export_type=None,
	date_from=None,
	queue_marks=None,
	full_sync_doctypes=None,
):
	"""
	Enqueue the send task to export data to RASO.
	Returns 'queued' if enqueued, 'skipped' if already running
	"""
	# Define unique job ID to prevent parallel execution
	job_id = "raso_sync_send_task_worker"

	if is_job_enqueued(job_id):
		return "skipped"

	frappe.enqueue(
		"raso_sync.tasks.send.execute_send_task_worker",
		job_id=job_id,
		queue="long",
		export_type=export_type,
		date_from=date_from,
		queue_marks=queue_marks,
		full_sync_doctypes=full_sync_doctypes,
	)

	return "queued"


def mark_doctype_for_sync(doc, method):
	"""
	Marks a document as needing sync via the RASO Sync Queue Doc.
	This is called from document events.
	"""
	if doc.doctype not in DOCTYPE_TO_RASO_TYPE:
		logger.debug("Ignoring document event for unsupported doctype %s", doc.doctype)
		return {"status": "ignored", "doctype": doc.doctype}

	if doc.doctype == "Item Price" and not doc.get("selling"):
		return

	# RASO links prices to items via barcodes
	if doc.doctype == "Item" and doc.has_value_changed("barcodes") and len(doc.get("barcodes")) > 0:
		item_code = doc.get("item_code")
		price_docs = frappe.get_all(
			"Item Price",
			filters={"item_code": item_code, "selling": 1},
			fields=["name"],
		)
		for price_doc in price_docs:
			_update_or_insert_queue_mark("Item Price", price_doc.name, method)
			logger.debug(
				"Marked Item Price %s for sync due to barcode change in Item %s", price_doc.name, item_code
			)
	# A package price change flips the Item between package content and a custom price, so the Item has to be resent too.
	if doc.doctype == "Item Price" and doc.has_value_changed("price_list_rate"):
		item_doc = frappe.get_doc("Item", doc.get("item_code"))
		if item_doc.get("stock_uom") != doc.get("uom"):
			_update_or_insert_queue_mark("Item", item_doc.name, method)
			logger.debug(
				"Marked Item %s for sync due to price change in Item Price %s with different UOM",
				item_doc.name,
				doc.name,
			)

	_update_or_insert_queue_mark(doc.doctype, doc.name, method)
	logger.debug("Marked %s %s for sync due to event %s", doc.doctype, doc.name, method)
	return {"status": "marked", "doctype": doc.doctype, "event": method}


def process_queued_marks():
	"""
	Scheduler worker that checks persisted DocType queue marks and enqueues a send task.

	Behaviour:
	- Reads per-document queue rows from RASO Sync Queue Doc.
	- Enqueues a single consolidated send task with exact pending document targets.
	- If any marked event was a delete, we perform a full sync for that DocType.
	- Clears processed queue marks after enqueuing.
	"""
	marks: dict[str, dict[str, Any]] = {}

	queue_rows = frappe.get_all(
		QUEUE_DOCTYPE,
		fields=["source_doctype", "source_name", "last_event", "has_delete", "marked_at"],
		filters={"source_doctype": ["in", list(DOCTYPE_TO_RASO_TYPE.keys())]},
		limit_page_length=0,
	)

	for row in queue_rows:
		doctype = row.get("source_doctype")
		docname = row.get("source_name")
		if not isinstance(doctype, str) or not isinstance(docname, str) or not doctype or not docname:
			continue

		if doctype not in marks:
			marks[doctype] = {"marks": [], "has_delete": False}

		if not any(mark.docname == docname for mark in marks[doctype]["marks"]):
			marks[doctype]["marks"].append(QueueMark(docname, row.get("marked_at")))

		row_has_delete = bool(row.get("has_delete")) or row.get("last_event") == "after_delete"
		marks[doctype]["has_delete"] = bool(marks[doctype]["has_delete"]) or row_has_delete

	if not marks:
		return

	# Enqueue a send task with exact doc targets and full-sync fallback for deletes
	needs_export = []
	queue_marks: dict[str, list[QueueMark]] = {}
	full_sync_doctypes: list[str] = []

	for doctype, info in marks.items():
		export_type = DOCTYPE_TO_RASO_TYPE.get(doctype)
		if export_type and export_type not in needs_export:
			needs_export.append(export_type)

		queue_marks[doctype] = info.get("marks") or []

		if info.get("has_delete"):
			if doctype not in full_sync_doctypes:
				full_sync_doctypes.append(doctype)

	result = execute_send_task(
		export_type=needs_export,
		date_from=None,
		queue_marks=queue_marks,
		full_sync_doctypes=full_sync_doctypes,
	)
	logger.info("Enqueued detailed send task for doctypes %s, result: %s", list(marks.keys()), result)


@mssql_session
@with_msgprint_logging(logger)
def execute_send_task_worker(
	export_type: str | int | list[str | int] | None = None,
	date_from: str | None = None,
	queue_marks: dict[str, list[QueueMark]] | None = None,
	full_sync_doctypes: list[str] | None = None,
	inform_user: bool = False,
):
	"""
	NEEDS TO BE ENQUEUED WITH JOB-ID: raso_sync_send_task_worker

	Worker function that performs the actual export and sending.

	Args:
	    export_type (str | int | list[str | int] | None): Type(s) of data to export,
	        as names or numeric codes, or None for all types
		    date_from (str, optional): Only records modified at or after this timestamp
		        (YYYY-MM-DD or ISO datetime)
	    queue_marks (dict[str, list[QueueMark]] | None): Queue marks captured before enqueueing
	    full_sync_doctypes (list[str] | None): Doctypes that require full-sync fallback
			inform_user (bool): Whether to inform the user via real-time message (default: False)
	"""
	results = {
		"total_exported": 0,
		"errors": [],
	}

	try:
		types_to_export = _normalize_export_types(export_type)
		full_sync_doctypes_set = set(full_sync_doctypes or [])

		logger.info("Started for %s", types_to_export)

		for exp_type in types_to_export:
			try:
				exp_code = _resolve_export_type_code(exp_type)
				doctype = CODE_TO_DOCTYPE.get(exp_code)
				target_docnames = [mark.docname for mark in (queue_marks or {}).get(doctype, [])]
				force_full_sync = doctype in full_sync_doctypes_set

				record_count = export_and_send_type(
					export_type=exp_type,
					date_from=date_from,
					docnames=target_docnames,
					force_full_sync=force_full_sync,
				)

				results["total_exported"] += record_count
				if doctype:
					_cleanup_persisted_queue_docs(
						doctype,
						(queue_marks or {}).get(doctype, []),
					)
					if record_count:
						_mark_sent(doctype, target_docnames)
				frappe.publish_realtime(
					event="msgprint",
					message={
						"message": frappe._("{0} records of {1} were sent to RASO").format(
							record_count,
							frappe._(CODE_TO_DOCTYPE.get(_resolve_export_type_code(exp_type), exp_type)),
						),
						"alert": 1,
					},
					room="all",
				)

			except RASOServerUnavailableError:
				raise
			except Exception as e:
				results["errors"].append(f"Export type {exp_type} failed: {e!s}")
				logger.exception("Failed to export and send type %s", exp_type)

		logger.info("Send Task is completed. Exported records %s", results["total_exported"])
		if results["total_exported"] > 0:
			RASOSyncSettings.update_last_data_export()
		if results["errors"]:
			frappe.log_error(
				"RASO Sync: Send task completed with errors",
				"; ".join(results["errors"]),
			)

	except RASOServerUnavailableError as e:
		logger.error("RASO server unavailable %s", str(e), exc_info=True)
		notify_server_unavailable()
	except Exception:
		logger.exception("Fatal error")
		raise


def _mark_sent(doctype: str, docnames: list[str]) -> None:
	"""Remember which product discount rows went out."""
	if doctype != "RASO Product Discount":
		return

	try:
		from raso_sync.raso_sync.doctype.raso_product_discount.raso_product_discount import (
			mark_sent,
		)

		mark_sent(docnames)
	except Exception:
		logger.warning("Could not record the sent product discount rows", exc_info=True)


def export_and_send_type(
	export_type, date_from=None, docnames: list[str] | None = None, force_full_sync=False
):
	"""
	Export a single data type from ERPNext and send to RASO.

	Args:
	    export_type (str): Type of data to export RASO_TYPE
	    date_from (str, optional): Only records modified at or after this timestamp

	Returns the number of records exported

	Raises:
	    Exception: If export or send fails
	"""

	export_type = _resolve_export_type_code(export_type)
	if export_type is None:
		raise ValueError("Invalid export type. Must be one of the defined keys or numbers in RASO_TYPES.")

	if force_full_sync:
		export_data = export_for_raso(export_type, full_sync=1)
	elif docnames:
		export_data = export_for_raso(export_type, full_sync=0, docnames=docnames)
	else:
		export_data = export_for_raso(export_type, full_sync=0 if date_from else 1, date_from=date_from)

	if export_data.tag == "Error":
		raise Exception(export_data.findtext("Message") or "unknown error")

	logger.debug("Exporting type %s...", export_type)

	record_count = len(export_data)
	logger.debug("Exported %s records of type %s from ERPNext", record_count, export_type)

	if record_count == 0:
		return 0

	xml_payload = format_xml_response(export_data)

	sync_import_id = insert_to_raso(data_type=export_type, sync_data=xml_payload)
	logger.debug("Sent type %s to RASO (SyncDataImportId: %s)", export_type, sync_import_id)

	return record_count


def insert_to_raso(data_type, sync_data):
	"""
	Uses ie.usp_SyncDataImport_i stored procedure to insert new import records to RASO database.

	Args:
	    data_type (int): Data type identifier
	    sync_data (str): Data payload

	Returns:
	    int: SyncDataImportId of the newly created record

	Raises:
	    Exception: If database insert fails
	"""
	params = {
		"DataType": data_type,
		"DataProvider": "KVITAS",  # defines which API contract RASO follows, more information in RASO UI of Common configuration, setting 63
		"SyncData": sync_data,
	}

	result = ProcedureBuilder.execute_procedure("ie.usp_SyncDataImport_i", params)

	if isinstance(result, dict) and result.get("result_set") and len(result["result_set"]) > 0:
		sync_import_id = result["result_set"][0].get("SyncDataImportId")
	else:
		sync_import_id = result.get("SyncDataImportId") if result else None

	if not sync_import_id:
		frappe.log_error(
			"No SyncDataImportId in RASO send task",
			f"RASO Sync: insert_to_raso failed, data_type={data_type}, result: {result}",
		)
		raise Exception("No SyncDataImportId returned from RASO database.")

	logger.debug("Created import record %s in RASO", sync_import_id)
	return sync_import_id
