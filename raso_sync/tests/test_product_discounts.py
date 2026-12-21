from __future__ import annotations

import importlib
import re
import sqlite3
import sys
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

PARAM_RE = re.compile(r"%\((\w+)\)s")

# Derived from today so the "To Date is in the past" warning in collect_issues
# never makes these fixtures rot.
WINDOW_START = date.today() + timedelta(days=1)
WINDOW_END = date.today() + timedelta(days=8)

SCHEMA = """
CREATE TABLE "tabRASO Product Discount" (
	name TEXT PRIMARY KEY,
	campaign_id TEXT,
	promotion_name TEXT,
	discount_type TEXT,
	store_code TEXT,
	pos_type TEXT,
	card_required INTEGER DEFAULT 0,
	card_type INTEGER,
	card_group TEXT,
	date_from TEXT,
	date_to TEXT,
	time_from TEXT,
	time_to TEXT,
	weekdays TEXT,
	quantity REAL,
	new_price REAL,
	discount_percent REAL,
	amount_cap REAL,
	receipt_text TEXT,
	acode TEXT,
	sent_barcodes TEXT,
	creation TEXT,
	enabled INTEGER DEFAULT 1
);
CREATE TABLE "tabRASO Product Discount Item" (
	parent TEXT,
	idx INTEGER,
	enabled INTEGER DEFAULT 1,
	item_code TEXT,
	uom TEXT,
	role TEXT,
	set_group INTEGER,
	quantity_override REAL
);
CREATE TABLE "tabItem Barcode" (parent TEXT, barcode TEXT, uom TEXT);
"""


class DiscountDb:
	"""In-memory stand-in for frappe.db that actually runs the exporter's SQL."""

	def __init__(self):
		self.conn = sqlite3.connect(":memory:")
		self.conn.row_factory = sqlite3.Row
		self.conn.executescript(SCHEMA)

	def insert(self, table, **values):
		columns = ", ".join(f'"{column}"' for column in values)
		marks = ", ".join("?" for _ in values)
		self.conn.execute(f'INSERT INTO "{table}" ({columns}) VALUES ({marks})', list(values.values()))

	def sql(self, query, params=None, as_dict=False, **kwargs):
		args = []

		def bind(match):
			value = (params or {})[match.group(1)]
			if isinstance(value, tuple | list):
				args.extend(value)
				return "(" + ", ".join("?" for _ in value) + ")"
			args.append(value)
			return "?"

		translated = PARAM_RE.sub(bind, query)
		rows = [dict(row) for row in self.conn.execute(translated, args).fetchall()]
		return rows if as_dict else [tuple(row.values()) for row in rows]


@pytest.fixture
def pd(fake_frappe):
	for name in ("raso_sync.utils.product_discounts", "raso_sync.data_exports"):
		sys.modules.pop(name, None)
	return importlib.import_module("raso_sync.utils.product_discounts")


@pytest.fixture
def exporter_module(fake_frappe):
	db = DiscountDb()
	fake_frappe.db = SimpleNamespace(sql=db.sql)
	for name in (
		"raso_sync.utils.product_discounts",
		"raso_sync.data_exports",
		"raso_sync.data_exports.product_discounts",
	):
		sys.modules.pop(name, None)
	return db, importlib.import_module("raso_sync.data_exports.product_discounts")


def campaign(**overrides):
	values = {
		"campaign_id": "20261204120000001",
		"promotion_name": "Nuolaida",
		"discount_type": "New Price",
		"enabled": 1,
		"store_code": "",
		"pos_type": "All",
		"card_required": 0,
		"card_type": None,
		"card_group": "",
		"date_from": WINDOW_START.isoformat(),
		"date_to": WINDOW_END.isoformat(),
		"time_from": None,
		"time_to": None,
		"weekdays": "1234567",
		"quantity": 1,
		"new_price": 4.99,
		"discount_percent": 0,
		"amount_cap": 9999,
		"receipt_text": "",
		"acode": "",
		"sent_barcodes": None,
		"creation": "2026-12-04 10:00:00",
		"items": [],
	}
	values.update(overrides)
	return values


def barcodes(*codes):
	return [{"barcode": code, "uom": "Nos"} for code in codes]


# --------------------------------------------------------------------------- rows


def test_new_price_row(pd):
	doc = campaign(items=[{"item_code": "ITEM-1", "enabled": 1}])
	rows = pd.build_rows(doc, {"ITEM-1": barcodes("4770123456789")})

	assert len(rows) == 1
	row = rows[0]
	assert row["Type"] == "5"
	assert row["ProductCode"] == "4770123456789"
	assert row["Price"] == "4.99"
	assert row["DiscountAmount"] == "0"
	assert row["Amount"] == "9999"
	assert row["Weekdays"] == "1234567"
	assert row["StartsAt"] == f"{WINDOW_START}T00:00:00"
	assert row["EndsAt"] == f"{WINDOW_END}T23:59:59"
	assert row["BasedOnTime"] == 0
	assert row["Enabled"] == 1
	assert row["AppliesToProduct"] == 0


def test_percentage_beats_nothing_and_daily_window_sets_based_on_time(pd):
	doc = campaign(
		discount_type="First N Units",
		quantity=5,
		new_price=0,
		discount_percent=15,
		time_from="18:00:00",
		time_to="22:00:00",
		items=[{"item_code": "ITEM-1", "enabled": 1}],
	)
	row = pd.build_rows(doc, {"ITEM-1": barcodes("1007")})[0]

	assert row["Type"] == "6"
	assert row["Price"] == "0"
	assert row["DiscountAmount"] == "15"
	assert row["Quantity"] == "5"
	assert row["BasedOnTime"] == 1
	assert row["StartsAt"] == f"{WINDOW_START}T18:00:00"
	assert row["EndsAt"] == f"{WINDOW_END}T22:00:00"


