from __future__ import annotations

import importlib
import sys
import types
import xml.etree.ElementTree as ET
from datetime import date, time
from pathlib import Path
from types import SimpleNamespace

import pytest


def import_sales_module(fake_frappe, monkeypatch):
	for key in [
		"raso_sync.data_imports.sales",
		"raso_sync.data_imports",
		"raso_sync.raso_sync.doctype.raso_sync_settings.raso_sync_settings",
	]:
		sys.modules.pop(key, None)

	frappe_utils = types.ModuleType("frappe.utils")
	frappe_utils.flt = lambda value: float(value)
	frappe_utils.getdate = date.fromisoformat
	frappe_utils.get_time = time.fromisoformat
	monkeypatch.setitem(sys.modules, "frappe.utils", frappe_utils)
	fake_frappe.utils = frappe_utils

	# The module imports ERPNext's conversion-factor resolver at import time
	erpnext_module = types.ModuleType("erpnext")
	erpnext_stock = types.ModuleType("erpnext.stock")
	erpnext_get_item_details = types.ModuleType("erpnext.stock.get_item_details")
	erpnext_get_item_details.get_conversion_factor = lambda item_code, uom: {"conversion_factor": 1.0}
	erpnext_module.stock = erpnext_stock
	erpnext_stock.get_item_details = erpnext_get_item_details
	monkeypatch.setitem(sys.modules, "erpnext", erpnext_module)
	monkeypatch.setitem(sys.modules, "erpnext.stock", erpnext_stock)
	monkeypatch.setitem(sys.modules, "erpnext.stock.get_item_details", erpnext_get_item_details)

	settings_module = types.ModuleType("raso_sync.raso_sync.doctype.raso_sync_settings.raso_sync_settings")
	settings_module.RASOSyncSettings = type(
		"RASOSyncSettings",
		(),
		{"get_settings": staticmethod(lambda: SimpleNamespace(default_item="DEFAULT-ITEM"))},
	)
	monkeypatch.setitem(
		sys.modules,
		"raso_sync.raso_sync.doctype.raso_sync_settings.raso_sync_settings",
		settings_module,
	)

	return importlib.import_module("raso_sync.data_imports.sales")


def test_sales_fixture_payment_totals_match(fake_frappe, monkeypatch):
	mod = import_sales_module(fake_frappe, monkeypatch)
	root = load_sales_fixture()

	result = mod.validate_sales_payments(root)

	assert result["valid"] is True
	assert result["error"] == ""
	assert result["sales_payments"] == pytest.approx({"2": 12.1, "0": 5.2, "1001": 0.03})
	assert result["total_payments"] == pytest.approx({"2": 12.1, "0": 5.2, "1001": 0.03})


def load_sales_fixture():
	xml_path = Path(__file__).with_name("sales.xml")
	return ET.fromstring(xml_path.read_text(encoding="utf-8"))


def fixture_sale_by_code(code):
	for sale in load_sales_fixture().findall("Sales/Sale"):
		if sale.findtext("CODE") == code:
			return sale
	raise AssertionError(f"Fixture sale with code {code} was not found")


class InvoiceSpy:
	def __init__(self):
		self.items = []

	def append(self, fieldname, value):
		assert fieldname == "items"
		self.items.append(value)


class SalesDbSpy:
	def __init__(self, barcode_values=None, existing_items=None):
		self.barcode_values = barcode_values or {}
		self.existing_items = existing_items or set()
		self.barcode_queries = []
		self.exists_queries = []

	def get_value(self, doctype, filters, fields):
		assert doctype == "Item Barcode"
		self.barcode_queries.append(filters["barcode"])
		return self.barcode_values.get(filters["barcode"])

	def exists(self, doctype, item_code):
		assert doctype == "Item"
		self.exists_queries.append(item_code)
		return item_code in self.existing_items


