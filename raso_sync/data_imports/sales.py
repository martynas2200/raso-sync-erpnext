"""Import and process Sales and Sales Returns data from RASO XML exports"""

import traceback
import xml.etree.ElementTree as ET
from collections import defaultdict

import frappe
from erpnext.stock.get_item_details import get_conversion_factor
from frappe import _
from frappe.utils import flt, get_time, getdate

from raso_sync.raso_sync.doctype.raso_sync_settings.raso_sync_settings import RASOSyncSettings

from .utils import summarize_import_results


def sales_internal(xml_data=None):
	"""
	Internal implementation of RASO sales import logic. Not whitelisted.

	Args:
	    xml_data (str|None): XML payload (if None, will attempt to read from request body)

	Returns:
	    dict: Response with status and message
	"""
	if xml_data is None:
		xml_data = frappe.request.data.decode("utf-8")

	root = None
	try:
		root = ET.fromstring(xml_data)
	except ET.ParseError as e:
		return {
			"status": "error",
			"message": f"Invalid XML data: {e!s}",
		}

	if not root.tag.strip() == "SalesSync":  # type 0 or 3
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

		for i, sale in enumerate(sales_nodes):
			try:
				type = get_sales_type(sale)
				result = process_sales(sale, type, partner)
				response["results"].append(result)
				frappe.db.commit()
			except Exception as e:
				frappe.db.rollback()
				frappe.log_error(
					"RASO Import Record Error",
					f"Record {i}: {traceback.format_exc()}",
				)
				response["results"].append(
					{
						"receipt_no": sale.get("ReceiptNo", "Unknown"),
						"status": "error",
						"message": str(e),
					}
				)

		RASOSyncSettings.update_last_sale_import()

		response_status, response_message = summarize_import_results(response["results"])
		response["status"] = response_status
		response["message"] = response_message

		return response

	except Exception as e:
		frappe.log_error("RASO Import Error", traceback.format_exc())
		return {"status": "error", "message": str(e)[:50] if str(e) else "An unknown error occurred."}


def get_partner(root):
	"""Read the partner attributes. Anonymous POS receipts (type 0) have no partner attributes and return ``None``.

	Returns:
	    dict|None: ``code`` (PartnerCode), ``name`` (PartnerName), ``vat`` (PartnerVATCode),
	    ``address`` (PartnerAddress) and ``invoice_no`` (root InvoiceNo).
	"""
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


def find_customer(partner):
	"""Return the existing Customer for ``partner``, matching on business code then VAT number."""
	code = partner.get("code")
	if code:
		name = frappe.db.get_value("Customer", {"business_code": code}, "name")
		if name:
			return name

	vat = partner.get("vat")
	if vat:
		return frappe.db.get_value("Customer", {"tax_id": vat}, "name")

	return None


def create_customer(partner):
	"""Create the Customer for a partner that has not been seen before."""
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


def resolve_customer(partner):
	"""Return the Customer for a partner, creating it on first sight."""
	existing = find_customer(partner)
	if existing:
		return existing
	return create_customer(partner)


def get_payment_code(payment_node):
	"""
	Extract payment code from Payment node.
	Tries 'CODE' first, then 'PAYMETHOD'.
	Raises ValueError if both are missing or empty.
	"""
	code = payment_node.findtext("CODE") or payment_node.findtext("PAYMETHOD")
	if not code:
		raise ValueError("Missing or empty CODE and PAYMETHOD in Payment node.")

	return code


def validate_sales_payments(root):
	"""
	Validate that the sum of all payments in Sales nodes matches
	the totals in Payments nodes under SalesSync

	Args:
	    root: ElementTree root node of SalesSync XML

	Returns:
	    dict: Result with 'valid' (bool) and 'error' (str) keys
	"""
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

		if difference > 0.005:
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


def add_comment(doc, subject, content):
	doc.add_comment("Comment", f"{subject}: {content}")


# Deadlock-class DB errors roll back the whole transaction, but can safely be retried.
# MariaDB 1020 (ER_CHECKREAD, "Record has changed since last read in table ...") is raised by
# InnoDB snapshot isolation (innodb_snapshot_isolation=ON) when a row - e.g. the single
# `tabCompany` row updated by `update_company_current_month_sales()` on submit - was modified
# by a concurrent transaction after our snapshot was taken. Frappe re-raises such errors as
# `frappe.QueryDeadlockError`, wrapping the original driver error.
MAX_SUBMIT_ATTEMPTS = 3


def is_retryable_submission_error(exc):
	"""True for deadlock-class DB errors (including MariaDB 1020) that may be retried.

	Walks the exception chain because Frappe wraps these errors in ``frappe.QueryDeadlockError``.
	"""
	seen = set()
	while exc is not None and id(exc) not in seen:
		seen.add(id(exc))
		if isinstance(exc, frappe.QueryDeadlockError) or frappe.db.is_deadlocked(exc):
			return True
		exc = exc.__cause__ or exc.__context__
	return False