def test_every_barcode_of_an_item_becomes_a_row(pd):
	doc = campaign(items=[{"item_code": "ITEM-1", "enabled": 1}])
	rows = pd.build_rows(
		doc,
		{"ITEM-1": [{"barcode": "111", "uom": "Nos"}, {"barcode": "222", "uom": "Box"}]},
	)
	assert [row["ProductCode"] for row in rows] == ["111", "222"]


def test_uom_on_the_row_limits_the_barcodes_sent(pd):
	mixed = {"ITEM-1": [{"barcode": "111", "uom": "Nos"}, {"barcode": "222", "uom": "Box"}]}

	box_only = campaign(items=[{"item_code": "ITEM-1", "enabled": 1, "uom": "Box"}])
	assert [row["ProductCode"] for row in pd.build_rows(box_only, mixed)] == ["222"]

	every_uom = campaign(items=[{"item_code": "ITEM-1", "enabled": 1, "uom": None}])
	assert [row["ProductCode"] for row in pd.build_rows(every_uom, mixed)] == ["111", "222"]


def test_same_item_on_two_rows_can_pick_one_uom_each(pd):
	mixed = {"ITEM-1": [{"barcode": "111", "uom": "Nos"}, {"barcode": "222", "uom": "Box"}]}
	doc = campaign(
		items=[
			{"item_code": "ITEM-1", "enabled": 1, "uom": "Nos"},
			{"item_code": "ITEM-1", "enabled": 1, "uom": "Box"},
		]
	)
	assert [row["ProductCode"] for row in pd.build_rows(doc, mixed)] == ["111", "222"]


def test_uom_without_a_barcode_is_an_error(pd):
	doc = campaign(items=[{"item_code": "ITEM-1", "enabled": 1, "uom": "Kg"}])
	issues = pd.collect_issues(doc, {"ITEM-1": barcodes("111")})
	assert messages(issues, "error") == ["Item ITEM-1 has no barcode in UOM Kg."]


def test_every_row_gets_its_own_id(pd):
	doc = campaign(
		discount_type="New Price",
		quantity=1,
		new_price=4.99,
		items=[
			{"item_code": "A", "enabled": 1},
			{"item_code": "B", "enabled": 1},
		],
	)
	rows = pd.build_rows(doc, {"A": barcodes("111", "222"), "B": barcodes("333")})

	assert len(rows) == 3
	assert {row["AID"] for row in rows} == {"20261204120000001"}
	assert len({row["ID"] for row in rows}) == 3
	assert all(len(row["ID"]) == 17 and int(row["ID"]) > 20180101000000000 for row in rows)


def test_bundle_roles_and_empty_status(pd):
	doc = campaign(
		discount_type="Bundle",
		quantity=3,
		items=[
			{"item_code": "TRIGGER", "enabled": 1, "role": "Trigger Good"},
			{"item_code": "TARGET", "enabled": 1, "role": "Discounted Good"},
			{"item_code": "SAME", "enabled": 1, "role": "Trigger & Discount"},
		],
	)
	rows = pd.build_rows(
		doc,
		{"TRIGGER": barcodes("1004"), "TARGET": barcodes("1006"), "SAME": barcodes("1007")},
	)
	by_code = {row["ProductCode"]: row for row in rows}

	assert by_code["1004"]["DiscountFromProduct"] == 1
	assert by_code["1004"]["AppliesToProduct"] == 0
	assert by_code["1006"]["AppliesToProduct"] == 1
	assert by_code["1006"]["DiscountFromProduct"] == 0
	assert by_code["1007"]["AppliesToProduct"] == 1
	assert by_code["1007"]["DiscountFromProduct"] == 1
	assert all(row["Type"] == "7" for row in rows)
	# An empty (but present) Status keeps the till on the normal bundle formula.
	assert all(row["Status"] == "" for row in rows)


def test_product_set_uses_group_and_total_price(pd):
	doc = campaign(
		discount_type="Product Set",
		new_price=5.0,
		quantity=1,
		items=[
			{"item_code": "COFFEE", "enabled": 1, "set_group": 1, "quantity_override": 2},
			{"item_code": "MILK", "enabled": 1, "set_group": 2, "quantity_override": 1},
		],
	)
	rows = pd.build_rows(doc, {"COFFEE": barcodes("2001"), "MILK": barcodes("2002")})
	by_code = {row["ProductCode"]: row for row in rows}

	assert by_code["2001"]["Type"] == "9"
	assert by_code["2001"]["Group"] == 1
	assert by_code["2001"]["Quantity"] == "2"
	assert by_code["2002"]["Group"] == 2
	assert by_code["2002"]["Quantity"] == "1"
	assert all(row["Price"] == "5" for row in rows)
	assert all(row["Amount"] == "9999" for row in rows)


def test_receipt_text_has_no_items_and_keeps_its_own_identity(pd):
	doc = campaign(discount_type="Receipt Text", receipt_text="Akcija -20 %", items=[])
	rows = pd.build_rows(doc, {})

	assert len(rows) == 1
	row = rows[0]
	assert row["Type"] == "8"
	assert row["ProductCode"] == doc["campaign_id"]
	assert row["Status"] == "P"
	assert row["Name"] == "Akcija -20 %"
	assert row["Quantity"] == "0"


def test_receipt_text_without_items_ignores_the_minimums(pd):
	# Nothing is bound, so the till would measure the minimums against the whole
	# basket: send no gate at all and let the text print on every receipt.
	doc = campaign(discount_type="Receipt Text", receipt_text="Akcija", quantity=3, amount_cap=50, items=[])
	row = pd.build_rows(doc, {})[0]

	assert row["ProductCode"] == doc["campaign_id"]
	assert row["Quantity"] == "0"
	assert row["Price"] == "0"


