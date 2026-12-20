"""Import Sales data from RASO XML exports"""

import traceback
import xml.etree.ElementTree as ET
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, time
from typing import Literal, TypedDict

import frappe
from erpnext.stock.get_item_details import get_conversion_factor
from frappe import _
from frappe.utils import flt, get_time, getdate

from raso_sync.raso_sync.doctype.raso_sync_settings.raso_sync_settings import RASOSyncSettings

from . import summarize_import_results

TOLERANCE = 0.005


def sales_internal(xml_data):
	root = None
	try:
		root = ET.fromstring(xml_data)
	except ET.ParseError as e:
		return {
			"status": "error",
			"message": f"Invalid XML data: {e!s}",
		}

	if root.tag.strip() != "SalesSync":
		return {
			"status": "error",
			"message": "Invalid root element. Expected 'SalesSync'",
		}

	sales_nodes = root.findall("Sales")
	partner = get_partner(root)  # type 1 payloads carry the client on the root
	if partner and len(sales_nodes) != 1:  # InvoiceNo cannot be shared by several records.
		return {
			"status": "error",
			"message": "A partner invoice payload must contain exactly one Sales record.",
		}

	try:
		if partner is None or root.findall("Payments"):
			validation_result = validate_sales_payments(root)
			if not validation_result["valid"]:
				frappe.log_error(
					"RASO Payment Validation Error", f"Payment validation failed: {validation_result}"
				)
				return {
					"status": "error",
					"message": _(
						"Payment validation failed: The sum of individual payments does not match the total payments in the document."
					),
				}

		response = {"status": "success", "message": "", "results": []}

		for sales_node in sales_nodes:
			result = process_sales(sales_node, is_return_receipt(sales_node), partner)
			response["results"].append(result)
			if result.get("status") != "error":
				frappe.db.commit()

		RASOSyncSettings.update_last_sale_import()

		response_status, response_message = summarize_import_results(response["results"])
		response["status"] = response_status
		response["message"] = response_message

		return response

	except Exception as e:
		frappe.log_error("RASO Import Error", traceback.format_exc())
		return {"status": "error", "message": str(e)[:50] if str(e) else "An unknown error occurred."}


class Partner(TypedDict):
	"""Client carried by a type 1 invoice payload's root element."""

	code: str
	name: str
	vat: str
	address: str
	invoice_no: str


def get_partner(root) -> Partner | None:
	"""Read the partner attributes. Anonymous POS receipts (type 0) have no partner attributes and return ``None``."""
	code = (root.get("PartnerCode") or "").strip()
	name = (root.get("PartnerName") or "").strip()
	vat = (root.get("PartnerVATCode") or "").strip()
	if not (code or name or vat):
		return None

	return {
		"code": code,
		"name": name,
		"vat": vat,
		"address": (root.get("PartnerAddress") or "").strip(),
		"invoice_no": (root.get("InvoiceNo") or "").strip(),
	}


def find_customer(partner: Partner):
	code = partner.get("code")
	if code and (name := frappe.db.get_value("Customer", {"business_code": code}, "name")):
		return name

	vat = partner.get("vat")
	if vat:
		return frappe.db.get_value("Customer", {"tax_id": vat}, "name")

	return None


def create_customer(partner: Partner):
	customer = frappe.new_doc("Customer")
	customer.customer_name = partner.get("name") or partner.get("code")
	customer.customer_type = "Company"
	customer.customer_group = (
		frappe.db.get_single_value("Selling Settings", "customer_group") or "All Customer Groups"
	)
	customer.territory = frappe.db.get_single_value("Selling Settings", "territory") or "All Territories"
	if partner.get("code"):
		customer.business_code = partner["code"]
	if partner.get("vat"):
		customer.tax_id = partner["vat"]

	try:
		customer.insert(ignore_permissions=True)
	except Exception:
		# `business_code` is unique: a concurrent import may have created the same customer.
		existing = find_customer(partner)
		if existing:
			return existing
		raise

	return customer.name


