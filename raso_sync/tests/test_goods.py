from __future__ import annotations

import importlib
import re
import sqlite3
import sys
from datetime import date, datetime
from types import SimpleNamespace

PARAM_RE = re.compile(r"%\((\w+)\)s")


class FakeSettings:
	def __init__(self, price_list=None, deposit_package_item=None, tax_template_mappings=None):
		self.price_list = price_list
		self.deposit_package_item = deposit_package_item
		self.item_tax_template_mappings = tax_template_mappings or []

	def get(self, key, default=None):
		return getattr(self, key, default)


def import_goods_module(
	fake_frappe, price_list="Retail", deposit_package_item=None, tax_template_mappings=None
):
	sys.modules.pop("raso_sync.data_exports.goods", None)
	mod = importlib.import_module("raso_sync.data_exports.goods")
	fake_frappe.get_single = lambda doctype: FakeSettings(
		price_list=price_list,
		deposit_package_item=deposit_package_item,
		tax_template_mappings=tax_template_mappings,
	)
	return mod


def goods_row(**overrides):
	row = {
		"name": "ITEM-1",
		"item_code": "ITEM-1",
		"item_name": "Item 1",
		"stock_uom": "Nos",
		"description": None,
		"disabled": 0,
		"modified": "2026-01-01 10:00:00",
		"deposit_package_count": 0,
		"barcode": "PACK-BARCODE",
		"uom": "Pack",
		"pos_department_no": 0,
		"is_refundable": 0,
		"raso_id": 1,
		"item_tax_templates": None,
	}
	row.update(overrides)
	return row


def package_row(**overrides):
	row = {
		"item_code": "ITEM-1",
		"uom": "Pack",
		"conversion_factor": 6,
		"base_barcode": "7540940854305",
		"has_active_price": 0,
	}
	row.update(overrides)
	return row


def install_db(fake_frappe, goods_rows, package_rows, deposit_barcode=None):
	calls = {}

	def fake_sql(query, params=None, **kwargs):
		if "tabUOM Conversion Detail" in query:
			calls["package"] = params
			return package_rows
		calls["goods"] = params
		return goods_rows

	fake_frappe.db = SimpleNamespace(sql=fake_sql, get_value=lambda *args, **kwargs: deposit_barcode)
	return calls


def test_package_barcode_gets_a_prefixed_name_without_package_content(fake_frappe):
	# Config 207 makes the POS multiply a package barcode on top of the base barcode,
	# so PackageContent* stays disabled (9ef510d); the name prefix is the package
	# marker that is sent instead.
	mod = import_goods_module(fake_frappe)
	calls = install_db(fake_frappe, [goods_row()], [package_row()])

	goods = mod.goods(1, None).find("Goods")

	assert goods.findtext("Unit") == "Pack"
	assert goods.findtext("Name") == "PACK 6x Item 1"
	assert goods.find("PackageContentBarcode") is None
	assert goods.find("PackageContentQty") is None
	assert calls["package"]["price_list"] == "Retail"


def test_package_content_omitted_when_active_price_exists(fake_frappe):
	"""A custom package price must win over multiplication from the base goods."""
	mod = import_goods_module(fake_frappe)
	install_db(fake_frappe, [goods_row()], [package_row(has_active_price=1)])

	goods = mod.goods(1, None).find("Goods")

	assert goods.find("PackageContentBarcode") is None
	assert goods.find("PackageContentQty") is None


def test_package_content_omitted_without_base_barcode(fake_frappe):
	mod = import_goods_module(fake_frappe)
	install_db(fake_frappe, [goods_row()], [package_row(base_barcode=None)])

	goods = mod.goods(1, None).find("Goods")

	assert goods.find("PackageContentBarcode") is None
	assert goods.find("PackageContentQty") is None


def test_package_content_omitted_for_conversion_factor_of_one(fake_frappe):
	mod = import_goods_module(fake_frappe)
	install_db(fake_frappe, [goods_row()], [package_row(conversion_factor=1)])

	goods = mod.goods(1, None).find("Goods")

	assert goods.find("PackageContentBarcode") is None
	assert goods.find("PackageContentQty") is None


def test_stock_uom_barcode_is_not_a_package(fake_frappe):
	mod = import_goods_module(fake_frappe)
	calls = install_db(fake_frappe, [goods_row(uom="Nos", barcode="BASE-BARCODE")], [])

	goods = mod.goods(1, None).find("Goods")

	assert goods.findtext("Unit") == "Nos"
	assert goods.find("PackageContentBarcode") is None
	assert "package" not in calls


def test_deposit_qty_multiplied_for_package_barcode(fake_frappe):
	"""deposit_package_count is per stock UOM, so a pack holds factor times as many."""
	mod = import_goods_module(fake_frappe, deposit_package_item="DEPOSIT")
	install_db(
		fake_frappe,
		[goods_row(deposit_package_count=2)],
		[package_row()],
		deposit_barcode="DEP-BARCODE",
	)

	goods = mod.goods(1, None).find("Goods")

	assert goods.findtext("ExtraQty") == "12"
	assert goods.findtext("ExtraCode") == "DEP-BARCODE"