def test_receipt_text_binds_goods_as_a_print_condition(pd):
	# One row per barcode, all sharing the AID: the till sums the bound goods and
	# prints the text only when both minimums are reached.
	doc = campaign(
		discount_type="Receipt Text",
		receipt_text="Akcija -20 %",
		quantity=2,
		amount_cap=10,
		items=[{"item_code": "COFFEE", "enabled": 1}],
	)
	rows = pd.build_rows(doc, {"COFFEE": barcodes("2001", "2002")})

	assert [row["ProductCode"] for row in rows] == ["2001", "2002"]
	assert {row["AID"] for row in rows} == {doc["campaign_id"]}
	assert all(row["Type"] == "8" for row in rows)
	assert all(row["Status"] == "P" for row in rows)
	assert all(row["Name"] == "Akcija -20 %" for row in rows)
	assert all(row["Quantity"] == "2" for row in rows)
	assert all(row["Price"] == "10" for row in rows)
	assert all(row["Amount"] == "9999" for row in rows)
	assert len({row["ID"] for row in rows}) == len(rows)


def test_receipt_text_disabled_item_drops_out_of_the_gate(pd):
	doc = campaign(
		discount_type="Receipt Text",
		receipt_text="Akcija",
		quantity=2,
		items=[{"item_code": "COFFEE", "enabled": 0}],
	)
	assert pd.build_rows(doc, {"COFFEE": barcodes("2001")})[0]["Enabled"] == 0


def test_receipt_text_item_without_a_barcode_prints_nothing(pd):
	# Falling back to the ungated row would print the text everywhere.
	doc = campaign(discount_type="Receipt Text", receipt_text="Akcija", items=[{"item_code": "COFFEE"}])
	assert pd.build_rows(doc, {"COFFEE": []}) == []


def test_receipt_text_no_limit_amount_is_no_minimum(pd):
	# 9999 is the shared "no limit" sentinel; as a print condition it would be a
	# gate no basket ever reaches.
	doc = campaign(
		discount_type="Receipt Text",
		receipt_text="Akcija",
		quantity=0,
		amount_cap=9999,
		items=[{"item_code": "COFFEE", "enabled": 1}],
	)
	row = pd.build_rows(doc, {"COFFEE": barcodes("2001")})[0]
	assert row["Price"] == "0"
	# No units either, but a gated advert still waits for one unit of the goods.
	assert row["Quantity"] == "1"


def test_receipt_text_warns_about_unused_minimums(pd):
	doc = campaign(discount_type="Receipt Text", receipt_text="Akcija", quantity=5, items=[])
	issues = pd.collect_issues(doc, {})

	assert messages(issues, "error") == []
	assert any("prints on every receipt" in message for message in messages(issues, "warning"))


def test_receipt_text_hash_is_reported_as_truncating(pd):
	# The printer drops everything from the first '#', so the text would be cut.
	doc = campaign(discount_type="Receipt Text", receipt_text="Akcija #1", items=[])
	issues = pd.collect_issues(doc, {})

	assert messages(issues, "error") == []
	assert any("drops everything" in message for message in messages(issues, "warning"))


def test_receipt_text_goods_default_to_one_unit(pd):
	# A gated advert never goes out ungated: without a Quantity it waits for one unit, so binding goods always means "only when they are in the basket".
	doc = campaign(
		discount_type="Receipt Text",
		receipt_text="Akcija",
		quantity=0,
		amount_cap=0,
		items=[{"item_code": "COFFEE", "enabled": 1}],
	)
	row = pd.build_rows(doc, {"COFFEE": barcodes("2001")})[0]

	assert row["Quantity"] == "1"
	assert row["Price"] == "0"
	assert pd.collect_issues(doc, {"COFFEE": barcodes("2001")}) == []


def test_receipt_text_with_goods_and_a_minimum_is_quiet(pd):
	doc = campaign(
		discount_type="Receipt Text",
		receipt_text="Akcija",
		quantity=2,
		amount_cap=0,
		items=[{"item_code": "COFFEE", "enabled": 1}],
	)
	assert pd.collect_issues(doc, {"COFFEE": barcodes("2001")}) == []


def test_adding_goods_switches_the_ungated_advert_off(pd):
	# The campaign first went out as one ungated row keyed on the campaign id; once
	# goods gate it that row has to be disabled, or the till may pick it as the
	# representative row and print the text everywhere.
	doc = campaign(
		discount_type="Receipt Text",
		receipt_text="Akcija",
		quantity=2,
		items=[{"item_code": "COFFEE", "enabled": 1}],
		sent_barcodes=f"{campaign()['campaign_id']}|0",
	)
	wire = pd.with_tombstones(doc, pd.build_rows(doc, {"COFFEE": barcodes("2001")}))

	retired = [row for row in wire if row["ProductCode"] == doc["campaign_id"]]
	assert len(retired) == 1
	assert retired[0]["Enabled"] == 0
	assert [row["ProductCode"] for row in wire if row["Enabled"]] == ["2001"]


def test_ungated_advert_records_its_own_row(pd):
	doc = campaign(discount_type="Receipt Text", receipt_text="Akcija", items=[])
	rows = pd.build_rows(doc, {})

	assert pd.format_sent_rows(rows) == f"{doc['campaign_id']}|0"
	assert pd.with_tombstones(doc, rows) == rows


def test_disabled_item_is_still_emitted(pd):
	doc = campaign(items=[{"item_code": "ITEM-1", "enabled": 0}])
	row = pd.build_rows(doc, {"ITEM-1": barcodes("111")})[0]
	assert row["Enabled"] == 0


def test_item_listed_twice_is_an_error(pd):
	# Barcodes are unique in ERPNext, so a repeat can only be the same item twice.
	doc = campaign(
		items=[
			{"item_code": "ITEM-1", "enabled": 1},
			{"item_code": "ITEM-1", "enabled": 1},
		]
	)
	issues = pd.collect_issues(doc, {"ITEM-1": barcodes("111")})
	assert messages(issues, "error") == [
		"ITEM-1 is listed more than once - the till would receive the same row twice."
	]


def test_same_item_on_two_uoms_is_not_a_repeat(pd):
	mixed = {"ITEM-1": [{"barcode": "111", "uom": "Nos"}, {"barcode": "222", "uom": "Box"}]}
	doc = campaign(
		items=[
			{"item_code": "ITEM-1", "enabled": 1, "uom": "Nos"},
			{"item_code": "ITEM-1", "enabled": 1, "uom": "Box"},
		]
	)
	assert messages(pd.collect_issues(doc, mixed), "error") == []


