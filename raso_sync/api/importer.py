import xml.etree.ElementTree as ET

import frappe

from raso_sync.data_imports.sales import sales_internal
from raso_sync.data_imports.z_reports import z_report_internal


@frappe.whitelist(allow_guest=False)
def import_data():
	"""
	Public API endpoint to accept RASO POS sales data.

	Returns:
	    dict: Response with status and message
	"""
	if not frappe.request.content_type == "application/xml":
		return {
			"status": "error",
			"message": "Invalid content type. Expected application/xml.",
		}

	xml_data = (frappe.request.data or b"").decode("utf-8")
	return import_data_internal(xml_data=xml_data)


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
