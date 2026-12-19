from __future__ import annotations

import importlib
import re
import sqlite3
import sys
from datetime import date, datetime, time, timedelta
from types import SimpleNamespace

import pytest

PARAM_RE = re.compile(r"%\((\w+)\)s")

# Rules created by this app always use IDs above this value.
MIN_RASO_ID = 20200101000000000

SCHEMA = """
CREATE TABLE "tabRASO Group Discount" (
	name TEXT PRIMARY KEY,
	promotion_name TEXT,
	discount_type TEXT,
	discount_percent REAL,
	store_code TEXT,
	pos_type TEXT,
	card_required INTEGER DEFAULT 0,
	enabled INTEGER DEFAULT 1,
	creation TEXT,
	modified TEXT,
	item_group TEXT
);
CREATE TABLE "tabRASO Group Discount Schedule" (
	parent TEXT,
	idx INTEGER,
	raso_id TEXT,
	enabled INTEGER DEFAULT 1,
	schedule_mode TEXT,
	mon INTEGER DEFAULT 0,
	tue INTEGER DEFAULT 0,
	wed INTEGER DEFAULT 0,
	thu INTEGER DEFAULT 0,
	fri INTEGER DEFAULT 0,
	sat INTEGER DEFAULT 0,
	sun INTEGER DEFAULT 0,
	time_from TEXT,
	time_to TEXT,
	date_from TEXT,
	date_to TEXT
);
CREATE TABLE "tabItem Group" (name TEXT PRIMARY KEY, raso_id TEXT, lft INTEGER, rgt INTEGER);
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
			if isinstance(value, datetime):
				value = value.strftime("%Y-%m-%d %H:%M:%S")
			elif isinstance(value, date):
				value = value.isoformat()
			args.append(value)
			return "?"

		translated = PARAM_RE.sub(bind, query)
		rows = [dict(row) for row in self.conn.execute(translated, args).fetchall()]
		# pymysql hands back datetime objects for DATETIME columns; mimic that here.
		for row in rows:
			for column in ("rule_creation",):
				if isinstance(row.get(column), str):
					row[column] = datetime.fromisoformat(row[column])
		return rows if as_dict else [tuple(row.values()) for row in rows]


ROOT_GROUP = {"name": "Sync Root", "lft": 1, "rgt": 100, "raso_id": "1"}


@pytest.fixture
def discount_module(fake_frappe):
	db = DiscountDb()
	fake_frappe.db = SimpleNamespace(
		sql=db.sql,
		get_single_value=lambda doctype, field: ROOT_GROUP["name"],
		get_value=lambda doctype, name, fields=None, as_dict=False: dict(ROOT_GROUP),
	)

	def throw(message, exc=None):
		raise fake_frappe.ValidationError(message)

	fake_frappe.throw = throw
	sys.modules.pop("raso_sync.data_exports", None)
	sys.modules.pop("raso_sync.data_exports.group_discounts", None)
	sys.modules.pop("raso_sync.raso_sync.doctype.raso_sync_settings.raso_sync_settings", None)
	return db, importlib.import_module("raso_sync.data_exports.group_discounts")


@pytest.fixture
def gdiscounts_utils(fake_frappe):
	return importlib.import_module("raso_sync.data_exports.group_discounts")


@pytest.fixture
def helpers(fake_frappe):
	return importlib.import_module("raso_sync.data_exports")


# --------------------------------------------------------------------------- helpers


def add_group(db, name, raso_id, lft=2, rgt=3):
	db.insert("tabItem Group", name=name, raso_id=raso_id, lft=lft, rgt=rgt)


def add_rule(db, name, item_group, **overrides):
	values = {
		"name": name,
		"promotion_name": name,
		"discount_type": "Group Discount",
		"discount_percent": 0,
		"store_code": "",
		"pos_type": "All",
		"card_required": 0,
		"enabled": 1,
		"creation": "2026-11-24 10:00:00",
		"modified": "2026-11-24 10:00:00",
		"item_group": item_group,
	}
	values.update(overrides)
	db.insert("tabRASO Group Discount", **values)


def add_schedule(db, parent, idx, **overrides):
	values = {
		"parent": parent,
		"idx": idx,
		"raso_id": f"20261124100000{idx:03d}",
		"enabled": 1,
		"schedule_mode": "Weekly",
		"mon": 0,
		"tue": 0,
		"wed": 0,
		"thu": 0,
		"fri": 0,
		"sat": 0,
		"sun": 0,
		"time_from": None,
		"time_to": None,
		"date_from": None,
		"date_to": None,
	}
	values.update(overrides)
	db.insert("tabRASO Group Discount Schedule", **values)


def rows_by_id(root):
	return {element.findtext("ID"): element for element in root.findall("GDiscounts")}


def weekday_flags(value="1"):
	"""Turn a compact weekday string into the seven column values."""
	flags = {"mon": 0, "tue": 0, "wed": 0, "thu": 0, "fri": 0, "sat": 0, "sun": 0}
	for char in value:
		flags[("mon", "tue", "wed", "thu", "fri", "sat", "sun")[int(char) - 1]] = 1
	return flags


# ----------------------------------------------------------------------------- tests


def test_prohibition_and_discount_rows_are_rendered(discount_module):
	db, mod = discount_module
	add_group(db, "Alkoholiniai", "365")
	add_group(db, "Saldumynai", "101")

	add_rule(
		db,
		"RGD-00001",
		"Alkoholiniai",
		promotion_name="Alkoholio draudimas",
		discount_type="Sale Prohibition",
	)
	add_schedule(
		db,
		"RGD-00001",
		1,
		**weekday_flags("123456"),
		time_from="18:00:00",
		time_to="23:59:59",
	)
	add_schedule(db, "RGD-00001", 2, **weekday_flags("7"))

	add_rule(db, "RGD-00002", "Saldumynai", discount_percent=10)
	add_schedule(
		db,
		"RGD-00002",
		1,
		raso_id="20261124100000003",
		**weekday_flags("1234567"),
		time_from="12:00:00",
		time_to="13:00:00",
	)

	root = mod.group_discounts(full_sync=1)
	assert root.tag == "GDiscountsSync"
	assert len(root.findall("GDiscounts")) == 3

	rows = rows_by_id(root)

	prohibition_evening = rows["20261124100000001"]
	assert prohibition_evening.findtext("ExtraInfo") == "365"
	assert prohibition_evening.findtext("SaleForbidden") == "1"
	assert prohibition_evening.findtext("Discount") == "0"
	assert prohibition_evening.findtext("DiscountForGroups") == "1"
	assert prohibition_evening.findtext("Weekdays") == "123456"
	assert prohibition_evening.findtext("BasedOnTime") == "1"
	assert prohibition_evening.findtext("StartsAt") == "2000-01-01T18:00:00"
	assert prohibition_evening.findtext("EndsAt") == "2099-12-31T23:59:59"
	assert prohibition_evening.findtext("SumFrom") == "0"
	assert prohibition_evening.findtext("SumTo") == "999999"
	assert prohibition_evening.findtext("Enabled") == "1"
	assert prohibition_evening.findtext("StoreCode") == ""
	assert prohibition_evening.findtext("Name") == "Alkoholio draudimas"
	assert prohibition_evening.findtext("RecDate") == "2026-11-24T10:00:00"

	# Whole-day weekly row: no dates at all, otherwise it would pin the rule to 2000-2099.
	prohibition_sunday = rows["20261124100000002"]
	assert prohibition_sunday.findtext("Weekdays") == "7"
	assert prohibition_sunday.findtext("BasedOnTime") == "0"
	assert prohibition_sunday.findtext("StartsAt") is None
	assert prohibition_sunday.findtext("EndsAt") is None

	discount_row = rows["20261124100000003"]
	assert discount_row.findtext("SaleForbidden") == "0"
	assert discount_row.findtext("Discount") == "10"
	assert discount_row.findtext("ExtraInfo") == "101"


def test_root_is_always_partial_even_when_full_sync_is_requested(discount_module):
	db, mod = discount_module
	add_group(db, "G1", "10")
	add_rule(db, "RGD-00001", "G1", discount_percent=5)
	add_schedule(db, "RGD-00001", 1, **weekday_flags("1234567"))

	assert mod.group_discounts(full_sync=1).get("FullSync") == "0"
	assert mod.group_discounts(full_sync=0, date_from="2026-01-01T00:00:00").get("FullSync") == "0"


def test_disabled_rule_still_travels_as_enabled_zero(discount_module):
	db, mod = discount_module
	add_group(db, "G1", "10")
	add_rule(db, "RGD-00001", "G1", discount_percent=5, enabled=0)
	add_schedule(db, "RGD-00001", 1, **weekday_flags("1234567"))

	root = mod.group_discounts(full_sync=1)
	rows = rows_by_id(root)
	assert len(rows) == 1
	assert next(iter(rows.values())).findtext("Enabled") == "0"


def test_disabled_schedule_row_is_enabled_zero(discount_module):
	db, mod = discount_module
	add_group(db, "G1", "10")
	add_rule(db, "RGD-00001", "G1", discount_percent=5)
	add_schedule(db, "RGD-00001", 1, **weekday_flags("1"))
	add_schedule(db, "RGD-00001", 2, enabled=0, **weekday_flags("2"))

	rows = rows_by_id(mod.group_discounts(full_sync=1))
	assert rows["20261124100000001"].findtext("Enabled") == "1"
	assert rows["20261124100000002"].findtext("Enabled") == "0"


def test_pos_type_is_omitted_for_all_and_mapped_otherwise(discount_module):
	db, mod = discount_module
	add_group(db, "G1", "10")
	add_group(db, "G2", "11")
	add_group(db, "G3", "12")
	add_rule(db, "RGD-00001", "G1", discount_percent=5, pos_type="All")
	add_rule(db, "RGD-00002", "G2", discount_percent=5, pos_type="POS only")
	add_rule(db, "RGD-00003", "G3", discount_percent=5, pos_type="Self-checkout only")
	for name, idx in (("RGD-00001", 1), ("RGD-00002", 2), ("RGD-00003", 3)):
		add_schedule(db, name, idx, raso_id=f"2026112410000000{idx}", **weekday_flags("1"))

	rows = list(mod.group_discounts(full_sync=1).findall("GDiscounts"))
	by_rule = {row.findtext("ExtraInfo"): row.findtext("PosType") for row in rows}
	assert by_rule["10"] is None
	assert by_rule["11"] == "0"
	assert by_rule["12"] == "1"


def test_period_schedule_sends_exact_bounds_and_all_weekdays(discount_module):
	db, mod = discount_module
	add_group(db, "G1", "10")
	add_rule(db, "RGD-00001", "G1", discount_type="Sale Prohibition")
	# Tuesday 2026-12-01 .. Thursday 2026-12-03
	add_schedule(
		db,
		"RGD-00001",
		1,
		schedule_mode="Period",
		date_from="2026-12-01",
		date_to="2026-12-03",
	)

	row = rows_by_id(mod.group_discounts(full_sync=1))["20261124100000001"]
	assert row.findtext("BasedOnTime") == "0"
	# The dates bound the row; Weekdays is only carried because it must not be empty.
	assert row.findtext("Weekdays") == "1234567"
	assert row.findtext("StartsAt") == "2026-12-01T00:00:00"
	assert row.findtext("EndsAt") == "2026-12-03T23:59:59"


def test_group_without_raso_id_is_skipped(discount_module):
	db, mod = discount_module
	add_group(db, "G1", None)
	add_rule(db, "RGD-00001", "G1", discount_percent=5)
	add_schedule(db, "RGD-00001", 1, **weekday_flags("1"))

	assert len(mod.group_discounts(full_sync=1).findall("GDiscounts")) == 0


def test_row_without_weekdays_is_skipped(discount_module):
	db, mod = discount_module
	add_group(db, "G1", "10")
	add_rule(db, "RGD-00001", "G1", discount_percent=5)
	add_schedule(db, "RGD-00001", 1)  # no weekday flags at all

	assert len(mod.group_discounts(full_sync=1).findall("GDiscounts")) == 0


def test_group_outside_the_configured_root_is_sent_disabled(discount_module):
	db, mod = discount_module
	add_group(db, "Outside", "11", lft=101, rgt=102)
	add_rule(db, "RGD-00001", "Outside", discount_percent=5)
	add_schedule(db, "RGD-00001", 1, **weekday_flags("1"))

	rows = rows_by_id(mod.group_discounts(full_sync=1))
	assert list(rows) == ["20261124100000001"]
	# The row keeps its key (ID, StoreCode, ExtraInfo) so RASO disables an existing
	# row instead of keeping an orphaned active one.
	assert rows["20261124100000001"].findtext("Enabled") == "0"
	assert rows["20261124100000001"].findtext("ExtraInfo") == "11"


def test_missing_root_setting_is_an_error(discount_module, fake_frappe):
	_db, mod = discount_module
	fake_frappe.db.get_single_value = lambda *args: None

	with pytest.raises(fake_frappe.ValidationError, match="Sync Root Item Group"):
		mod.group_discounts(full_sync=1)


def test_docnames_filter_limits_the_packet(discount_module):
	db, mod = discount_module
	add_group(db, "G1", "10")
	add_group(db, "G2", "11")
	add_rule(db, "RGD-00001", "G1", discount_percent=5)
	add_rule(db, "RGD-00002", "G2", discount_percent=5)
	add_schedule(db, "RGD-00001", 1, raso_id="20261124100000001", **weekday_flags("1"))
	add_schedule(db, "RGD-00002", 1, raso_id="20261124100000002", **weekday_flags("2"))

	rows = rows_by_id(mod.group_discounts(full_sync=0, docnames=["RGD-00002"]))
	assert list(rows) == ["20261124100000002"]


def test_ids_are_timestamp_shaped_and_unique(discount_module):
	db, mod = discount_module
	add_group(db, "G1", "10")
	add_rule(db, "RGD-00001", "G1", discount_percent=5)
	for idx in range(1, 4):
		add_schedule(db, "RGD-00001", idx, raso_id=f"2026112410000000{idx}", **weekday_flags("1"))

	ids = [row.findtext("ID") for row in mod.group_discounts(full_sync=1).findall("GDiscounts")]
	assert len(ids) == len(set(ids)) == 3
	assert all(len(value) == 17 and value.isdigit() for value in ids)
	assert all(int(value) > MIN_RASO_ID for value in ids)


def test_element_order_matches_the_contract(discount_module):
	db, mod = discount_module
	add_group(db, "G1", "10")
	add_rule(db, "RGD-00001", "G1", discount_percent=5)
	add_schedule(
		db,
		"RGD-00001",
		1,
		**weekday_flags("12345"),
		time_from="08:00:00",
		time_to="09:00:00",
	)

	row = mod.group_discounts(full_sync=1).find("GDiscounts")
	assert [child.tag for child in row] == [
		"ID",
		"StoreCode",
		"ExtraInfo",
		"SumFrom",
		"SumTo",
		"Name",
		"Discount",
		"DiscountForGroups",
		"BasedOnTime",
		"SaleForbidden",
		"CardRequired",
		"Weekdays",
		"StartsAt",
		"EndsAt",
		"Enabled",
		"RecDate",
	]


# ------------------------------------------------------------------- pure helpers


def test_schedule_window_never_emits_a_time_only_datetime(gdiscounts_utils):
	weekly_window = {
		"schedule_mode": "Weekly",
		"time_from": "10:00:00",
		"time_to": "20:00:00",
	}
	assert gdiscounts_utils.schedule_window(weekly_window) == (
		1,
		"2000-01-01T10:00:00",
		"2099-12-31T20:00:00",
	)

	whole_day = {"schedule_mode": "Weekly"}
	assert gdiscounts_utils.schedule_window(whole_day) == (0, None, None)


def test_schedule_window_accepts_frappe_time_values(gdiscounts_utils):
	# frappe.db.sql hands back datetime.time; a Document may hold timedelta.
	row = {
		"schedule_mode": "Weekly",
		"time_from": time(8, 30),
		"time_to": timedelta(hours=17, minutes=45),
	}
	assert gdiscounts_utils.schedule_window(row) == (
		1,
		"2000-01-01T08:30:00",
		"2099-12-31T17:45:00",
	)


def test_schedule_window_treats_midnight_as_a_real_value(gdiscounts_utils):
	# A TIME column comes back as timedelta, and timedelta(0) is falsy: reading it as
	# "no time" would turn a 00:00-09:59 window into an all-day rule.
	row = {
		"schedule_mode": "Weekly",
		"time_from": timedelta(0),
		"time_to": timedelta(seconds=35999),
	}
	assert gdiscounts_utils.schedule_window(row) == (
		1,
		"2000-01-01T00:00:00",
		"2099-12-31T09:59:59",
	)


def test_format_decimal_is_invariant_and_compact(helpers):
	assert helpers.format_decimal(10) == "10"
	assert helpers.format_decimal("7.50") == "7.5"
	assert helpers.format_decimal(None) == "0"
	assert helpers.format_decimal(0.125) == "0.125"


def test_format_decimal_never_uses_exponent_notation(helpers):
	# The KVITAS XSD only accepts a plain xs:decimal; %g would emit 1.23457e+06
	# and keep only six significant digits (12345.67 -> 12345.7).
	assert helpers.format_decimal(1234567.89) == "1234567.89"
	assert helpers.format_decimal(12345.67) == "12345.67"
	assert helpers.format_decimal(0.000001) == "0.000001"
	assert helpers.format_decimal("12000000") == "12000000"
	assert "e" not in helpers.format_decimal(10**12)


def test_format_decimal_rounds_to_the_column_scale(helpers):
	assert helpers.format_decimal(4.9950004) == "4.995"
	assert helpers.format_decimal("1234567.1234567") == "1234567.123457"
	assert helpers.format_decimal(float("nan")) == "0"
	assert helpers.format_decimal(float("inf")) == "0"
