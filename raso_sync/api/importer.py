import xml.etree.ElementTree as ET

import frappe

from raso_sync.api.permission import requires_sync_role
from raso_sync.data_imports.sales import sales_internal
from raso_sync.data_imports.z_reports import z_report_internal

XML_MIMETYPES = ("application/xml", "text/xml")


@frappe.whitelist(allow_guest=False)
@requires_sync_role
def import_data():
	"""
	Public API endpoint to import RASO XML payloads.

	Returns:
	    dict: Response with status and message
	"""
	if (frappe.request.mimetype or "").lower() not in XML_MIMETYPES:
		frappe.local.response["http_status_code"] = 415
		return {
			"status": "error",
			"message": "Invalid content type. Expected application/xml.",
		}

	xml_data = (frappe.request.data or b"").decode("utf-8")
	result = import_data_internal(xml_data=xml_data)
	if result.get("status") == "error":
		frappe.local.response["http_status_code"] = 422 if result.get("results") else 400
	return result


def import_data_internal(xml_data=None):
	"""
	Parse a RASO payload once and dispatch it on the root element.

	Args:
	    xml_data (str|None): XML payload

	Returns:
	    dict: Response with status and message
	"""
	if not xml_data:
		return {
			"status": "error",
			"message": "No XML data found in the request.",
		}

	try:
		root = ET.fromstring(xml_data)
	except ET.ParseError as e:
		return {
			"status": "error",
			"message": f"Invalid XML data: {e!s}",
		}

	root_tag = root.tag.strip()
	if root_tag == "SalesZReportsDataSync":
		return z_report_internal(xml_data=xml_data)

	# Sales and returns, invoices share this root;
	if root_tag == "SalesSync":
		return sales_internal(xml_data=xml_data)

	frappe.log_error(
		"RASO Import - Unknown Root Element",
		f"Root element <{root_tag}> is not supported. XML Data:\n{xml_data}",
	)
	return {
		"status": "error",
		"message": f"Unsupported XML root element: {root_tag}",
	}