# --------------------------------------------------------------- row identity


def test_item_identity_is_the_frozen_item_columns(pd):
	row = {"item_code": " ITEM-1 ", "uom": " Nos ", "role": " Trigger & Discount ", "set_group": "2"}
	assert pd.item_identity(row) == ("ITEM-1", "Nos")


def test_role_and_set_slot_are_payload_not_identity(pd):
	# The till overwrites both on a key match, so a saved row may change them.
	before = campaign(
		discount_type="Bundle",
		items=[{"item_code": "ITEM-1", "role": "Trigger Good", "set_group": 1}],
	)
	after = campaign(
		discount_type="Bundle",
		items=[{"item_code": "ITEM-1", "role": "Discounted Good", "set_group": 2}],
	)
	assert pd.item_identity(before["items"][0]) == pd.item_identity(after["items"][0])
	assert pd.changed_row_quantities(before, after) == []


def test_changed_units_per_set_changes_the_row_quantity(pd):
	# Units per Set is sent as Quantity, one of the six merge-key columns.
	before = campaign(
		discount_type="Product Set", items=[{"item_code": "ITEM-1", "set_group": 1, "quantity_override": 2}]
	)
	after = campaign(
		discount_type="Product Set", items=[{"item_code": "ITEM-1", "set_group": 1, "quantity_override": 3}]
	)
	assert pd.changed_row_quantities(before, after) == ["ITEM-1"]


def test_changed_campaign_quantity_changes_the_row_quantity(pd):
	before = campaign(discount_type="Bundle", quantity=1, items=[{"item_code": "ITEM-1"}])
	after = campaign(discount_type="Bundle", quantity=2, items=[{"item_code": "ITEM-1"}])
	assert pd.changed_row_quantities(before, after) == ["ITEM-1"]


def test_unchanged_units_per_set_is_not_a_quantity_change(pd):
	rows = [{"item_code": "ITEM-1", "set_group": 1, "quantity_override": "2.0"}]
	before = campaign(discount_type="Product Set", items=rows)
	after = campaign(discount_type="Product Set", items=[dict(rows[0])])
	assert pd.changed_row_quantities(before, after) == []


def test_clearing_units_per_set_falls_back_to_the_campaign_quantity(pd):
	before = campaign(
		discount_type="Product Set",
		quantity=2,
		items=[{"item_code": "ITEM-1", "set_group": 1, "quantity_override": 4}],
	)
	after = campaign(discount_type="Product Set", quantity=2, items=[{"item_code": "ITEM-1", "set_group": 1}])
	assert pd.changed_row_quantities(before, after) == ["ITEM-1"]


def test_units_per_set_is_ignored_by_the_other_types(pd):
	before = campaign(discount_type="Bundle", items=[{"item_code": "ITEM-1", "quantity_override": 2}])
	after = campaign(discount_type="Bundle", items=[{"item_code": "ITEM-1", "quantity_override": 5}])
	assert pd.changed_row_quantities(before, after) == []


def test_an_added_row_is_not_a_quantity_change(pd):
	before = campaign(discount_type="Product Set", items=[{"item_code": "ITEM-1", "set_group": 1}])
	after = campaign(
		discount_type="Product Set",
		items=[
			{"item_code": "ITEM-1", "set_group": 1},
			{"item_code": "ITEM-2", "set_group": 2, "quantity_override": 3},
		],
	)
	assert pd.changed_row_quantities(before, after) == []


def test_changed_row_quantity_is_tracked_by_row_name(pd):
	# The same item on two set slots shares the identity tuple, so only the child
	# name tells which row changed.
	rows = [
		{"name": "row-a", "item_code": "ITEM-1", "set_group": 1, "quantity_override": 1},
		{"name": "row-b", "item_code": "ITEM-1", "set_group": 2, "quantity_override": 2},
	]
	before = campaign(discount_type="Product Set", items=[dict(row) for row in rows])
	after = campaign(
		discount_type="Product Set",
		items=[dict(rows[0]), dict(rows[1], quantity_override=3)],
	)
	assert pd.changed_row_quantities(before, after) == ["ITEM-1"]


def test_switching_to_a_product_set_can_change_the_row_quantity(pd):
	before = campaign(discount_type="New Price", quantity=1, items=[{"item_code": "ITEM-1"}])
	after = campaign(
		discount_type="Product Set", quantity=1, items=[{"item_code": "ITEM-1", "quantity_override": 2}]
	)
	assert pd.changed_row_quantities(before, after) == ["ITEM-1"]


def test_sent_row_snapshot_round_trips(pd):
	doc = campaign(items=[{"item_code": "ITEM-1", "enabled": 1}])
	rows = pd.build_rows(doc, {"ITEM-1": barcodes("111", "222")})

	text = pd.format_sent_rows(rows)
	assert text == "111|1\n222|1"
	assert pd.parse_sent_rows(text) == [("111", "1"), ("222", "1")]
	assert pd.parse_sent_rows("") == []
	assert pd.parse_sent_rows(None) == []


def test_sent_barcodes_that_vanished_become_disabled_rows(pd):
	# 222 was sent, then removed from the item - the till must be told to drop it.
	doc = campaign(items=[{"item_code": "ITEM-1", "enabled": 1}], sent_barcodes="111|1\n222|1")
	rows = pd.build_rows(doc, {"ITEM-1": barcodes("111")})

	wire = pd.with_tombstones(doc, rows)
	tombstones = [row for row in wire if row["ProductCode"] == "222"]

	assert len(tombstones) == 1
	assert tombstones[0]["Enabled"] == 0
	assert tombstones[0]["Quantity"] == "1"
	assert tombstones[0]["Amount"] == "9999"
	assert len({row["ID"] for row in wire}) == len(wire)