@pytest.mark.parametrize(
	(
		"barcode_values",
		"existing_items",
		"expected_item",
		"expected_uom",
		"expected_factor",
		"expected_queries",
	),
	[
		({"2201100": ("ITEM-STRIPPED", "Kg")}, set(), "ITEM-STRIPPED", "Kg", 2.0, ["2201100"]),
		(
			{"0000002201100": ("ITEM-FULL", "Nos")},
			set(),
			"ITEM-FULL",
			"Nos",
			1.0,
			["2201100", "0000002201100"],
		),
		({}, {"P0001"}, "P0001", "Nos", 1.0, ["2201100", "0000002201100"]),
	],
)
def test_add_item_to_invoice_respects_barcode_uom(
	fake_frappe,
	monkeypatch,
	barcode_values,
	existing_items,
	expected_item,
	expected_uom,
	expected_factor,
	expected_queries,
):
	mod = import_sales_module(fake_frappe, monkeypatch)
	db = SalesDbSpy(barcode_values=barcode_values, existing_items=existing_items)
	fake_frappe.db = db
	settings = SimpleNamespace(default_item="DEFAULT-ITEM")
	monkeypatch.setattr(mod.RASOSyncSettings, "get_settings", staticmethod(lambda: settings))
	# The item master keeps its own stock UOM; the barcode UOM never replaces it.
	fake_frappe.get_cached_value = lambda doctype, name, field: "Nos"

	def fake_get_conversion_factor(item_code, uom):
		# ERPNext resolves the factor from the item's UOM Conversion Detail table
		return {"conversion_factor": 2.0 if uom == "Kg" else 1.0}

	monkeypatch.setattr(mod, "get_conversion_factor", fake_get_conversion_factor)
	invoice = InvoiceSpy()

	errors = mod._add_item_to_invoice(invoice, fixture_sale_by_code("0000002201100"), settings)

	assert errors == []
	item = invoice.items[0]
	assert item["item_code"] == expected_item
	assert item["uom"] == expected_uom
	assert item["stock_uom"] == "Nos"
	assert item["conversion_factor"] == expected_factor
	assert db.barcode_queries == expected_queries


def test_add_item_to_invoice_uses_default_item_when_lookup_fails(fake_frappe, monkeypatch):
	mod = import_sales_module(fake_frappe, monkeypatch)
	db = SalesDbSpy()
	fake_frappe.db = db
	settings = SimpleNamespace(default_item="DEFAULT-ITEM")
	monkeypatch.setattr(mod.RASOSyncSettings, "get_settings", staticmethod(lambda: settings))
	fake_frappe.get_cached_value = lambda doctype, name, field: "Nos"
	invoice = InvoiceSpy()

	errors = mod._add_item_to_invoice(invoice, fixture_sale_by_code("0000002201100"), settings)

	item = invoice.items[0]
	assert item["item_code"] == "DEFAULT-ITEM"
	assert item["uom"] == "Nos"
	assert item["conversion_factor"] == 1.0
	assert errors == ["Item not found with a barcode 0000002201100, code P0001"]
	assert fake_frappe.logged_errors[0][0] == "RASO Import - No item"


# Type 1 payload: same `SalesSync` root, with the client repeated as root attributes and the
# invoice number carried on the root instead of on the receipt.
PARTNER_ROOT = """<?xml version="1.0" encoding="utf-8"?>
<SalesSync ShopNo="48" PosNo="" InvoiceNo="SF-POS-000127" PartnerCode="300512345" PartnerName="UAB Nemuno maistas" PartnerVATCode="LT300512345" PartnerAddress="Vilniaus g. 12-3, Kaunas" LASTZ="Z123">
  <Sales SaleDate="2026-01-06" SaleTime="08:34:44" InvoiceDate="2026-01-06" InvoiceTime="09:12:03" UserId="55" ShopNo="48" PosNo="2" ReceiptNo="228105">
    <Sale>
      <CODE>2000000000015</CODE>
      <VCODE />
      <NAME>PIENAS 2,5% 1L</NAME>
      <QTY>2.000</QTY>
      <AMOUNT>1.90</AMOUNT>
      <VATSUM>0.33</VATSUM>
      <QTYMANUAL>0</QTYMANUAL>
      <AMOUNTMANUAL>0</AMOUNTMANUAL>
      <VATSUMMANUAL>0</VATSUMMANUAL>
      <DISCOUNT>0</DISCOUNT>
      <LOYALTYCARDNO />
    </Sale>
    <Payment>
      <CODE>0</CODE>
      <AMOUNT>1.900</AMOUNT>
      <PAYMETHOD>0</PAYMETHOD>
    </Payment>
  </Sales>
</SalesSync>
"""