def resolve_customer(partner: Partner):
	existing = find_customer(partner)
	if existing:
		return existing
	return create_customer(partner)


def get_payment_code(payment_node):
	code = payment_node.findtext("CODE") or payment_node.findtext("PAYMETHOD")
	if not code:
		raise ValueError("Missing or empty CODE and PAYMETHOD in Payment node.")

	return code


def validate_sales_payments(root):
	"""Validate that the sum of all payments in Sales nodes matches
	the totals in Payments nodes under SalesSync"""
	# Sum up all payments from individual Sales nodes
	sales_payments = defaultdict(float)

	for sales in root.findall("Sales"):
		for payment in sales.findall("Payment"):
			try:
				code = get_payment_code(payment)
			except ValueError as e:
				return {
					"valid": False,
					"error": _("Payment validation failed: ") + str(e),
				}
			amount = flt(payment.findtext("AMOUNT"))
			sales_payments[code] += amount

	# Get the totals from Payments nodes
	total_payments = defaultdict(float)

	for payment in root.findall("Payments"):
		try:
			code = get_payment_code(payment)
		except ValueError as e:
			return {
				"valid": False,
				"error": _("Payment validation failed: ") + str(e),
			}
		amount = flt(payment.findtext("AMOUNT"))
		total_payments[code] += amount

	# Validate that sums match for each payment code
	all_payment_codes = set(sales_payments.keys()) | set(total_payments.keys())

	# Prepare comparison details
	comparison = []
	has_errors = False

	for code in sorted(all_payment_codes):  # Sort for consistent reporting
		sales_sum = sales_payments.get(code, 0)
		total_sum = total_payments.get(code, 0)
		difference = abs(sales_sum - total_sum)

		if difference > TOLERANCE:
			has_errors = True
			comparison.append(
				f"Payment Code {code}: Individual sales sum={sales_sum:.2f}, Expected total={total_sum:.2f}, Difference={difference:.2f}"
			)

	return {
		"valid": not has_errors,
		"error": _("Payment validation failed") + "\n" + "\n".join(comparison) if has_errors else "",
		"sales_payments": dict(sales_payments),
		"total_payments": dict(total_payments),
	}


# Deadlock-class DB errors roll back the whole transaction, but can safely be retried.
# MariaDB 1020 (ER_CHECKREAD, "Record has changed since last read in table ...") is raised by
# InnoDB snapshot isolation (innodb_snapshot_isolation=ON) when a row - e.g. the single
# `tabCompany` row updated by `update_company_current_month_sales()` on submit - was modified
# by a concurrent transaction after our snapshot was taken. Frappe re-raises such errors as
# `frappe.QueryDeadlockError`, wrapping the original driver error.
MAX_SUBMIT_ATTEMPTS = 3


def is_retryable_submission_error(exc):
	"""
	True for deadlock-class DB errors (including MariaDB 1020) that may be retried.
	Walks the exception chain because Frappe wraps these errors in ``frappe.QueryDeadlockError``.
	"""
	seen = set()
	while exc is not None and id(exc) not in seen:
		seen.add(id(exc))
		if isinstance(exc, frappe.QueryDeadlockError) or frappe.db.is_deadlocked(exc):
			return True
		exc = exc.__cause__ or exc.__context__
	return False


def submit_invoice(invoice, max_attempts=MAX_SUBMIT_ATTEMPTS):
	"""Save and submit ``invoice``, retrying on transient (deadlock / 1020) errors."""
	for attempt in range(1, max_attempts + 1):
		try:
			invoice.save()
			invoice.submit()
			return
		except Exception as e:
			if attempt == max_attempts or not is_retryable_submission_error(e):
				raise

			frappe.db.rollback()
			invoice.reload()


def get_receipt_number(receipt_no, shop_no, pos_no, settings):
	if settings.use_shop_no_and_pos_no:
		return f"{shop_no}-{pos_no}-{receipt_no}"
	return f"{receipt_no}"