def test_unchanged_barcodes_produce_no_tombstones(pd):
	doc = campaign(items=[{"item_code": "ITEM-1", "enabled": 1}], sent_barcodes="111|1")
	rows = pd.build_rows(doc, {"ITEM-1": barcodes("111")})

	assert pd.with_tombstones(doc, rows) == rows


def test_sent_barcode_drift_is_warned(pd):
	doc = campaign(items=[{"item_code": "ITEM-1", "enabled": 1}], sent_barcodes="111|1\n222|1")
	issues = pd.collect_issues(doc, {"ITEM-1": barcodes("111")})

	assert any("no longer in this campaign" in message for message in messages(issues, "warning"))


# --------------------------------------------------------------------------- preview


def test_first_n_units_preview_stops_at_the_unit_budget(pd):
	# Quantity is how many units the promo covers, not a basket size: 2 units cost
	# 2 x promo, and the third one is already full price.
	doc = campaign(
		discount_type="First N Units",
		quantity=2,
		new_price=1,
		items=[{"item_code": "ITEM-1", "enabled": 1}],
	)
	rows = pd.build_rows(doc, {"ITEM-1": barcodes("111")})

	lines = pd.build_examples(doc, rows, {"111": 3})[0]["lines"]

	assert lines == ["2 unit(s): 2,00 €", "3 unit(s): 5,00 €"]


def test_first_n_units_preview_handles_a_budget_above_eight(pd):
	# The old preview counted `Quantity` units as promo even past the basket it showed.
	doc = campaign(
		discount_type="First N Units",
		quantity=10,
		new_price=1,
		items=[{"item_code": "ITEM-1", "enabled": 1}],
	)
	rows = pd.build_rows(doc, {"ITEM-1": barcodes("111")})

	lines = pd.build_examples(doc, rows, {"111": 3})[0]["lines"]

	assert lines == ["10 unit(s): 10,00 €", "11 unit(s): 13,00 €"]


def test_receipt_text_preview_wraps_like_the_till(pd):
	# The till splits the advert text on spaces only, at WIDTH - 5 columns, and
	# frames it with a WIDTH - 1 wide '*' border.
	text = "Laba diena, mūsų parduotuvėje šiandien visoms kavos prekėms taikoma 20 % nuolaida"
	doc = campaign(discount_type="Receipt Text", receipt_text=text, items=[])
	rows = pd.build_rows(doc, {})

	printed = pd.build_examples(doc, rows, {})[0]["printed"]

	assert printed == [
		"*" * 47,
		"Laba diena, mūsų parduotuvėje šiandien",
		"visoms kavos prekėms taikoma 20 % nuolaida",
		"*" * 47,
	]


def test_receipt_text_preview_cuts_at_hash_like_the_till(pd):
	# The till cuts at '#' without trimming, so the space before it stays.
	doc = campaign(discount_type="Receipt Text", receipt_text="Akcija #1", items=[])
	rows = pd.build_rows(doc, {})

	assert pd.build_examples(doc, rows, {})[0]["printed"] == ["*" * 47, "Akcija ", "*" * 47]


def test_receipt_text_preview_keeps_a_short_hash_text(pd):
	# The till only cuts at '#' when the text is longer than three characters.
	doc = campaign(discount_type="Receipt Text", receipt_text="a#b", items=[])
	rows = pd.build_rows(doc, {})

	assert pd.build_examples(doc, rows, {})[0]["printed"] == ["*" * 47, "a#b", "*" * 47]


def test_receipt_text_preview_keeps_an_overlong_word_whole(pd):
	# splitIntoLines never breaks a word, so a word wider than the line stays whole.
	assert pd.advert_print_lines("A" * 45) == ["A" * 45]


def test_receipt_text_preview_shows_the_print_gate(pd):
	doc = campaign(
		discount_type="Receipt Text",
		receipt_text="Akcija",
		quantity=2,
		amount_cap=10,
		items=[{"item_code": "COFFEE", "enabled": 1}],
	)
	rows = pd.build_rows(doc, {"COFFEE": barcodes("2001")})

	example = pd.build_examples(doc, rows, {})[0]

	assert example["lines"] == ["Only when those goods reach 2 unit(s) or 10,00 €"]
	assert example["printed"] == ["*" * 47, "Akcija", "*" * 47]


# --------------------------------------------------------------------------- validation


def messages(issues, severity):
	return [issue["message"] for issue in issues if issue["severity"] == severity]


def test_multi_uom_item_rejects_an_absolute_price(pd):
	doc = campaign(items=[{"item_code": "ITEM-1", "enabled": 1}])
	issues = pd.collect_issues(
		doc, {"ITEM-1": [{"barcode": "111", "uom": "Nos"}, {"barcode": "222", "uom": "Box"}]}
	)
	assert any("several UOMs" in message for message in messages(issues, "error"))


def test_absolute_price_is_fine_once_the_row_picks_one_uom(pd):
	doc = campaign(items=[{"item_code": "ITEM-1", "enabled": 1, "uom": "Nos"}])
	issues = pd.collect_issues(
		doc, {"ITEM-1": [{"barcode": "111", "uom": "Nos"}, {"barcode": "222", "uom": "Box"}]}
	)
	assert messages(issues, "error") == []


def test_multi_uom_item_accepts_a_percentage(pd):
	doc = campaign(new_price=0, discount_percent=10, items=[{"item_code": "ITEM-1", "enabled": 1}])
	issues = pd.collect_issues(
		doc, {"ITEM-1": [{"barcode": "111", "uom": "Nos"}, {"barcode": "222", "uom": "Box"}]}
	)
	assert messages(issues, "error") == []


def test_empty_weekdays_is_an_error(pd):
	doc = campaign(weekdays="", items=[{"item_code": "ITEM-1", "enabled": 1}])
	issues = pd.collect_issues(doc, {"ITEM-1": barcodes("111")})
	assert any("Weekdays" in message for message in messages(issues, "error"))