class CustomerDbSpy:
	def __init__(self, business_code_customer=None, tax_id_customer=None):
		self.business_code_customer = business_code_customer
		self.tax_id_customer = tax_id_customer
		self.queries = []

	def get_value(self, doctype, filters, fieldname):
		assert doctype == "Customer"
		assert fieldname == "name"
		self.queries.append(filters)
		if "business_code" in filters:
			return self.business_code_customer
		return self.tax_id_customer

	def get_single_value(self, doctype, fieldname):
		return None


class CustomerSpy:
	def __init__(self, name="CUST-NEW"):
		self.name = name
		self.inserted = None
		self.raises = False
		self.on_insert = None

	def insert(self, ignore_permissions=False):
		if self.on_insert:
			self.on_insert()
		if self.raises:
			raise RuntimeError("duplicate business code")
		self.inserted = ignore_permissions
		return self


def stub_sales_pipeline(monkeypatch, mod):
	"""Replace the parts of ``sales_internal`` that need a real site."""
	captured = []

	def process_sales(sale, is_return, partner):
		captured.append(partner)
		return {"receipt_no": sale.get("ReceiptNo"), "status": "success", "message": "ok"}

	monkeypatch.setattr(mod, "process_sales", process_sales)
	monkeypatch.setattr(
		mod.RASOSyncSettings, "update_last_sale_import", staticmethod(lambda: None), raising=False
	)
	mod.frappe.db = SimpleNamespace(commit=lambda: None, rollback=lambda: None)
	return captured


def test_get_partner_reads_type_1_root_attributes(fake_frappe, monkeypatch):
	mod = import_sales_module(fake_frappe, monkeypatch)

	assert mod.get_partner(ET.fromstring(PARTNER_ROOT)) == {
		"code": "300512345",
		"name": "UAB Nemuno maistas",
		"vat": "LT300512345",
		"address": "Vilniaus g. 12-3, Kaunas",
		"invoice_no": "SF-POS-000127",
	}


def test_get_partner_is_none_for_anonymous_receipts(fake_frappe, monkeypatch):
	mod = import_sales_module(fake_frappe, monkeypatch)

	assert mod.get_partner(load_sales_fixture()) is None


def test_find_customer_prefers_business_code(fake_frappe, monkeypatch):
	mod = import_sales_module(fake_frappe, monkeypatch)
	db = CustomerDbSpy(business_code_customer="CUST-1", tax_id_customer="CUST-2")
	fake_frappe.db = db

	customer = mod.find_customer({"code": "300512345", "vat": "LT300512345"})

	assert customer == "CUST-1"
	assert db.queries == [{"business_code": "300512345"}]


def test_find_customer_falls_back_to_an_exact_vat_number(fake_frappe, monkeypatch):
	mod = import_sales_module(fake_frappe, monkeypatch)
	db = CustomerDbSpy()
	fake_frappe.db = db

	assert mod.find_customer({"code": "300512345", "vat": "LT300512345"}) is None
	assert db.queries == [
		{"business_code": "300512345"},
		{"tax_id": "LT300512345"},
	]