def submit_invoice(invoice, receipt_no, max_attempts=MAX_SUBMIT_ATTEMPTS):
	"""Save and submit ``invoice``, retrying on transient (deadlock / 1020) errors.

	MariaDB rolls back the whole transaction when error 1020 is raised, so before each retry we
	roll back, reload the still-draft invoice from the database and try again.
	"""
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


def get_receipt_number(receipt_no, shop_no, pos_no, settings=None):
	"""
	Generate the receipt number based on settings.
	"""
	if not settings:
		settings = RASOSyncSettings.get_settings()

	if settings.use_shop_no_and_pos_no:
		return f"{shop_no}-{pos_no}-{receipt_no}"
	return f"{receipt_no}"


def get_existing_invoice(receipt):
	"""Return the live invoice already booked for ``receipt``, otherwise None."""
	rows = frappe.get_all(
		"Sales Invoice",
		filters={"raso_receipt_no": receipt, "docstatus": ("<", 2)},
		fields=["name", "docstatus", "customer"],
		order_by="docstatus desc, modified desc",
		limit_page_length=1,
	)
	return rows[0] if rows else None


def plan_for_existing_invoice(existing_invoice, customer):
	"""Decide what an import has to do when the receipt is already booked.

	Returns:
	    str: ``create`` (nothing booked yet), ``skip`` (already booked for the same client),
	    ``replace`` (a draft, discarded and rebuilt) or ``amend`` (a submitted invoice, which has
	    to be cancelled and re-booked as an amendment).

	A late type 0 payload must never move a correctly attributed invoice back to the default
	customer, so the stored invoice always wins over the freshly resolved one.
	"""
	if not existing_invoice:
		return "create"
	if existing_invoice.customer == customer:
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


def get_invoice_price_list():
	"""Return the selling price list to use for imported invoices."""
	candidates = (
		RASOSyncSettings.get_settings().invoice_price_list,
		frappe.db.get_single_value("Selling Settings", "selling_price_list"),
	)

	for price_list in candidates:
		if not price_list:
			continue

		details = frappe.db.get_value("Price List", price_list, ["enabled", "selling"], as_dict=True)
		if details and details.enabled and details.selling:
			return price_list

	raise ValueError("No enabled selling price list is configured.")