def test_reporting_code_must_fit_the_column(pd):
	items = [{"item_code": "ITEM-1", "enabled": 1}]

	too_long = "X" * 81
	doc = campaign(acode=too_long, items=items)
	assert any(
		"Reporting Code" in message
		for message in messages(pd.collect_issues(doc, {"ITEM-1": barcodes("111")}), "error")
	)

	fits = campaign(acode="X" * 80, items=items)
	assert messages(pd.collect_issues(fits, {"ITEM-1": barcodes("111")}), "error") == []


def test_zero_amount_is_an_error(pd):
	doc = campaign(amount_cap=0, items=[{"item_code": "ITEM-1", "enabled": 1}])
	issues = pd.collect_issues(doc, {"ITEM-1": barcodes("111")})
	assert any("switches the row off" in message for message in messages(issues, "error"))


@pytest.mark.parametrize(
	"discount_type",
	["New Price", "First N Units", "Every Nth Unit", "Receipt Threshold"],
)
def test_unit_types_need_exactly_one_price_input(pd, discount_type):
	items = [{"item_code": "ITEM-1", "enabled": 1}]

	both = campaign(discount_type=discount_type, quantity=2, new_price=4.99, discount_percent=10, items=items)
	assert any(
		"both set" in message
		for message in messages(pd.collect_issues(both, {"ITEM-1": barcodes("111")}), "error")
	)

	neither = campaign(discount_type=discount_type, quantity=2, new_price=0, discount_percent=0, items=items)
	assert any(
		"Fill either New Price or Discount Percent" in message
		for message in messages(pd.collect_issues(neither, {"ITEM-1": barcodes("111")}), "error")
	)

	price_only = campaign(
		discount_type=discount_type, quantity=2, new_price=4.99, discount_percent=0, items=items
	)
	assert messages(pd.collect_issues(price_only, {"ITEM-1": barcodes("111")}), "error") == []

	percent_only = campaign(
		discount_type=discount_type, quantity=2, new_price=0, discount_percent=10, items=items
	)
	assert messages(pd.collect_issues(percent_only, {"ITEM-1": barcodes("111")}), "error") == []


def test_bundle_needs_exactly_one_price_input(pd):
	items = [
		{"item_code": "TRIGGER", "enabled": 1, "role": "Trigger Good"},
		{"item_code": "TARGET", "enabled": 1, "role": "Discounted Good"},
	]
	barcodes_by_item = {"TRIGGER": barcodes("111"), "TARGET": barcodes("222")}

	both = campaign(discount_type="Bundle", quantity=3, new_price=4.99, discount_percent=5, items=items)
	assert any(
		"both set" in message for message in messages(pd.collect_issues(both, barcodes_by_item), "error")
	)

	neither = campaign(discount_type="Bundle", quantity=3, new_price=0, discount_percent=0, items=items)
	assert any(
		"Fill either New Price or Discount Percent" in message
		for message in messages(pd.collect_issues(neither, barcodes_by_item), "error")
	)


def test_price_and_percent_ranges_are_checked(pd):
	items = [{"item_code": "ITEM-1", "enabled": 1}]

	too_much = campaign(new_price=0, discount_percent=150, items=items)
	assert any(
		"between 0 and 100" in message
		for message in messages(pd.collect_issues(too_much, {"ITEM-1": barcodes("111")}), "error")
	)

	negative = campaign(new_price=-1, items=items)
	assert any(
		"cannot be negative" in message
		for message in messages(pd.collect_issues(negative, {"ITEM-1": barcodes("111")}), "error")
	)


def test_product_set_takes_only_the_total_price(pd):
	items = [
		{"item_code": "ITEM-1", "enabled": 1, "set_group": 1, "quantity_override": 1},
		{"item_code": "ITEM-2", "enabled": 1, "set_group": 2, "quantity_override": 1},
	]
	barcodes_by_item = {"ITEM-1": barcodes("111"), "ITEM-2": barcodes("112")}

	percent_only = campaign(
		discount_type="Product Set", quantity=1, new_price=0, discount_percent=10, items=items
	)
	assert any(
		"total set price" in message
		for message in messages(pd.collect_issues(percent_only, barcodes_by_item), "error")
	)

	# A leftover percentage from a previous type is ignored, not rejected.
	leftover = campaign(
		discount_type="Product Set", quantity=1, new_price=5, discount_percent=10, items=items
	)
	assert messages(pd.collect_issues(leftover, barcodes_by_item), "error") == []


def test_product_set_allows_shared_set_slots(pd):
	# A slot is a pool: the till adds up the units of every row that shares it.
	doc = campaign(
		discount_type="Product Set",
		new_price=8,
		items=[
			{"item_code": "ITEM-1", "enabled": 1, "set_group": 1, "quantity_override": 1},
			{"item_code": "ITEM-2", "enabled": 1, "set_group": 1, "quantity_override": 1},
			{"item_code": "ITEM-3", "enabled": 1, "set_group": 2, "quantity_override": 1},
		],
	)
	barcodes_by_item = {"ITEM-1": barcodes("111"), "ITEM-2": barcodes("112"), "ITEM-3": barcodes("113")}

	assert messages(pd.collect_issues(doc, barcodes_by_item), "error") == []


def test_product_set_requires_a_set_slot_on_every_row(pd):
	doc = campaign(
		discount_type="Product Set",
		new_price=8,
		items=[
			{"item_code": "ITEM-1", "enabled": 1, "set_group": 1, "quantity_override": 1},
			{"item_code": "ITEM-2", "enabled": 1, "set_group": 2, "quantity_override": 1},
			{"item_code": "ITEM-3", "enabled": 1},
		],
	)
	barcodes_by_item = {"ITEM-1": barcodes("111"), "ITEM-2": barcodes("112"), "ITEM-3": barcodes("113")}

	issues = pd.collect_issues(doc, barcodes_by_item)

	assert any("Set Slot number" in message for message in messages(issues, "error"))