def get_existing_invoice(receipt):
	rows = frappe.get_all(
		"Sales Invoice",
		filters={"raso_receipt_no": receipt, "docstatus": ("<", 2)},
		fields=["name", "docstatus", "customer"],
		order_by="docstatus desc, modified desc",
		limit_page_length=1,
	)
	return rows[0] if rows else None


Plan = Literal["create", "skip", "replace", "amend"]


def plan_for_existing_invoice(existing_invoice, customer, partner: Partner | None) -> Plan:
	"""Decide what an import has to do when the receipt is already booked.

	Returns:
	    Plan: ``create`` (nothing booked yet), ``skip`` (already booked for the same client),
	    ``replace`` (a draft, discarded and rebuilt) or ``amend`` (a submitted invoice, which has
	    to be cancelled and re-booked as an amendment).

	``partner`` is the client carried by the invoice, or ``None`` for just an anonymous receipt. An anonymous payload cannot attribute the invoice, so a late type 0 payload must
	never move a correctly attributed invoice back to the default customer.
	"""
	if not existing_invoice:
		return "create"
	if existing_invoice.customer == customer:
		return "skip"
	if not partner:
		return "skip"
	if existing_invoice.docstatus == 1:
		return "amend"
	return "replace"


ISSUED_STANDARD_VAT = "Issued SF: Standard VAT invoice"
ISSUED_CREDIT_VAT = "Issued KS: Credit VAT invoice"


def set_issued_invoice_type(invoice):
	"""Mark a partner invoice for i.SAF, when the lithuania_compliance fields are installed."""
	if not frappe.get_meta("Sales Invoice").has_field("invoice_type_lt"):
		return

	invoice.invoice_type_lt = ISSUED_CREDIT_VAT if invoice.is_return else ISSUED_STANDARD_VAT


def get_invoice_price_list(settings):
	candidates = (
		settings.invoice_price_list,
		frappe.db.get_single_value("Selling Settings", "selling_price_list"),
	)

	for price_list in candidates:
		if not price_list:
			continue

		details = frappe.db.get_value("Price List", price_list, ["enabled", "selling"], as_dict=True)
		if details and details.enabled and details.selling:
			return price_list

	raise ValueError("No enabled selling price list is configured.")


@dataclass(frozen=True)
class _SaleRequest:
	"""Values resolved before the invoice is built and reused by the later phases."""

	node: ET.Element
	is_return: bool
	partner: Partner | None
	settings: RASOSyncSettings
	receipt_no: str | None
	receipt: str
	posting_date: date
	posting_time: time
	customer: str
	plan: Plan
	existing_invoice: dict | None
	invoice_no: str | None


def process_sales(sales_node, is_return=False, partner: Partner | None = None):
	"""Process a single sales receipt, invoice or return"""
	receipt_no = None
	try:
		receipt_no = sales_node.get("ReceiptNo")
		return _process_sale(sales_node, is_return, partner, receipt_no)
	except Exception as e:
		frappe.db.rollback()
		frappe.log_error(f"RASO Receipt {receipt_no or 'Unknown'} Error", traceback.format_exc())
		return _result(receipt_no or "Unknown", "error", str(e))