def process_sales(sales_node, type=0, partner=None):
	"""
	Process a single sales receipt or return

	Args:
	    sales_node: ElementTree node for Sales element
	    type (int): DataType - 0 for Sales, 3 for Returns
	    partner (dict|None): client carried by a type 1 root element, None for anonymous receipts
	"""
	try:
		receipt_no = sales_node.get("ReceiptNo")
		sale_date = sales_node.get("SaleDate")
		sale_time = sales_node.get("SaleTime")
		posting_date = getdate(sale_date) if sale_date else None
		posting_time = get_time(sale_time) if sale_time else None
		user_id = sales_node.get("UserId")
		shop_no = sales_node.get("ShopNo") or ""
		pos_no = sales_node.get("PosNo") or ""

		settings = RASOSyncSettings.get_settings()
		company_uses_negative_stock = frappe.db.get_single_value("Stock Settings", "allow_negative_stock")
		if not receipt_no or posting_date is None or posting_time is None:
			return {
				"receipt_no": "Unknown",
				"status": "error",
				"message": "Missing data",
			}

		receipt = get_receipt_number(receipt_no, shop_no, pos_no, settings)

		customer = settings.default_customer
		if partner:
			customer = resolve_customer(partner) or settings.default_customer

		# Check for an invoice already booked for this receipt
		existing_invoice = get_existing_invoice(receipt)
		plan = plan_for_existing_invoice(existing_invoice, customer)
		if plan == "skip":
			return {
				"receipt_no": receipt_no,
				"status": "skipped",
				"message": f"Invoice {receipt} already exists",
			}

		# The type 1 payload names the invoice; ERPNext's document name has to match it.
		invoice_no = (partner or {}).get("invoice_no") or None
		if invoice_no and frappe.db.exists("Sales Invoice", invoice_no):
			own_draft = plan == "replace" and existing_invoice.name == invoice_no
			if not own_draft:
				return {
					"receipt_no": receipt_no,
					"status": "error",
					"message": _("Invoice number {0} is already used by another Sales Invoice").format(
						invoice_no
					),
				}

		# Prepare Sales Invoice document
		invoice = frappe.new_doc("Sales Invoice")
		invoice.posting_date = posting_date
		invoice.posting_time = posting_time
		invoice.set_posting_time = 1
		invoice.debit_to = (
			settings.debit_to_account_returns
			if (type == 3 and settings.debit_to_account_returns)
			else settings.debit_to_account
		)
		invoice.customer = customer
		invoice.ignore_pricing_rule = 1
		invoice.is_pos = 1
		invoice.flags.ignore_pos_profile = 1
		invoice.update_stock = 1
		invoice.selling_price_list = get_invoice_price_list()
		company_currency = frappe.get_cached_value("Company", invoice.company, "default_currency")
		if not company_currency:
			raise ValueError(_("Default currency is not set for company {0}.").format(invoice.company))

		invoice.currency = company_currency
		invoice.conversion_rate = 1.0
		invoice.raso_receipt_no = receipt
		invoice.title = _("POS Receipt") + f" {receipt}"
		invoice.naming_series = settings.default_naming_series
		invoice.disable_rounded_total = 1
		invoice.is_return = 1 if type == 3 else 0

		if settings.vat_account:
			vat = 0.00
			for sale in sales_node.findall("Sale"):
				vat += flt(sale.findtext("VATSUM")) + flt(sale.findtext("VATSUMMANUAL"))
			invoice.append(
				"taxes",
				{
					"charge_type": "Actual",
					"account_head": settings.vat_account,
					"description": "PVM/VAT",
					"tax_amount": vat,
				},
			)
		if user_id and settings.employee_mappings:
			sales_person = RASOSyncSettings.get_sales_person_from_employee(user_id)
			if sales_person:
				invoice.append("sales_team", {"sales_person": sales_person, "allocated_percentage": 100})

		for sale in sales_node.findall("Sale"):
			add_item_to_invoice(invoice, sale)

		for payment in sales_node.findall("Payment"):
			code = get_payment_code(payment)
			# Check for rounding codes
			if settings.rounding_codes and code in settings.rounding_codes.split(","):
				invoice.disable_rounded_total = 0
			elif settings.add_payments_to_invoices and type == 0:
				add_payment_to_invoice(settings, invoice, payment, code)

		if plan == "amend":
			frappe.get_doc("Sales Invoice", existing_invoice.name).cancel()
			invoice.amended_from = (
				existing_invoice.name
			)  # Technically not needed, but makes the amendment chain more obvious in the UI.
		elif plan == "replace":
			frappe.delete_doc("Sales Invoice", existing_invoice.name, ignore_permissions=True, force=True)

		# Set while still a draft: a partner may report this invoice in i.SAF
		if partner:
			set_issued_invoice_type(invoice)

		invoice.insert(set_name=invoice_no)
		frappe.db.commit()

		# Checks before submission
		# - Verify stock levels if negative stock not allowed
		# - Verify if all items and barcode UOMs could be resolved
		error_list = list(getattr(invoice, "_import_errors", None) or [])

		for item in invoice.items:
			# stock_qty is the quantity expressed in the item's stock UOM, which is what stock holds
			required_qty = flt(item.get("stock_qty")) or flt(item.qty)
			if (
				not company_uses_negative_stock
				and flt(item.actual_qty) < required_qty
				and frappe.get_cached_value("Item", item.item_code, "is_stock_item")
			):
				error_list.append(_("Insufficient stock for item") + f" - {item.item_code}")

		if error_list:
			add_comment(invoice, _("Invoice Creation Failed") + f" {receipt_no}", "<br>".join(error_list))

			return {
				"receipt_no": receipt_no,
				"status": "accepted",
				"message": _("Invoice created but not submitted"),
			}
		elif not settings.submit_sales_documents:
			return {
				"receipt_no": receipt_no,
				"status": "success",
				"message": _("Invoice created (not submitted as per settings)"),
			}

		try:
			submit_invoice(invoice, receipt_no)
			frappe.db.commit()
			return {
				"receipt_no": receipt_no,
				"status": "success",
				"message": _("Invoice created and submitted"),
			}
		except Exception as e:
			error_msg = str(e)

			frappe.log_error(f"RASO Receipt {receipt_no} Submission Failed", error_msg)

			add_comment(
				invoice, _("RASO sale receipt {} Invoice Submission Failed").format(receipt_no), error_msg
			)

			return {
				"receipt_no": receipt_no,
				"status": "accepted",
				"message": _("Invoice created but submission failed"),
			}
	except Exception as e:
		frappe.log_error(f"RASO Receipt {receipt_no} Error", traceback.format_exc())
		return {
			"receipt_no": receipt_no if "receipt_no" in locals() else "Unknown",
			"status": "error",
			"message": str(e),
		}


def add_invoice_error(invoice, message):
	"""Record a problem that must keep an otherwise created invoice from being submitted."""
	if getattr(invoice, "_import_errors", None) is None:
		invoice._import_errors = []
	invoice._import_errors.append(message)