def test_deposit_qty_unchanged_for_stock_uom_barcode(fake_frappe):
	mod = import_goods_module(fake_frappe, deposit_package_item="DEPOSIT")
	install_db(
		fake_frappe,
		[goods_row(uom="Nos", barcode="BASE-BARCODE", deposit_package_count=2)],
		[],
		deposit_barcode="DEP-BARCODE",
	)

	goods = mod.goods(1, None).find("Goods")

	assert goods.findtext("ExtraQty") == "2"


def test_deposit_qty_multiplied_even_when_package_price_exists(fake_frappe):
	mod = import_goods_module(fake_frappe, deposit_package_item="DEPOSIT")
	install_db(
		fake_frappe,
		[goods_row(deposit_package_count=2)],
		[package_row(has_active_price=1)],
		deposit_barcode="DEP-BARCODE",
	)

	goods = mod.goods(1, None).find("Goods")

	assert goods.find("PackageContentBarcode") is None
	assert goods.findtext("ExtraQty") == "12"


def test_deposit_qty_not_zeroed_without_conversion(fake_frappe):
	mod = import_goods_module(fake_frappe, deposit_package_item="DEPOSIT")
	install_db(
		fake_frappe,
		[goods_row(deposit_package_count=2)],
		[package_row(conversion_factor=None)],
		deposit_barcode="DEP-BARCODE",
	)

	goods = mod.goods(1, None).find("Goods")

	assert goods.findtext("ExtraQty") == "2"


def test_short_base_barcode_is_not_padded_into_package_content(fake_frappe):
	# The old zfill(13) path went away with PackageContent*, so a short base barcode
	# must not leak a padded value either.
	mod = import_goods_module(fake_frappe)
	install_db(fake_frappe, [goods_row()], [package_row(base_barcode="12345678")])

	goods = mod.goods(1, None).find("Goods")

	assert goods.findtext("Name") == "PACK 6x Item 1"
	assert goods.find("PackageContentBarcode") is None
	assert goods.find("PackageContentQty") is None


def test_is_weighing_matches_kg_and_kilogram_variants(fake_frappe):
	mod = import_goods_module(fake_frappe)
	install_db(
		fake_frappe,
		[
			goods_row(stock_uom="Kg", uom="Nos", barcode="B1"),
			goods_row(stock_uom="Kilogramas", uom="Nos", barcode="B2"),
			goods_row(stock_uom="Nos", uom="Nos", barcode="B3"),
		],
		[],
	)

	root = mod.goods(1, None)

	assert [goods.findtext("IsWeighing") for goods in root.findall("Goods")] == ["1", "1", "0"]


class BarcodeUomDb:
	"""Minimal SQLite stand-in that actually runs the barcode/UOM SQL."""

	def __init__(self):
		self.conn = sqlite3.connect(":memory:")
		self.conn.row_factory = sqlite3.Row
		self.conn.executescript(
			"""
			CREATE TABLE "tabItem" (name TEXT PRIMARY KEY, stock_uom TEXT);
			CREATE TABLE "tabItem Barcode" (parent TEXT, barcode TEXT, uom TEXT);
			CREATE TABLE "tabUOM Conversion Detail" (
				parent TEXT, uom TEXT, conversion_factor REAL
			);
			CREATE TABLE "tabItem Price" (
				name TEXT,
				item_code TEXT,
				uom TEXT,
				price_list TEXT,
				selling INTEGER,
				price_list_rate REAL,
				valid_from TEXT,
				valid_upto TEXT
			);
			"""
		)

	def insert(self, table, **values):
		columns = ", ".join(f'"{column}"' for column in values)
		marks = ", ".join("?" for _ in values)
		self.conn.execute(f'INSERT INTO "{table}" ({columns}) VALUES ({marks})', list(values.values()))

	def sql(self, query, params=None, as_dict=False, **kwargs):
		args = []

		def bind(match):
			value = (params or {})[match.group(1)]
			if isinstance(value, set | tuple | list):
				value = tuple(value)
				args.extend(value)
				return "(" + ", ".join("?" for _ in value) + ")"
			if isinstance(value, datetime):
				value = value.strftime("%Y-%m-%d %H:%M:%S")
			elif isinstance(value, date):
				value = value.isoformat()
			args.append(value)
			return "?"

		translated = PARAM_RE.sub(bind, query)
		rows = [dict(row) for row in self.conn.execute(translated, args).fetchall()]
		return rows if as_dict else [tuple(row.values()) for row in rows]