def test_find_customer_does_not_query_without_identifiers(fake_frappe, monkeypatch):
	mod = import_sales_module(fake_frappe, monkeypatch)
	db = CustomerDbSpy()
	fake_frappe.db = db

	assert mod.find_customer({"code": "", "vat": ""}) is None
	assert db.queries == []


def test_resolve_customer_creates_a_missing_customer(fake_frappe, monkeypatch):
	mod = import_sales_module(fake_frappe, monkeypatch)
	created = CustomerSpy()
	fake_frappe.db = CustomerDbSpy()
	fake_frappe.new_doc = lambda doctype: created

	customer = mod.resolve_customer(
		{
			"code": "300512345",
			"name": "UAB Nemuno maistas",
			"vat": "LT300512345",
			"address": "Vilniaus g. 12-3, Kaunas",
			"invoice_no": "SF-POS-000127",
		}
	)

	assert customer == "CUST-NEW"
	assert created.customer_name == "UAB Nemuno maistas"
	assert created.customer_type == "Company"
	assert created.business_code == "300512345"
	assert created.tax_id == "LT300512345"
	assert created.customer_group == "All Customer Groups"
	assert created.territory == "All Territories"
	assert created.inserted is True


def test_resolve_customer_reuses_the_winner_of_an_insert_race(fake_frappe, monkeypatch):
	mod = import_sales_module(fake_frappe, monkeypatch)
	created = CustomerSpy()
	db = CustomerDbSpy()
	created.raises = True
	created.on_insert = lambda: setattr(db, "tax_id_customer", "CUST-WINNER")
	fake_frappe.db = db
	fake_frappe.new_doc = lambda doctype: created

	customer = mod.resolve_customer({"code": "300512345", "vat": "LT300512345"})

	assert customer == "CUST-WINNER"


def test_resolve_customer_does_not_create_a_known_customer(fake_frappe, monkeypatch):
	mod = import_sales_module(fake_frappe, monkeypatch)
	fake_frappe.db = CustomerDbSpy(business_code_customer="CUST-1")

	def unexpected(doctype):
		raise AssertionError("no Customer should be created")

	fake_frappe.new_doc = unexpected

	assert mod.resolve_customer({"code": "300512345", "vat": "LT300512345"}) == "CUST-1"


def test_get_existing_invoice_ignores_cancelled_amendments(fake_frappe, monkeypatch):
	mod = import_sales_module(fake_frappe, monkeypatch)
	calls = {}

	def get_all(doctype, **kwargs):
		calls["doctype"] = doctype
		calls.update(kwargs)
		return [{"name": "SF-POS-000127", "docstatus": 1, "customer": "CUST-1"}]

	fake_frappe.get_all = get_all

	result = mod.get_existing_invoice("48-2-228105")

	assert calls["doctype"] == "Sales Invoice"
	assert calls["filters"] == {"raso_receipt_no": "48-2-228105", "docstatus": ("<", 2)}
	assert calls["limit_page_length"] == 1
	assert result["customer"] == "CUST-1"


def test_get_existing_invoice_returns_none_when_the_receipt_is_new(fake_frappe, monkeypatch):
	mod = import_sales_module(fake_frappe, monkeypatch)
	fake_frappe.get_all = lambda doctype, **kwargs: []

	assert mod.get_existing_invoice("48-2-228105") is None


PARTNER = {"code": "300512345", "name": "UAB Nemuno maistas", "vat": "LT300512345"}


