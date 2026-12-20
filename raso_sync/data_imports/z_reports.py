import traceback
import xml.etree.ElementTree as ET

import frappe
from frappe.utils import cint, flt

from raso_sync.raso_sync.doctype.raso_sync_settings.raso_sync_settings import RASOSyncSettings

from . import summarize_import_results


def _get_text(node, tag_name):
	element = node.find(tag_name)
	return element.text if element is not None and element.text else None


def z_report_internal(xml_data=None):
	try:
		try:
			root = ET.fromstring(xml_data)
		except ET.ParseError as e:
			return {
				"status": "error",
				"message": f"Invalid XML data: {e!s}",
			}

		if root.tag != "SalesZReportsDataSync":
			return {
				"status": "error",
				"message": f"Invalid root element. Expected 'SalesZReportsDataSync', got '{root.tag}'",
			}
		# Process each Z Report
		response = {"status": "success", "message": "", "results": []}
		settings = RASOSyncSettings.get_settings()

		for z_report_node in root.findall("SalesZReportsData"):
			result = process_z_report(z_report_node, settings)
			response["results"].append(result)

		summary_status, summary_message = summarize_import_results(response["results"])
		response["status"] = summary_status
		response["message"] = summary_message

		return response

	except Exception as e:
		frappe.log_error("RASO Z Report Import Error", traceback.format_exc())
		return {"status": "error", "message": str(e)[:100] if str(e) else "An unknown error occurred."}


# NOTE: half of the node names are in Lithuanian as per RASO XML spec... for some reason..., so just need to stick to that, even though it looks awful.
_Z_REPORT_FLOAT_FIELDS = {
	"daily_turnover": "DienosApyvarta",
	"daily_turnover_cash": "DienosApyvartaGrynaisiais",
	"cash_deposited_1": "IdetaGrynuju1",
	"cash_deposited_2": "IdetaGrynuju2",
	"cash_withdrawn_1": "IsimtaGrynuju1",
	"cash_withdrawn_2": "IsimtaGrynuju2",
	"cash_in_register": "GrynujuKasoje",
	"discount_amount_receipt": "NuolaidosSumaKvitui",
	"discount_amount_items": "NuolaidosSumaPrekems",
	"markup_amount_receipt": "AntkainioSumaKvitui",
	"markup_amount_items": "AntkainioSumaPrekems",
	"error_amount": "KlaiduSuma",
	"return_amount": "GrazinimuSuma",
	"tare_amount": "TarosSuma",
	"receipt_cancellation_amount": "KvituPanaikinimuSuma",
}

_Z_REPORT_INT_FIELDS = {
	"fiscal_receipts_count": "FiskaliniuKvituKiekis",
	"non_fiscal_receipts_count": "NefiskaliniuKvituKiekis",
	"cash_deposited_times_1": "IdetaGrynujuKartai1",
	"cash_withdrawn_times_1": "IsimtaGrynujuKartai1",
	"error_count": "KlaiduKartai",
	"drawer_opening_times": "StalciausAtidarymoKartai",
	"return_count": "GrazinimuKartai",
	"tare_quantity": "TarosKiekis",
	"receipt_cancellation_count": "KvituPanaikinimuKartai",
}

_Z_REPORT_VAT_FIELDS = (
	("vat_amount_{i}", "PVMSuma{i}"),
	("amount_without_vat_{i}", "SumaBePVM{i}"),
	("return_amount_without_vat_{i}", "GrazinimoSumaBePVM{i}"),
	("return_vat_amount_{i}", "GrazinimoPVMSuma{i}"),
)


def _apply_number_fields(doc, z_report_node, fields, converter):
	for field_name, xml_tag in fields.items():
		setattr(doc, field_name, converter(_get_text(z_report_node, xml_tag)))


def _apply_indexed_fields(doc, z_report_node, index_range, fields):
	for i in index_range:
		for field_template, xml_template in fields:
			field_name = field_template.format(i=i)
			xml_tag = xml_template.format(i=i)
			setattr(doc, field_name, flt(_get_text(z_report_node, xml_tag)))


def _apply_vat_and_counter_fields(doc, z_report_node):
	# VAT amounts
	_apply_indexed_fields(doc, z_report_node, range(1, 6), _Z_REPORT_VAT_FIELDS)
	# Payment details
	_apply_indexed_fields(
		doc, z_report_node, range(1, 6), (("daily_turnover_credit_{i}", "DienosApyvartaKreditan{i}"),)
	)
	# Additional counters (1-22)
	_apply_indexed_fields(
		doc, z_report_node, range(1, 23), (("additional_counter_{i}", "PapildomoSkaitiklioSuma{i}"),)
	)


def process_z_report(z_report_node, settings):
	id = None
	try:
		# Check if Z report already exists based on ZNr and FiscalNo
		number = _get_text(z_report_node, "ZNr")
		fiscal_no = _get_text(z_report_node, "FiscalNo")

		if not number or not fiscal_no:
			return {"status": "error", "message": "Missing ZNr or FiscalNo"}

		id = f"{fiscal_no}-{number}"

		if frappe.db.exists("Z Report", id):
			return {"id": id, "status": "skipped", "message": "Z Report already exists"}

		doc = frappe.new_doc("Z Report")
		doc.id = id
		doc.fiscal_no = fiscal_no
		doc.z_no = number
		# Text fields
		doc.shop_no = _get_text(z_report_node, "ShopNo")
		doc.pos_no = _get_text(z_report_node, "PosNo")
		doc.receipt_no = _get_text(z_report_node, "ReceiptNo")
		doc.user_code = _get_text(z_report_node, "SUsersCode")
		doc.sales_person = settings.get_sales_person_from_employee(doc.user_code)

		z_report_date_text = _get_text(z_report_node, "ZReportDate") or frappe.utils.now_datetime()
		if z_report_date_text:
			doc.date = frappe.utils.get_datetime(z_report_date_text)

		_apply_number_fields(doc, z_report_node, _Z_REPORT_FLOAT_FIELDS, flt)
		_apply_number_fields(doc, z_report_node, _Z_REPORT_INT_FIELDS, cint)
		_apply_vat_and_counter_fields(doc, z_report_node)
		doc.insert(ignore_permissions=True)

		return {"id": id, "status": "success", "message": f"Z Report {id} processed successfully"}

	except Exception as e:
		frappe.log_error("RASO Z Report Processing Error", str(e))
		return {
			"id": id or "Unknown",
			"status": "error",
			"message": str(e)[:100],
		}