def add_item_to_invoice(invoice, sale_node):
	"""
	Add an item to the sales invoice
	"""
	settings = RASOSyncSettings.get_settings()
	code = (sale_node.findtext("CODE") or "").strip()
	vcode = (sale_node.findtext("VCODE") or "").strip()

	final_qty = flt(sale_node.findtext("QTY")) + flt(sale_node.findtext("QTYMANUAL"))
	final_amount = flt(sale_node.findtext("AMOUNT")) + flt(sale_node.findtext("AMOUNTMANUAL"))
	vat = flt(sale_node.findtext("VATSUM")) + flt(sale_node.findtext("VATSUMMANUAL"))
	discount = flt(sale_node.findtext("DISCOUNT"))

	if final_qty == 0:
		return

	rate = abs((final_amount - vat) / final_qty)

	# Determine item - lookup priority: barcode (stripped) > barcode (full) > VCODE
	item_code = None
	barcode_uom = None
	stripped_code = code.lstrip("0")

	# 1. Barcode lookup by stripped code (no leading zeros)
	if stripped_code:
		barcode_record = frappe.db.get_value("Item Barcode", {"barcode": stripped_code}, ["parent", "uom"])
		if barcode_record:
			item_code = barcode_record[0]
			barcode_uom = barcode_record[1]

	# 2. Barcode lookup by full code
	if not item_code and code and code != stripped_code:
		barcode_record = frappe.db.get_value("Item Barcode", {"barcode": code}, ["parent", "uom"])
		if barcode_record:
			item_code = barcode_record[0]
			barcode_uom = barcode_record[1]

	# 3. Fall back to VCODE
	if not item_code and vcode and vcode[0].isalpha() and frappe.db.exists("Item", vcode):
		item_code = vcode

	if not item_code:
		# Use default item
		error_msg = f"Item not found: CODE={code}, VCODE={vcode}. Using default item: {settings.default_item}"
		frappe.log_error("RASO Import - No item", error_msg)

		if not settings.default_item:
			raise ValueError("No item found and no default item set in RASO Sync Settings.")

		item_code = settings.default_item
		add_invoice_error(invoice, f"Item not found with a barcode {code}, kodu {vcode}")

	# The barcode tells us the UOM the item was scanned in, the item keeps its own stock UOM
	stock_uom = frappe.get_cached_value("Item", item_code, "stock_uom")
	if not stock_uom:
		raise ValueError(f"Item {item_code} does not have a stock UOM defined.")

	uom = barcode_uom or stock_uom
	conversion_factor = get_conversion_factor(item_code, uom).get("conversion_factor")

	if discount > 0:
		enhanced_description = f"Discount: {discount:.2f} EUR"
	else:
		enhanced_description = ""

	# Add comment if it exists (used for returns)
	comment_element = sale_node.find("COMMENT")
	if comment_element is not None and comment_element.text:
		if enhanced_description:
			enhanced_description += f" | {comment_element.text}"
		else:
			enhanced_description = comment_element.text

	# Not wrapping this in a try-except block; we either import the whole receipt or none of it
	item_dict = {
		"item_code": item_code,
		"qty": final_qty,
		"uom": uom,
		"stock_uom": stock_uom,
		"conversion_factor": conversion_factor,
		"rate": rate,
		"amount": abs(final_amount),
		"description": enhanced_description,
		"barcode": code,
		"has_item_scanned": 1,
	}

	if final_amount == 0 and discount > 0:
		item_dict["is_free_item"] = 1
		item_dict["discount_percentage"] = 100
	elif discount > 0:
		item_dict["discount_amount"] = discount

	invoice.append("items", item_dict)


def get_payment_account(payment_method_name, company):
	"""
	Get the account for a payment method from Mode of Payment doctype
	"""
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


def add_payment_to_invoice(settings, invoice, payment_node, code=None):
	"""
	Add payment information to the sales invoice
	"""
	if not code:
		code = get_payment_code(payment_node)

	amount = flt(payment_node.findtext("AMOUNT"))

	payment_method = RASOSyncSettings.get_payment_method_mapping(code)

	if not payment_method:
		frappe.log_error(
			"RASO Payment Method Mapping Missing",
			f"No payment method mapping found for RASO payment code '{code}'. Skipping payment addition.",
		)
		return 0

	# Get the account for this payment method
	account = get_payment_account(payment_method, invoice.company)

	if not account:
		frappe.log_error(
			"RASO Payment Account Missing",
			f"No account found for payment method {payment_method} in company {invoice.company}. Skipping payment addition.",
		)
		return 0

	invoice.append(
		"payments",
		{"mode_of_payment": payment_method, "amount": amount, "account": account},
	)

	return amount


def get_sales_type(sales_node):
	"""
	Determine the sales type (0 for Sales, 3 for Returns) based on Sale items
	"""
	for sale in sales_node.findall("Sale"):
		if flt(sale.findtext("QTY")) + flt(sale.findtext("QTYMANUAL")) < 0:
			return 3  # Return
	return 0  # Sale