def _process_sale(sales_node, is_return, partner: Partner | None, receipt_no):
	settings = RASOSyncSettings.get_settings()
	posting_date, posting_time = _sale_datetime(sales_node)
	if not receipt_no or posting_date is None or posting_time is None:
		raise ValueError("Missing data")

	receipt = get_receipt_number(
		receipt_no, sales_node.get("ShopNo") or "", sales_node.get("PosNo") or "", settings
	)

	customer = settings.default_customer
	if partner:
		customer = resolve_customer(partner) or settings.default_customer

	# Check for an invoice already booked for this receipt
	existing_invoice = get_existing_invoice(receipt)
	plan = plan_for_existing_invoice(existing_invoice, customer, partner)
	if plan == "skip":
		return _result(receipt_no, "skipped", f"Invoice {receipt} already exists")

	invoice_no = (partner or {}).get("invoice_no") or None
	if _invoice_number_conflict(invoice_no, plan, existing_invoice):
		return _result(
			receipt_no,
			"error",
			_("Invoice number {0} is already used by another Sales Invoice").format(invoice_no),
		)

	sale_request = _SaleRequest(
		node=sales_node,
		is_return=is_return,
		partner=partner,
		settings=settings,
		receipt_no=receipt_no,
		receipt=receipt,
		posting_date=posting_date,
		posting_time=posting_time,
		customer=customer,
		plan=plan,
		existing_invoice=existing_invoice,
		invoice_no=invoice_no,
	)
	invoice, build_errors = _build_invoice(sale_request)
	_apply_plan(sale_request.plan, sale_request.existing_invoice, invoice)

	# Set while still a draft: a partner may report this invoice in i.SAF
	if partner:
		set_issued_invoice_type(invoice)

	invoice.insert(set_name=invoice_no)
	frappe.db.commit()
	return _submit_created_invoice(sale_request.receipt_no, invoice, build_errors, settings)


def _sale_datetime(sales_node):
	sale_date = sales_node.get("SaleDate")
	sale_time = sales_node.get("SaleTime")
	return (
		getdate(sale_date) if sale_date else None,
		get_time(sale_time) if sale_time else None,
	)


def _invoice_number_conflict(invoice_no, plan, existing_invoice):
	"""The type 1 payload names the invoice; a taken name is only ours when replacing that draft."""
	if not invoice_no or not frappe.db.exists("Sales Invoice", invoice_no):
		return False
	return not (plan == "replace" and existing_invoice.name == invoice_no)


def _build_invoice(sale_request):
	settings = sale_request.settings
	invoice = frappe.new_doc("Sales Invoice")
	invoice.posting_date = sale_request.posting_date
	invoice.posting_time = sale_request.posting_time
	invoice.set_posting_time = 1
	invoice.debit_to = (
		settings.debit_to_account_returns
		if (sale_request.is_return and settings.debit_to_account_returns)
		else settings.debit_to_account
	)
	invoice.customer = sale_request.customer
	invoice.ignore_pricing_rule = 1
	invoice.is_pos = 1
	invoice.flags.ignore_pos_profile = 1
	invoice.update_stock = 1
	invoice.selling_price_list = get_invoice_price_list(settings)
	company_currency = frappe.get_cached_value("Company", invoice.company, "default_currency")
	if not company_currency:
		raise ValueError(_("Default currency is not set for company {0}.").format(invoice.company))

	invoice.currency = company_currency
	invoice.conversion_rate = 1.0
	invoice.raso_receipt_no = sale_request.receipt
	invoice.title = _("POS Receipt") + f" {sale_request.receipt}"
	invoice.naming_series = settings.default_naming_series
	invoice.disable_rounded_total = 1
	invoice.is_return = 1 if sale_request.is_return else 0

	sale_items = sale_request.node.findall("Sale")
	_add_vat(invoice, sale_items, settings)
	_add_sales_person(invoice, sale_request.node.get("UserId"), settings)
	errors = []
	for sale_item in sale_items:
		errors.extend(_add_item_to_invoice(invoice, sale_item, settings))
	_add_payments(invoice, sale_request)
	return invoice, errors


def _add_vat(invoice, sale_items, settings):
	if not settings.vat_account:
		return

	vat = 0.00
	for sale_item in sale_items:
		vat += flt(sale_item.findtext("VATSUM")) + flt(sale_item.findtext("VATSUMMANUAL"))
	invoice.append(
		"taxes",
		{
			"charge_type": "Actual",
			"account_head": settings.vat_account,
			"description": "PVM/VAT",
			"tax_amount": vat,
		},
	)