def install_barcode_uom_db(fake_frappe, price_list="Other"):
	db = BarcodeUomDb()
	db.insert("tabItem", name="ITEM-1", stock_uom="Nos")
	db.insert("tabItem Barcode", parent="ITEM-1", barcode="BASE-BARCODE", uom="Nos")
	db.insert("tabItem Barcode", parent="ITEM-1", barcode="PACK-BARCODE", uom="Pack")
	db.insert("tabUOM Conversion Detail", parent="ITEM-1", uom="Pack", conversion_factor=6)
	db.insert(
		"tabItem Price",
		name="IP-1",
		item_code="ITEM-1",
		uom="Pack",
		price_list=price_list,
		selling=1,
		price_list_rate=12.0,
		valid_from=None,
		valid_upto=None,
	)
	fake_frappe.db = SimpleNamespace(sql=db.sql)
	return db


def test_active_price_only_counts_the_configured_price_list(fake_frappe):
	"""One-list rule: prices from other lists must not suppress package detection."""
	mod = import_goods_module(fake_frappe)
	install_barcode_uom_db(fake_frappe, price_list="Other")

	info = mod.get_barcode_uom_info({"ITEM-1"}, "Retail")

	assert info[("ITEM-1", "Pack")].has_active_price is False
	assert info[("ITEM-1", "Pack")].conversion_factor == 6
	assert info[("ITEM-1", "Pack")].base_barcode == "BASE-BARCODE"


def test_active_price_matches_the_configured_price_list(fake_frappe):
	mod = import_goods_module(fake_frappe)
	install_barcode_uom_db(fake_frappe, price_list="Retail")

	info = mod.get_barcode_uom_info({"ITEM-1"}, "Retail")

	assert info[("ITEM-1", "Pack")].has_active_price is True


def test_no_price_list_matches_no_active_price(fake_frappe):
	mod = import_goods_module(fake_frappe)
	install_barcode_uom_db(fake_frappe, price_list="Retail")

	for price_list in (None, ""):
		info = mod.get_barcode_uom_info({"ITEM-1"}, price_list)
		assert info[("ITEM-1", "Pack")].has_active_price is False


def test_package_marked_without_price_list(fake_frappe):
	mod = import_goods_module(fake_frappe, price_list=None)
	install_db(fake_frappe, [goods_row()], [package_row(has_active_price=0)])

	goods = mod.goods(1, None).find("Goods")

	assert goods.findtext("Name") == "PACK 6x Item 1"


def test_vat_code_parses_the_configured_label(fake_frappe):
	"""The settings store "2 (B)"; the till expects just the number."""
	mod = import_goods_module(fake_frappe)
	vats = mod.VatCodeMap.from_mappings([{"item_tax_template": "PVM 21%", "fiscal_vat_code": "2 (B)"}])

	assert vats.for_item("PVM 21%") == "2"


def test_vat_code_first_mapped_template_wins(fake_frappe):
	mod = import_goods_module(fake_frappe)
	vats = mod.VatCodeMap.from_mappings(
		[
			{"item_tax_template": "T1", "fiscal_vat_code": "2 (B)"},
			{"item_tax_template": "T2", "fiscal_vat_code": "3 (C)"},
		]
	)

	assert vats.for_item("T3,T2,T1") == "3"


def test_vat_code_defaults_when_no_template_is_mapped(fake_frappe):
	mod = import_goods_module(fake_frappe)
	vats = mod.VatCodeMap.from_mappings([{"item_tax_template": "T1", "fiscal_vat_code": "2 (B)"}])

	assert vats.for_item(None) == "1"
	assert vats.for_item("") == "1"
	assert vats.for_item("OTHER") == "1"


def test_vat_code_incomplete_mapping_rows_are_ignored(fake_frappe):
	mod = import_goods_module(fake_frappe)
	vats = mod.VatCodeMap.from_mappings(
		[
			{"item_tax_template": None, "fiscal_vat_code": "2 (B)"},
			{"item_tax_template": "T1", "fiscal_vat_code": None},
			{"item_tax_template": "T1", "fiscal_vat_code": "   "},
		]
	)

	assert vats.by_template == {}


def test_goods_uses_mapped_vat_code(fake_frappe):
	mod = import_goods_module(
		fake_frappe,
		tax_template_mappings=[{"item_tax_template": "T1", "fiscal_vat_code": "3 (C)"}],
	)
	install_db(
		fake_frappe,
		[
			goods_row(
				uom="Nos",
				barcode="BASE-BARCODE",
				item_tax_templates="T0,T1",
			)
		],
		[],
	)

	goods = mod.goods(1, None).find("Goods")

	assert goods.findtext("VatCode") == "3"


def test_goods_defaults_vat_code_without_mapping(fake_frappe):
	mod = import_goods_module(fake_frappe)
	install_db(fake_frappe, [goods_row(uom="Nos", barcode="BASE-BARCODE")], [])

	goods = mod.goods(1, None).find("Goods")

	assert goods.findtext("VatCode") == "1"