def test_product_set_needs_at_least_two_set_slots(pd):
	doc = campaign(
		discount_type="Product Set",
		new_price=8,
		items=[
			{"item_code": "ITEM-1", "enabled": 1, "set_group": 1, "quantity_override": 1},
			{"item_code": "ITEM-2", "enabled": 1, "set_group": 1, "quantity_override": 1},
		],
	)
	barcodes_by_item = {"ITEM-1": barcodes("111"), "ITEM-2": barcodes("112")}

	issues = pd.collect_issues(doc, barcodes_by_item)

	assert any("at least two different Set Slots" in message for message in messages(issues, "error"))


def test_product_set_slot_rows_must_share_units_per_set(pd):
	doc = campaign(
		discount_type="Product Set",
		new_price=8,
		items=[
			{"item_code": "ITEM-1", "enabled": 1, "set_group": 1, "quantity_override": 1},
			{"item_code": "ITEM-2", "enabled": 1, "set_group": 1, "quantity_override": 2},
			{"item_code": "ITEM-3", "enabled": 1, "set_group": 2, "quantity_override": 1},
		],
	)
	barcodes_by_item = {"ITEM-1": barcodes("111"), "ITEM-2": barcodes("112"), "ITEM-3": barcodes("113")}

	issues = pd.collect_issues(doc, barcodes_by_item)

	assert any("same Units per Set" in message for message in messages(issues, "error"))


def test_product_set_slot_rows_treat_blank_units_as_one(pd):
	doc = campaign(
		discount_type="Product Set",
		new_price=8,
		items=[
			{"item_code": "ITEM-1", "enabled": 1, "set_group": 1},
			{"item_code": "ITEM-2", "enabled": 1, "set_group": 1, "quantity_override": 1},
			{"item_code": "ITEM-3", "enabled": 1, "set_group": 2},
		],
	)
	barcodes_by_item = {"ITEM-1": barcodes("111"), "ITEM-2": barcodes("112"), "ITEM-3": barcodes("113")}

	assert messages(pd.collect_issues(doc, barcodes_by_item), "error") == []


def test_product_set_preview_marks_a_shared_slot(pd):
	doc = campaign(
		discount_type="Product Set",
		new_price=8,
		items=[
			{"item_code": "ITEM-1", "enabled": 1, "set_group": 1, "quantity_override": 1},
			{"item_code": "ITEM-2", "enabled": 1, "set_group": 1, "quantity_override": 1},
			{"item_code": "ITEM-3", "enabled": 1, "set_group": 2, "quantity_override": 1},
		],
	)
	barcodes_by_item = {"ITEM-1": barcodes("111"), "ITEM-2": barcodes("112"), "ITEM-3": barcodes("113")}
	rows = pd.build_rows(doc, barcodes_by_item)

	examples = {
		example["product"]: example["lines"]
		for example in pd.build_examples(doc, rows, {"111": 4, "112": 5, "113": 3})
	}

	shared = "Slot shared by 2 goods - the first one in the basket gets the set price."
	assert shared in examples["111"]
	assert shared in examples["112"]
	assert shared not in examples["113"]
	# The slot is valued by its first good (4,00): 4,00 + 3,00 = 7,00 regular.
	assert any("One complete set: 8,00 € (regular 7,00 €)" in line for line in examples["111"])


def test_bundle_without_target_is_an_error(pd):
	doc = campaign(
		discount_type="Bundle",
		quantity=3,
		items=[{"item_code": "ITEM-1", "enabled": 1, "role": "Trigger Good"}],
	)
	issues = pd.collect_issues(doc, {"ITEM-1": barcodes("111")})
	assert any("Discounted row" in message for message in messages(issues, "error"))


def test_receipt_threshold_needs_a_money_step(pd):
	# Amount is the basket sum step: any positive value is valid (50 = "for every
	# 50 EUR of the basket"), but 0 divides by zero inside the till.
	zero = campaign(
		discount_type="Receipt Threshold",
		amount_cap=0,
		new_price=0.01,
		items=[{"item_code": "ITEM-1", "enabled": 1}],
	)
	issues = pd.collect_issues(zero, {"ITEM-1": barcodes("111")})
	assert any("must be greater than 0" in message for message in messages(issues, "error"))

	below_hundred = campaign(
		discount_type="Receipt Threshold",
		amount_cap=50,
		new_price=0.01,
		items=[{"item_code": "ITEM-1", "enabled": 1}],
	)
	assert messages(pd.collect_issues(below_hundred, {"ITEM-1": barcodes("111")}), "error") == []


def test_gift_step_may_be_a_small_money_amount(pd):
	doc = campaign(
		discount_type="Gift",
		amount_cap=30,
		quantity=1,
		items=[
			{"item_code": "LIST", "enabled": 1, "role": "Trigger Good"},
			{"item_code": "GIFT", "enabled": 1, "role": "Discounted Good"},
		],
	)
	issues = pd.collect_issues(doc, {"LIST": barcodes("111"), "GIFT": barcodes("222")})
	assert messages(issues, "error") == []

	rows = pd.build_rows(doc, {"LIST": barcodes("111"), "GIFT": barcodes("222")})
	assert {row["ProductCode"]: row["Amount"] for row in rows} == {"111": "30", "222": "30"}


def test_gift_without_a_step_is_an_error(pd):
	doc = campaign(
		discount_type="Gift",
		amount_cap=0,
		quantity=1,
		items=[
			{"item_code": "LIST", "enabled": 1, "role": "Trigger Good"},
			{"item_code": "GIFT", "enabled": 1, "role": "Discounted Good"},
		],
	)
	issues = pd.collect_issues(doc, {"LIST": barcodes("111"), "GIFT": barcodes("222")})
	assert any("greater than 0" in message for message in messages(issues, "error"))


def test_gift_takes_exactly_one_gift_row(pd):
	doc = campaign(
		discount_type="Gift",
		amount_cap=30,
		quantity=1,
		items=[
			{"item_code": "LIST", "enabled": 1, "role": "Trigger Good"},
			{"item_code": "GIFT-1", "enabled": 1, "role": "Discounted Good"},
			{"item_code": "GIFT-2", "enabled": 1, "role": "Discounted Good"},
		],
	)
	issues = pd.collect_issues(
		doc,
		{"LIST": barcodes("111"), "GIFT-1": barcodes("222"), "GIFT-2": barcodes("333")},
	)
	assert any("exactly one Discounted row" in message for message in messages(issues, "error"))