def _add_sales_person(invoice, user_id, settings):
	if not (user_id and settings.employee_mappings):
		return

	sales_person = settings.get_sales_person_from_employee(user_id)
	if sales_person:
		invoice.append("sales_team", {"sales_person": sales_person, "allocated_percentage": 100})


def _add_payments(invoice, sale_request):
	settings = sale_request.settings
	for payment in sale_request.node.findall("Payment"):
		code = get_payment_code(payment)
		# Check for rounding codes
		if settings.rounding_codes and code in settings.rounding_codes.split(","):
			invoice.disable_rounded_total = 0
		elif settings.add_payments_to_invoices and not sale_request.is_return:
			_add_payment_to_invoice(invoice, payment, settings, code)


def _apply_plan(plan: Plan, existing_invoice: dict | None, invoice):
	if plan == "amend":
		frappe.get_doc("Sales Invoice", existing_invoice.name).cancel()
		invoice.amended_from = (
			existing_invoice.name
		)  # Technically not needed, but makes the amendment chain more obvious in the UI.
	elif plan == "replace":
		frappe.delete_doc("Sales Invoice", existing_invoice.name, ignore_permissions=True, force=True)


def _submit_created_invoice(receipt_no, invoice, build_errors, settings):
	error_list = _post_insert_errors(invoice, build_errors)
	if error_list:
		invoice.add_comment(
			"Comment",
			f"{_('Invoice Creation Failed')} {receipt_no}: {'<br>'.join(error_list)}",
		)
		return _result(receipt_no, "accepted", _("Invoice created but not submitted"))

	if not settings.submit_sales_documents:
		return _result(receipt_no, "success", _("Invoice created (not submitted as per settings)"))

	try:
		submit_invoice(invoice)
		frappe.db.commit()
		return _result(receipt_no, "success", _("Invoice created and submitted"))
	except Exception as e:
		error_msg = str(e)
		frappe.log_error(f"RASO Receipt {receipt_no} Submission Failed", error_msg)
		invoice.add_comment(
			"Comment",
			f"{_('RASO sale receipt {} Invoice Submission Failed').format(receipt_no)}: {error_msg}",
		)
		return _result(receipt_no, "accepted", _("Invoice created but submission failed"))


def _post_insert_errors(invoice, build_errors):
	error_list = list(build_errors)
	company_uses_negative_stock = frappe.db.get_single_value("Stock Settings", "allow_negative_stock")

	for item in invoice.items:
		# stock_qty is the quantity expressed in the item's stock UOM, which is what stock holds
		required_qty = flt(item.get("stock_qty")) or flt(item.qty)
		if (
			not company_uses_negative_stock
			and flt(item.actual_qty) < required_qty
			and frappe.get_cached_value("Item", item.item_code, "is_stock_item")
		):
			error_list.append(_("Insufficient stock for item") + f" - {item.item_code}")
	return error_list


def _result(receipt_no, status, message):
	return {"receipt_no": receipt_no, "status": status, "message": message}