@pytest.mark.parametrize(
	("existing", "customer", "partner", "expected_plan"),
	[
		(None, "CUST-1", PARTNER, "create"),
		(None, "CUST-1", None, "create"),
		(SimpleNamespace(docstatus=1, customer="CUST-1"), "CUST-1", PARTNER, "skip"),
		(SimpleNamespace(docstatus=0, customer="CUST-1"), "CUST-1", PARTNER, "skip"),
		(SimpleNamespace(docstatus=0, customer="DEFAULT"), "CUST-1", PARTNER, "replace"),
		(SimpleNamespace(docstatus=1, customer="DEFAULT"), "CUST-1", PARTNER, "amend"),
		# A late type 0 payload must not re-attribute a correctly attributed invoice
		(SimpleNamespace(docstatus=1, customer="CUST-1"), "DEFAULT", None, "skip"),
		(SimpleNamespace(docstatus=0, customer="CUST-1"), "DEFAULT", None, "skip"),
	],
)
def test_plan_for_existing_invoice(fake_frappe, monkeypatch, existing, customer, partner, expected_plan):
	mod = import_sales_module(fake_frappe, monkeypatch)

	assert mod.plan_for_existing_invoice(existing, customer, partner) == expected_plan


def test_set_issued_invoice_type_marks_returns_as_credit_invoices(fake_frappe, monkeypatch):
	mod = import_sales_module(fake_frappe, monkeypatch)
	fake_frappe.get_meta = lambda doctype: SimpleNamespace(has_field=lambda fieldname: True)
	invoice = SimpleNamespace(is_return=1)

	mod.set_issued_invoice_type(invoice)

	assert invoice.invoice_type_lt == "Issued KS: Credit VAT invoice"


def test_set_issued_invoice_type_marks_sales_as_standard_invoices(fake_frappe, monkeypatch):
	mod = import_sales_module(fake_frappe, monkeypatch)
	fake_frappe.get_meta = lambda doctype: SimpleNamespace(has_field=lambda fieldname: True)
	invoice = SimpleNamespace(is_return=0)

	mod.set_issued_invoice_type(invoice)

	assert invoice.invoice_type_lt == "Issued SF: Standard VAT invoice"


def test_set_issued_invoice_type_does_nothing_without_lithuania_compliance(fake_frappe, monkeypatch):
	mod = import_sales_module(fake_frappe, monkeypatch)
	fake_frappe.get_meta = lambda doctype: SimpleNamespace(has_field=lambda fieldname: False)
	invoice = SimpleNamespace(is_return=0)

	mod.set_issued_invoice_type(invoice)

	assert not hasattr(invoice, "invoice_type_lt")


def test_partner_payload_without_root_totals_skips_payment_validation(fake_frappe, monkeypatch):
	mod = import_sales_module(fake_frappe, monkeypatch)
	root = ET.fromstring(PARTNER_ROOT)

	# The root carries no <Payments> totals, so the per-Sale payments cannot be reconciled.
	assert mod.validate_sales_payments(root)["valid"] is False

	stub_sales_pipeline(monkeypatch, mod)

	result = mod.sales_internal(xml_data=PARTNER_ROOT)

	assert result["status"] == "success"
	assert result["results"] == [{"receipt_no": "228105", "status": "success", "message": "ok"}]


def test_partner_is_passed_to_every_record_in_the_file(fake_frappe, monkeypatch):
	mod = import_sales_module(fake_frappe, monkeypatch)
	captured = stub_sales_pipeline(monkeypatch, mod)

	mod.sales_internal(xml_data=PARTNER_ROOT)

	assert captured == [
		{
			"code": "300512345",
			"name": "UAB Nemuno maistas",
			"vat": "LT300512345",
			"address": "Vilniaus g. 12-3, Kaunas",
			"invoice_no": "SF-POS-000127",
		}
	]


def test_partner_payload_with_several_records_is_rejected(fake_frappe, monkeypatch):
	mod = import_sales_module(fake_frappe, monkeypatch)
	captured = stub_sales_pipeline(monkeypatch, mod)
	root = ET.fromstring(PARTNER_ROOT)
	root.append(ET.fromstring(ET.tostring(root.find("Sales"))))

	result = mod.sales_internal(xml_data=ET.tostring(root, encoding="unicode"))

	assert result["status"] == "error"
	assert "exactly one Sales record" in result["message"]
	assert captured == []