def test_gift_with_the_default_amount_never_fires(pd):
	doc = campaign(
		discount_type="Gift",
		amount_cap=9999,
		quantity=1,
		items=[
			{"item_code": "LIST", "enabled": 1, "role": "Trigger Good"},
			{"item_code": "GIFT", "enabled": 1, "role": "Discounted Good"},
		],
	)
	issues = pd.collect_issues(doc, {"LIST": barcodes("111"), "GIFT": barcodes("222")})

	assert messages(issues, "error") == []
	assert any("never fire" in message for message in messages(issues, "warning"))


def test_gift_cannot_share_one_row_with_its_trigger(pd):
	doc = campaign(
		discount_type="Gift",
		amount_cap=30,
		quantity=1,
		items=[{"item_code": "SAME", "enabled": 1, "role": "Trigger & Discount"}],
	)
	issues = pd.collect_issues(doc, {"SAME": barcodes("111")})
	assert any("fewer than two rows" in message for message in messages(issues, "error"))


# --------------------------------------------------------------------------- exporter


def add_campaign(db, name, **overrides):
	values = {
		"name": name,
		"campaign_id": "20261204120000001",
		"promotion_name": name,
		"discount_type": "New Price",
		"store_code": "",
		"pos_type": "All",
		"card_required": 0,
		"date_from": WINDOW_START.isoformat(),
		"date_to": WINDOW_END.isoformat(),
		"weekdays": "1234567",
		"quantity": 1,
		"new_price": 4.99,
		"discount_percent": 0,
		"amount_cap": 9999,
		"sent_barcodes": None,
		"creation": "2026-12-04 10:00:00",
		"enabled": 1,
	}
	values.update(overrides)
	db.insert("tabRASO Product Discount", **values)


def add_item(db, parent, idx, item_code, **overrides):
	values = {
		"parent": parent,
		"idx": idx,
		"enabled": 1,
		"item_code": item_code,
		"uom": None,
		"role": None,
		"set_group": None,
		"quantity_override": None,
	}
	values.update(overrides)
	db.insert("tabRASO Product Discount Item", **values)


def add_barcode(db, item_code, barcode, uom="Nos"):
	db.insert("tabItem Barcode", parent=item_code, barcode=barcode, uom=uom)


def test_large_amounts_stay_plain_decimals(pd):
	doc = campaign(amount_cap=1234567.89, new_price=12345.67, items=[{"item_code": "ITEM-1", "enabled": 1}])
	row = pd.build_rows(doc, {"ITEM-1": barcodes("111")})[0]

	assert row["Amount"] == "1234567.89"
	assert row["Price"] == "12345.67"
	assert "e" not in row["Amount"] and "e" not in row["Price"]


def test_exporter_builds_one_packet_with_full_sync_zero(exporter_module):
	db, module = exporter_module
	add_campaign(db, "RPD-00001", campaign_id="20261204120000001")
	add_item(db, "RPD-00001", 1, "ITEM-1")
	add_item(db, "RPD-00001", 2, "ITEM-2", enabled=0)
	add_barcode(db, "ITEM-1", "111")
	add_barcode(db, "ITEM-2", "222")

	root = module.product_discounts()

	assert root.tag == "DiscountsSync"
	assert root.get("FullSync") == "0"

	rows = root.findall("Discounts")
	assert len(rows) == 2
	assert [row.findtext("ProductCode") for row in rows] == ["111", "222"]
	assert [row.findtext("Enabled") for row in rows] == ["1", "0"]
	assert all(row.findtext("Type") == "5" for row in rows)
	assert rows[0].findtext("Amount") == "9999"
	assert rows[0].findtext("StartsAt") == f"{WINDOW_START}T00:00:00"
	assert rows[0].findtext("RecDate") == "2026-12-04T10:00:00"
	# One campaign, shared AID, one ID per row: the till keys on neither.
	assert {row.findtext("AID") for row in rows} == {"20261204120000001"}
	assert len({row.findtext("ID") for row in rows}) == 2
	assert all(row.findtext("ID").isdigit() for row in rows)


def test_exporter_filters_by_docnames(exporter_module):
	db, module = exporter_module
	add_item(db, "RPD-00001", 1, "ITEM-1")
	add_campaign(db, "RPD-00002", campaign_id="20261204120000002")
	add_item(db, "RPD-00002", 1, "ITEM-2")
	add_barcode(db, "ITEM-1", "111")
	add_barcode(db, "ITEM-2", "222")

	root = module.product_discounts(docnames=["RPD-00002"])

	assert [row.findtext("ProductCode") for row in root.findall("Discounts")] == ["222"]


def test_exporter_switches_off_a_barcode_that_vanished(exporter_module):
	db, module = exporter_module
	add_campaign(db, "RPD-00001", sent_barcodes="111|1\n222|1")
	add_item(db, "RPD-00001", 1, "ITEM-1")
	add_barcode(db, "ITEM-1", "111")

	root = module.product_discounts()

	sent = {(row.findtext("ProductCode"), row.findtext("Enabled")) for row in root.findall("Discounts")}
	assert sent == {("111", "1"), ("222", "0")}


def test_exporter_drops_a_broken_campaign_instead_of_failing(exporter_module):
	db, module = exporter_module
	add_campaign(db, "RPD-00001", date_to=None)
	add_item(db, "RPD-00001", 1, "ITEM-1")
	add_barcode(db, "ITEM-1", "111")
	add_campaign(db, "RPD-00002")
	add_item(db, "RPD-00002", 1, "ITEM-2")
	add_barcode(db, "ITEM-2", "222")

	root = module.product_discounts()

	assert [row.findtext("ProductCode") for row in root.findall("Discounts")] == ["222"]