def _add_item_to_invoice(invoice, sale_item, settings):
	code = (sale_item.findtext("CODE") or "").strip()
	vcode = (sale_item.findtext("VCODE") or "").strip()

	final_qty = flt(sale_item.findtext("QTY")) + flt(sale_item.findtext("QTYMANUAL"))
	final_amount = flt(sale_item.findtext("AMOUNT")) + flt(sale_item.findtext("AMOUNTMANUAL"))
	vat = flt(sale_item.findtext("VATSUM")) + flt(sale_item.findtext("VATSUMMANUAL"))
	discount = flt(sale_item.findtext("DISCOUNT"))

	if final_qty == 0:
		return []

	rate = abs((final_amount - vat) / final_qty)

	item_code, barcode_uom, item_error = _resolve_item(settings, code, vcode)

	# The barcode tells us the UOM the item was scanned in, the item keeps its own stock UOM
	stock_uom = frappe.get_cached_value("Item", item_code, "stock_uom")
	if not stock_uom:
		raise ValueError(f"Item {item_code} does not have a stock UOM defined.")

	uom = barcode_uom or stock_uom
	conversion_factor = get_conversion_factor(item_code, uom).get("conversion_factor")

	description = f"Discount: {discount:.2f} EUR" if discount > 0 else ""

	# Add comment if it exists (used for returns)
	comment_element = sale_item.find("COMMENT")
	if comment_element is not None and comment_element.text:
		description = f"{description} | {comment_element.text}" if description else comment_element.text

	# Not wrapping this in a try-except block; we either import the whole receipt or none of it
	item_dict = {
		"item_code": item_code,
		"qty": final_qty,
		"uom": uom,
		"stock_uom": stock_uom,
		"conversion_factor": conversion_factor,
		"rate": rate,
		"amount": abs(final_amount),
		"description": description,
		"barcode": code,
		"has_item_scanned": 1,
	}

	if discount > 0:
		if final_amount == 0:
			item_dict["is_free_item"] = 1
			item_dict["discount_percentage"] = 100
		else:
			item_dict["discount_amount"] = discount

	invoice.append("items", item_dict)
	return [item_error] if item_error else []


def _resolve_item(settings, code, vcode):
	"""Returns the item code, barcode UOM and an error message when the default item was used."""
	stripped_code = code.lstrip("0")

	# 1. Barcode lookup by stripped code (no leading zeros)
	if stripped_code:
		barcode_record = frappe.db.get_value("Item Barcode", {"barcode": stripped_code}, ["parent", "uom"])
		if barcode_record:
			return barcode_record[0], barcode_record[1], None

	# 2. Barcode lookup by full code
	if code and code != stripped_code:
		barcode_record = frappe.db.get_value("Item Barcode", {"barcode": code}, ["parent", "uom"])
		if barcode_record:
			return barcode_record[0], barcode_record[1], None

	# 3. Fall back to VCODE
	if vcode and vcode[0].isalpha() and frappe.db.exists("Item", vcode):
		return vcode, None, None

	# 4. Use the default item
	error_msg = f"Item not found: CODE={code}, VCODE={vcode}. Using default item: {settings.default_item}"
	frappe.log_error("RASO Import - No item", error_msg)
	if not settings.default_item:
		raise ValueError("No item found and no default item set in RASO Sync Settings.")

	return settings.default_item, None, f"Item not found with a barcode {code}, code {vcode}"


def get_payment_account(payment_method_name, company):
	try:
		mode_of_payment_doc = frappe.get_doc("Mode of Payment", payment_method_name)

		if mode_of_payment_doc and hasattr(mode_of_payment_doc, "accounts"):
			for acc_row in mode_of_payment_doc.accounts:
				if acc_row.company == company:
					return acc_row.default_account
	except Exception as e:
		frappe.log_error(
			"RASO error fetching payment account",
			f"Payment method: {payment_method_name}, Company: {company}, Error: {e!s}",
		)

	return None


def _add_payment_to_invoice(invoice, payment_node, settings, code=None):
	if not code:
		code = get_payment_code(payment_node)

	amount = flt(payment_node.findtext("AMOUNT"))

	payment_method = settings.get_payment_method_mapping(code)

	if not payment_method:
		frappe.log_error(
			"RASO Payment Method Mapping Missing",
			f"No payment method mapping found for RASO payment code '{code}'. Skipping payment addition.",
		)
		return

	# Get the account for this payment method
	account = get_payment_account(payment_method, invoice.company)

	if not account:
		frappe.log_error(
			"RASO Payment Account Missing",
			f"No account found for payment method {payment_method} in company {invoice.company}. Skipping payment addition.",
		)
		return

	invoice.append(
		"payments",
		{"mode_of_payment": payment_method, "amount": amount, "account": account},
	)


def is_return_receipt(sales_node):
	for sale_item in sales_node.findall("Sale"):
		if flt(sale_item.findtext("QTY")) + flt(sale_item.findtext("QTYMANUAL")) < 0:
			return True
	return False
