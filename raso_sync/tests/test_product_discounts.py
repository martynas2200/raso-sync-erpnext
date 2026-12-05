from __future__ import annotations

import importlib
import re
import sqlite3
import sys
from datetime import datetime
from types import SimpleNamespace

import pytest

PARAM_RE = re.compile(r"%\((\w+)\)s")

SCHEMA = """
CREATE TABLE "tabRASO Product Discount" (
	name TEXT PRIMARY KEY,
	campaign_id TEXT,
	campaign_name TEXT,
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
	for name in ("raso_sync.utils.product_discounts", "raso_sync.data_exports", "raso_sync.utils.raso_ids"):
		sys.modules.pop(name, None)
	return importlib.import_module("raso_sync.utils.product_discounts")


def test_next_campaign_id_is_a_millisecond_timestamp(pd, fake_frappe):
	fake_frappe.db = SimpleNamespace(exists=lambda *args, **kwargs: False)
	assert pd.next_campaign_id(datetime(2026, 11, 24, 9, 5, 7, 42000)) == "20261124090507042"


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
		"campaign_name": "Nuolaida",
		"discount_type": "New Price",
		"enabled": 1,
		"store_code": "",
		"pos_type": "All",
		"card_required": 0,
		"card_type": None,
		"card_group": "",
		"date_from": "2026-12-05",
		"date_to": "2026-12-12",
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
	assert row["StartsAt"] == "2026-12-05T00:00:00"
	assert row["EndsAt"] == "2026-12-12T23:59:59"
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
	assert row["StartsAt"] == "2026-12-05T18:00:00"
	assert row["EndsAt"] == "2026-12-12T22:00:00"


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


def test_item_identity_covers_the_columns_the_form_locks(pd):
	row = {"item_code": " ITEM-1 ", "uom": " Nos ", "role": " Trigger & Discount ", "set_group": "2"}
	assert pd.item_identity(row) == ("ITEM-1", "Nos", "Trigger & Discount", 2)


def test_till_identity_uses_the_six_merge_columns(pd):
	row = {
		"StoreCode": " S1 ",
		"ProductCode": " 000123 ",
		"Quantity": "1.0",
		"CardRequired": "1",
		"StartsAt": "2026-12-05T00:00:00",
		"EndsAt": "2026-12-12T23:59:59",
		"Type": "5",
	}
	assert pd.till_identity(row) == (
		"S1",
		"000123",
		"1",
		1,
		"2026-12-05T00:00:00",
		"2026-12-12T23:59:59",
	)


def test_type_8_rows_are_left_out_of_till_identities(pd):
	product = {
		"Type": "5",
		"StoreCode": "",
		"ProductCode": "111",
		"Quantity": "1",
		"CardRequired": 0,
		"StartsAt": "a",
		"EndsAt": "b",
	}
	ad = {
		"Type": "8",
		"StoreCode": "",
		"ProductCode": "campaign-id",
		"Quantity": "0",
		"CardRequired": 0,
		"StartsAt": "a",
		"EndsAt": "b",
	}
	assert pd.till_identities([product, ad]) == {("", "111", "1", 0, "a", "b")}


def test_changed_units_per_set_changes_the_row_quantity(pd):
	# Units per Set is sent as Quantity, one of the six merge-key columns.
	before = campaign(
		discount_type="Product Set", items=[{"item_code": "ITEM-1", "set_group": 1, "quantity_override": 2}]
	)
	after = campaign(
		discount_type="Product Set", items=[{"item_code": "ITEM-1", "set_group": 1, "quantity_override": 3}]
	)
	assert pd.changed_row_quantities(before, after) == ["ITEM-1"]


def test_unchanged_units_per_set_is_not_a_quantity_change(pd):
	rows = [{"item_code": "ITEM-1", "set_group": 1, "quantity_override": "2.0"}]
	before = campaign(discount_type="Product Set", items=rows)
	after = campaign(discount_type="Product Set", items=[dict(rows[0])])
	assert pd.changed_row_quantities(before, after) == []


def test_clearing_units_per_set_uses_one_unit(pd):
	# The campaign Quantity is hidden for Product Set, so a blank Units per Set means
	# 1 - it must not fall back to a stale campaign value.
	before = campaign(
		discount_type="Product Set",
		quantity=2,
		items=[{"item_code": "ITEM-1", "set_group": 1, "quantity_override": 4}],
	)
	after = campaign(discount_type="Product Set", quantity=2, items=[{"item_code": "ITEM-1", "set_group": 1}])
	assert pd.changed_row_quantities(before, after) == ["ITEM-1"]


def test_product_set_ignores_the_campaign_quantity(pd):
	doc = campaign(
		discount_type="Product Set",
		quantity=9,
		new_price=5,
		items=[{"item_code": "ITEM-1", "enabled": 1, "set_group": 1}],
	)
	row = pd.build_rows(doc, {"ITEM-1": barcodes("111")})[0]
	assert row["Quantity"] == "1"


def test_product_set_ignores_a_zero_campaign_quantity(pd):
	doc = campaign(
		discount_type="Product Set",
		quantity=0,
		new_price=5,
		items=[{"item_code": "ITEM-1", "enabled": 1, "set_group": 1, "quantity_override": 1}],
	)
	assert messages(pd.collect_issues(doc, {"ITEM-1": barcodes("111")}), "error") == []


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


def test_tombstones_do_not_touch_the_rows_they_are_given(pd):
	doc = campaign(items=[{"item_code": "ITEM-1", "enabled": 1}], sent_barcodes="111|1\n222|1")
	rows = pd.build_rows(doc, {"ITEM-1": barcodes("111")})

	wire = pd.with_tombstones(doc, rows)

	assert len(wire) == 2
	assert wire[0] is not rows[0]
	wire[0]["ProductCode"] = "changed"
	assert rows[0]["ProductCode"] == "111"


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


def test_gift_preview_states_the_trigger_condition(pd):
	# A Gift needs a trigger good and the receipt sum; the preview must say so.
	doc = campaign(
		discount_type="Gift",
		amount_cap=30,
		quantity=1,
		items=[
			{"item_code": "LIST", "enabled": 1, "role": "Trigger Good"},
			{"item_code": "GIFT", "enabled": 1, "role": "Discounted Good"},
		],
	)
	rows = pd.build_rows(doc, {"LIST": barcodes("111"), "GIFT": barcodes("222")})
	examples = pd.build_examples(doc, rows, {"111": 5, "222": 1})

	lines = [line for example in examples for line in example["lines"]]
	assert "If a Trigger Good is present and the receipt reaches 30,00 €, then 1 gift unit(s)" in lines


def test_bundle_preview_states_the_trigger_condition(pd):
	doc = campaign(
		discount_type="Bundle",
		quantity=3,
		new_price=4.99,
		items=[
			{"item_code": "TRIGGER", "enabled": 1, "role": "Trigger Good"},
			{"item_code": "TARGET", "enabled": 1, "role": "Discounted Good"},
		],
	)
	rows = pd.build_rows(doc, {"TRIGGER": barcodes("111"), "TARGET": barcodes("222")})
	examples = pd.build_examples(doc, rows, {"111": 5, "222": 6})

	lines = [line for example in examples for line in example["lines"]]
	assert (
		"If 3 trigger unit(s) in total (any Trigger Good) are present,"
		" then 1 unit at 4,99 € (regular 6,00 €)"
	) in lines
	assert "Counts towards the bundle: 3 trigger unit(s) in total (any Trigger Good)" in lines


def test_product_set_preview_explains_units_and_allocation(pd):
	doc = campaign(
		discount_type="Product Set",
		new_price=5.0,
		quantity=1,
		items=[
			{"item_code": "COFFEE", "enabled": 1, "set_group": 1, "quantity_override": 1},
			{"item_code": "MILK", "enabled": 1, "set_group": 2, "quantity_override": 1},
		],
	)
	rows = pd.build_rows(doc, {"COFFEE": barcodes("2001"), "MILK": barcodes("2002")})
	examples = pd.build_examples(doc, rows, {"2001": 4.0, "2002": 3.0})
	by_product = {example["product"]: example["lines"] for example in examples}

	assert by_product["2001"] == [
		"Set slot: 1",
		"Units per set: 1",
		"This good: 1 × 4,00 € = 4,00 € regular",  # noqa: RUF001
		"Share of the 5,00 € set price: 2,86 €",
		"One complete set: 5,00 € instead of 7,00 €",
		"Extra units above complete sets stay at the regular price.",
	]
	assert by_product["2002"][0] == "Set slot: 2"
	assert "This good: 1 × 3,00 € = 3,00 € regular" in by_product["2002"]  # noqa: RUF001
	assert "Share of the 5,00 € set price: 2,14 €" in by_product["2002"]


def test_product_set_preview_follows_units_per_set(pd):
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
	examples = pd.build_examples(doc, rows, {"2001": 4.0, "2002": 3.0})
	lines = {example["product"]: example["lines"] for example in examples}["2001"]

	assert lines[0] == "Set slot: 1"
	assert "Units per set: 2" in lines
	assert "This good: 2 × 4,00 € = 8,00 € regular" in lines  # noqa: RUF001
	assert "Share of the 5,00 € set price: 3,64 €" in lines
	assert "One complete set: 5,00 € instead of 11,00 €" in lines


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


def test_campaign_name_is_required(pd):
	doc = campaign(campaign_name="  ", items=[{"item_code": "ITEM-1", "enabled": 1}])

	assert "Campaign Name is required." in messages(
		pd.collect_issues(doc, {"ITEM-1": barcodes("111")}), "error"
	)


def test_campaign_name_and_store_code_must_fit_their_columns(pd):
	items = [{"item_code": "ITEM-1", "enabled": 1}]
	every_barcode = {"ITEM-1": barcodes("111")}

	long_name = campaign(campaign_name="X" * 257, items=items)
	assert any(
		"Campaign Name must be at most" in message
		for message in messages(pd.collect_issues(long_name, every_barcode), "error")
	)

	long_store = campaign(store_code="S" * 21, items=items)
	assert any(
		"Store Code must be at most" in message
		for message in messages(pd.collect_issues(long_store, every_barcode), "error")
	)

	fits = campaign(campaign_name="X" * 256, store_code="S" * 20, items=items)
	assert messages(pd.collect_issues(fits, every_barcode), "error") == []


def test_campaign_name_is_measured_after_stripping(pd):
	items = [{"item_code": "ITEM-1", "enabled": 1}]
	doc = campaign(campaign_name="X" * 256 + "\u200b", items=items)

	assert messages(pd.collect_issues(doc, {"ITEM-1": barcodes("111")}), "error") == []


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
	items = [{"item_code": "ITEM-1", "enabled": 1, "set_group": 1, "quantity_override": 1}]

	percent_only = campaign(
		discount_type="Product Set", quantity=1, new_price=0, discount_percent=10, items=items
	)
	assert any(
		"total set price" in message
		for message in messages(pd.collect_issues(percent_only, {"ITEM-1": barcodes("111")}), "error")
	)

	# A leftover percentage from a previous type is ignored, not rejected.
	leftover = campaign(
		discount_type="Product Set", quantity=1, new_price=5, discount_percent=10, items=items
	)
	assert messages(pd.collect_issues(leftover, {"ITEM-1": barcodes("111")}), "error") == []


def test_product_set_rows_need_a_set_slot(pd):
	doc = campaign(
		discount_type="Product Set",
		new_price=5,
		items=[{"item_code": "ITEM-1", "enabled": 1, "set_group": 0, "quantity_override": 1}],
	)
	issues = pd.collect_issues(doc, {"ITEM-1": barcodes("111")})
	assert any("Set Slot" in message for message in messages(issues, "error"))


def test_product_set_slots_cannot_be_shared(pd):
	# Two different goods in one slot are counted as one component and only one of
	# their prices splits the set price, so the till cannot express them.
	doc = campaign(
		discount_type="Product Set",
		new_price=6,
		items=[
			{"item_code": "COFFEE", "enabled": 1, "set_group": 1, "quantity_override": 1},
			{"item_code": "MILK", "enabled": 1, "set_group": 1, "quantity_override": 1},
			{"item_code": "SUGAR", "enabled": 1, "set_group": 3, "quantity_override": 1},
		],
	)
	issues = pd.collect_issues(
		doc,
		{"COFFEE": barcodes("111"), "MILK": barcodes("222"), "SUGAR": barcodes("333")},
	)
	assert any("Set Slot 1 is used by more than one row" in message for message in messages(issues, "error"))


def test_bundle_without_target_is_an_error(pd):
	doc = campaign(
		discount_type="Bundle",
		quantity=3,
		items=[{"item_code": "ITEM-1", "enabled": 1, "role": "Trigger Good"}],
	)
	issues = pd.collect_issues(doc, {"ITEM-1": barcodes("111")})
	assert any("Discounted row" in message for message in messages(issues, "error"))


def test_receipt_threshold_accepts_a_money_step_below_100(pd):
	# Amount is the basket sum step, not a quantity cap: 50 means "for every 50 EUR".
	doc = campaign(
		discount_type="Receipt Threshold",
		amount_cap=50,
		new_price=0.01,
		items=[{"item_code": "ITEM-1", "enabled": 1}],
	)
	issues = pd.collect_issues(doc, {"ITEM-1": barcodes("111")})
	assert messages(issues, "error") == []

	row = pd.build_rows(doc, {"ITEM-1": barcodes("111")})[0]
	assert row["Type"] == "50"
	assert row["Amount"] == "50"


def test_receipt_threshold_needs_a_positive_step(pd):
	# 0 divides by zero inside the till and an omitted value becomes 99999 during the
	# import - both silently discount nothing, so neither may be saved.
	for amount in (0, None):
		doc = campaign(
			discount_type="Receipt Threshold",
			amount_cap=amount,
			new_price=0.01,
			items=[{"item_code": "ITEM-1", "enabled": 1}],
		)
		issues = pd.collect_issues(doc, {"ITEM-1": barcodes("111")})
		assert any("greater than 0" in message for message in messages(issues, "error"))


def test_receipt_threshold_warns_about_the_no_limit_default(pd):
	doc = campaign(
		discount_type="Receipt Threshold",
		amount_cap=9999,
		new_price=0.01,
		items=[{"item_code": "ITEM-1", "enabled": 1}],
	)
	issues = pd.collect_issues(doc, {"ITEM-1": barcodes("111")})
	assert any("never fire" in message for message in messages(issues, "warning"))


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


@pytest.mark.parametrize("amount", [0, None])
def test_gift_without_a_step_is_an_error(pd, amount):
	doc = campaign(
		discount_type="Gift",
		amount_cap=amount,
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


def test_gift_same_good_row_triggers_itself(pd):
	# "Buy 3, get 1 of the same good": one row, both roles.
	doc = campaign(
		discount_type="Gift",
		amount_cap=30,
		quantity=1,
		items=[{"item_code": "SAME", "enabled": 1, "role": "Trigger & Discount"}],
	)
	assert messages(pd.collect_issues(doc, {"SAME": barcodes("111")}), "error") == []


# --------------------------------------------------------------------------- exporter


def add_campaign(db, name, **overrides):
	values = {
		"name": name,
		"campaign_id": "20261204120000001",
		"campaign_name": name,
		"discount_type": "New Price",
		"store_code": "",
		"pos_type": "All",
		"card_required": 0,
		"date_from": "2026-12-05",
		"date_to": "2026-12-12",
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
	assert rows[0].findtext("StartsAt") == "2026-12-05T00:00:00"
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