def test_anonymous_payload_still_validates_payments(fake_frappe, monkeypatch):
	mod = import_sales_module(fake_frappe, monkeypatch)
	stub_sales_pipeline(monkeypatch, mod)
	root = ET.fromstring(PARTNER_ROOT)
	del root.attrib["PartnerCode"]
	del root.attrib["PartnerName"]
	del root.attrib["PartnerVATCode"]

	result = mod.sales_internal(xml_data=ET.tostring(root, encoding="unicode"))

	assert result["status"] == "error"
	assert "Payment validation failed" in result["message"]


def test_sales_internal_does_not_commit_failed_records(fake_frappe, monkeypatch):
	mod = import_sales_module(fake_frappe, monkeypatch)
	events = []
	monkeypatch.setattr(
		mod,
		"process_sales",
		lambda sale, is_return, partner: {"receipt_no": "228105", "status": "error", "message": "boom"},
	)
	monkeypatch.setattr(
		mod.RASOSyncSettings, "update_last_sale_import", staticmethod(lambda: None), raising=False
	)
	fake_frappe.db = SimpleNamespace(
		commit=lambda: events.append("commit"), rollback=lambda: events.append("rollback")
	)

	result = mod.sales_internal(xml_data=PARTNER_ROOT)

	assert result["status"] == "error"
	assert events == []


@pytest.mark.parametrize(
	("docstatus", "expected_events"),
	[(0, ["delete", "insert", "rollback"]), (1, ["cancel", "insert", "rollback"])],
)
def test_process_sales_rolls_back_when_replacing_an_existing_invoice_fails(
	fake_frappe, monkeypatch, docstatus, expected_events
):
	mod = import_sales_module(fake_frappe, monkeypatch)
	events = []

	settings = SimpleNamespace(
		default_customer="DEFAULT-CUST",
		debit_to_account="Debtors",
		debit_to_account_returns=None,
		invoice_price_list="Standard Selling",
		default_naming_series="POS-.#####",
		vat_account=None,
		rounding_codes=None,
		add_payments_to_invoices=0,
		employee_mappings=None,
		submit_sales_documents=1,
		use_shop_no_and_pos_no=False,
	)
	monkeypatch.setattr(mod.RASOSyncSettings, "get_settings", staticmethod(lambda: settings))
	monkeypatch.setattr(mod, "resolve_customer", lambda partner: "CUST-NEW")
	monkeypatch.setattr(
		mod,
		"get_existing_invoice",
		lambda receipt: SimpleNamespace(name="OLD-INV", docstatus=docstatus, customer="CUST-OLD"),
	)

	fake_frappe.db = SimpleNamespace(
		get_single_value=lambda *args, **kwargs: None,
		get_value=lambda *args, **kwargs: SimpleNamespace(enabled=1, selling=1),
		rollback=lambda: events.append("rollback"),
		commit=lambda: events.append("commit"),
	)
	fake_frappe.get_cached_value = lambda *args, **kwargs: "EUR"
	fake_frappe.get_meta = lambda doctype: SimpleNamespace(has_field=lambda fieldname: False)
	fake_frappe.delete_doc = lambda *args, **kwargs: events.append("delete")
	fake_frappe.get_doc = lambda doctype, name: SimpleNamespace(cancel=lambda: events.append("cancel"))

	class FailingInvoice:
		company = "Test Co"

		def __init__(self):
			self.items = []
			self.flags = SimpleNamespace()

		def append(self, *args, **kwargs):
			pass

		def insert(self, set_name=None):
			events.append("insert")
			raise RuntimeError("insert failed")

	fake_frappe.new_doc = lambda doctype: FailingInvoice()

	sale = ET.fromstring(
		'<Sales ReceiptNo="100" SaleDate="2026-12-18" SaleTime="10:00:00" ShopNo="1" PosNo="1" />'
	)

	result = mod.process_sales(sale, False, {"code": "C", "name": "N", "vat": "V", "invoice_no": ""})

	assert result["status"] == "error"
	assert result["message"] == "insert failed"
	assert events == expected_events
