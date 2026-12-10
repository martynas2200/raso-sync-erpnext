"""Which promotions reach an item, and which one runs now - without a site.

The statuses are the till's own reading of a window, so they are pinned down here;
the row shape is what the Item form, the Item Price form and the purchase invoice
price preview all read.
"""

import datetime
import importlib
import sys
import types

import pytest

MODULE_PATH = "raso_sync.api.promotions"

# A Tuesday, so the weekday tests read as a schedule's own "mon".."sun" flags.
TUESDAY = datetime.datetime(2026, 12, 8, 12, 0)

CAMPAIGN = {
	"name": "RPD-1",
	"promotion_name": "Coffee week",
	"discount_type": "New Price",
	"enabled": 1,
	"date_from": "2026-12-01",
	"date_to": "2026-12-31",
	"time_from": None,
	"time_to": None,
	"weekdays": "1234567",
	"new_price": 2.99,
	"discount_percent": None,
	"card_required": 0,
	"store_code": None,
}

ITEM_ROW = {"parent": "RPD-1", "item_code": "COFFEE", "uom": None, "role": None, "enabled": 1}

RULE = {
	"name": "RGD-1",
	"promotion_name": "Cheese week",
	"discount_type": "Group Discount",
	"enabled": 1,
	"item_group": "Dairy",
	"discount_percent": 15,
	"card_required": 0,
	"store_code": None,
}

PERIOD = {
	"parent": "RGD-1",
	"enabled": 1,
	"schedule_mode": "Period",
	"date_from": "2026-12-01",
	"date_to": "2026-12-31",
	"time_from": None,
	"time_to": None,
}

WEEKLY = {
	"parent": "RGD-1",
	"enabled": 1,
	"schedule_mode": "Weekly",
	"mon": 1,
	"tue": 1,
	"wed": 1,
	"thu": 1,
	"fri": 1,
	"sat": 0,
	"sun": 0,
	"time_from": None,
	"time_to": None,
}


@pytest.fixture
def module(fake_frappe):
	nestedset = types.ModuleType("frappe.utils.nestedset")
	nestedset.get_ancestors_of = lambda doctype, name: []
	fake_frappe.utils.nestedset = nestedset

	# ``good_prices`` holds the base-price query and caches ``frappe`` too.
	for name in (MODULE_PATH, "raso_sync.data_exports", "raso_sync.data_exports.good_prices"):
		sys.modules.pop(name, None)
	sys.modules["frappe.utils.nestedset"] = nestedset

	fake_frappe.PermissionError = type("PermissionError", (Exception,), {})
	fake_frappe.has_permission = lambda *args, **kwargs: True
	return importlib.import_module(MODULE_PATH)


def campaign(**overrides):
	return {**CAMPAIGN, **overrides}


def item_row(**overrides):
	return {**ITEM_ROW, **overrides}


@pytest.mark.parametrize(
	"overrides, rows, expected",
	[
		({}, [item_row()], "running"),
		({"enabled": 0}, [item_row()], "off"),
		# The campaign is on for other items, but its row for this one is switched off.
		({}, [item_row(enabled=0)], "off"),
		({"date_from": "2027-01-01", "date_to": "2027-01-31"}, [item_row()], "scheduled"),
		({"date_from": "2026-11-01", "date_to": "2026-11-30"}, [item_row()], "ended"),
		({"weekdays": "135"}, [item_row()], "outside"),
		({"time_from": "08:00:00", "time_to": "10:00:00"}, [item_row()], "outside"),
		({"time_from": "08:00:00", "time_to": "18:00:00"}, [item_row()], "running"),
	],
)
def test_product_status(module, overrides, rows, expected):
	assert module.product_status(campaign(**overrides), rows, TUESDAY) == expected


@pytest.mark.parametrize(
	"schedule, expected",
	[
		(PERIOD, "running"),
		({**PERIOD, "date_from": "2027-01-01", "date_to": "2027-01-31"}, "scheduled"),
		({**PERIOD, "date_from": "2026-11-01", "date_to": "2026-11-30"}, "ended"),
		# Tuesday is a weekly day here; Sunday is not.
		(WEEKLY, "running"),
		(
			{**WEEKLY, "mon": 0, "tue": 0, "wed": 0, "thu": 0, "fri": 0, "sun": 1},
			"outside",
		),
		({**WEEKLY, "time_from": "18:00:00", "time_to": "20:00:00"}, "outside"),
		({**WEEKLY, "enabled": 0}, "off"),
	],
)
def test_group_status(module, schedule, expected):
	status, _shown = module.group_status(RULE, [schedule], TUESDAY)

	assert status == expected


def test_a_rule_shows_the_schedule_that_matters_most(module):
	ended = {**PERIOD, "date_from": "2026-11-01", "date_to": "2026-11-30"}
	running = {**PERIOD, "date_from": "2026-12-01", "date_to": "2026-12-31"}

	status, shown = module.group_status(RULE, [ended, running], TUESDAY)

	assert status == "running"
	assert shown["date_from"] == "2026-12-01"


def test_a_campaign_is_one_flat_row(module, fake_frappe):
	fake_frappe.get_all = _get_all(
		child_rows=[item_row(uom="Box"), item_row(uom="Box", role="Trigger Good")],
		campaigns=[campaign()],
		items=[],
	)

	promotions = module.promotions_for_items(["COFFEE"], TUESDAY)["COFFEE"]

	assert len(promotions) == 1
	assert promotions[0]["doctype"] == "RASO Product Discount"
	assert promotions[0]["status"] == "running"
	# One shared value survives the flattening; nothing nested travels with the row.
	assert promotions[0]["uom"] == "Box"
	assert promotions[0]["role"] == "Trigger Good"
	assert "item_rows" not in promotions[0]
	assert "applies_now" not in promotions[0]


def test_two_different_uoms_become_no_answer(module, fake_frappe):
	fake_frappe.get_all = _get_all(
		child_rows=[item_row(uom="Nos"), item_row(uom="Box")],
		campaigns=[campaign()],
		items=[],
	)

	promotion = module.promotions_for_items(["COFFEE"], TUESDAY)["COFFEE"][0]

	assert promotion["uom"] is None


def test_a_row_switched_off_for_the_item_does_not_apply(module, fake_frappe):
	fake_frappe.get_all = _get_all(
		child_rows=[item_row(), item_row(item_code="TEA", enabled=0)],
		campaigns=[campaign()],
		items=[],
	)

	by_item = module.promotions_for_items(["COFFEE", "TEA"], TUESDAY)

	assert by_item["COFFEE"][0]["status"] == "running"
	assert by_item["TEA"][0]["status"] == "off"


def test_a_group_rule_reaches_the_groups_below_it(module, fake_frappe, monkeypatch):
	# The rule is on "Dairy"; the item sits in "Milk", which is below it.
	monkeypatch.setattr(
		module,
		"get_ancestors_of",
		lambda doctype, name: ["Dairy", "All Item Groups"] if name == "Milk" else ["All Item Groups"],
	)
	fake_frappe.get_all = _get_all(
		child_rows=[],
		campaigns=[],
		items=[{"name": "MILK", "item_group": "Milk"}, {"name": "BREAD", "item_group": "Bakery"}],
		rules=[RULE],
		schedules=[PERIOD],
	)

	by_item = module.promotions_for_items(["MILK", "BREAD"], TUESDAY)

	assert [row["name"] for row in by_item["MILK"]] == ["RGD-1"]
	assert by_item["MILK"][0]["discount_percent"] == 15
	assert by_item["MILK"][0]["status"] == "running"
	assert by_item["BREAD"] == []


def test_prohibitions_are_not_promotions(module, fake_frappe, monkeypatch):
	monkeypatch.setattr(module, "get_ancestors_of", lambda doctype, name: [])
	prohibition = {**RULE, "name": "RGD-9", "discount_type": "Sale Prohibition"}
	fake_frappe.get_all = _get_all(
		child_rows=[],
		campaigns=[],
		items=[{"name": "MILK", "item_group": "Dairy"}],
		rules=[prohibition],
		schedules=[PERIOD],
	)

	assert module.promotions_for_items(["MILK"], TUESDAY)["MILK"] == []


def test_the_list_puts_what_runs_now_first(module, fake_frappe):
	fake_frappe.get_all = _get_all(
		child_rows=[item_row(), item_row(parent="RPD-2")],
		campaigns=[
			campaign(name="RPD-2", date_from="2027-01-01", date_to="2027-01-31"),
			campaign(name="RPD-1"),
		],
		items=[],
	)

	promotions = module.promotions_for_items(["COFFEE"], TUESDAY)["COFFEE"]

	assert [row["name"] for row in promotions] == ["RPD-1", "RPD-2"]


def test_an_item_without_promotions_gets_an_empty_list(module, fake_frappe):
	fake_frappe.get_all = _get_all(child_rows=[], campaigns=[], items=[])

	assert module.promotions_for_items(["COFFEE"], TUESDAY) == {"COFFEE": []}


def test_items_are_cleaned_and_deduplicated_before_the_query(module, fake_frappe):
	seen = {}

	def get_all(doctype, filters=None, **kwargs):
		seen.setdefault(doctype, []).append(filters)
		return []

	fake_frappe.get_all = get_all

	module.promotions_for_items(["COFFEE", " COFFEE ", "", None], TUESDAY)

	assert seen["RASO Product Discount Item"][0]["item_code"] == ("in", ["COFFEE"])
	assert seen["Item"][0]["name"] == ("in", ["COFFEE"])


def test_no_permission_leaves_the_callers_view_unchanged(module, fake_frappe):
	# The price preview must still work for a user who may read neither doctype, so
	# it asks for an empty mapping instead of an exception.
	fake_frappe.has_permission = lambda *args, **kwargs: False
	calls = []
	fake_frappe.get_all = lambda *args, **kwargs: calls.append(args) or []

	assert module.promotions_for_items(["COFFEE"], TUESDAY, throw_on_denied=False) == {}
	assert calls == []

	with pytest.raises(fake_frappe.PermissionError):
		module.promotions_for_items(["COFFEE"], TUESDAY)


def test_the_base_price_is_one_row_per_barcode_uom(module, fake_frappe):
	seen = {}

	class FakeDB:
		def get_single_value(self, doctype, field):
			seen["settings"] = (doctype, field)
			return "Standard Selling"

		def sql(self, query, params, as_dict=False):
			seen["params"] = params
			return [
				{"item_code": "COFFEE", "barcode": "111", "uom": "Nos", "qty": 0, "price": 4.44},
				# A second barcode of the same UOM repeats the price.
				{"item_code": "COFFEE", "barcode": "222", "uom": "Nos", "qty": 0, "price": 4.44},
			]

	fake_frappe.db = FakeDB()

	base = module.base_price(" COFFEE ")

	assert seen["settings"] == ("RASO Sync Settings", "price_list")
	assert seen["params"]["item_codes"] == ("COFFEE",)
	assert seen["params"]["price_list"] == "Standard Selling"
	assert base["price_list"] == "Standard Selling"
	assert base["prices"] == [{"uom": "Nos", "price": 4.44}]


def test_a_missing_item_asks_the_database_nothing(module, fake_frappe):
	def sql(*args, **kwargs):
		raise AssertionError("no query without an item")

	fake_frappe.db = types.SimpleNamespace(sql=sql)

	assert module.base_price("  ") == {"price_list": "", "prices": []}


def test_the_overview_brings_the_price_and_the_promotions_in_one_call(module, fake_frappe):
	# The form paints a paragraph and a list from one request, so both halves have to
	# arrive in the same payload.
	module.base_price = lambda item_code: {"price_list": "Standard Selling", "prices": []}
	fake_frappe.get_all = _get_all(
		child_rows=[item_row()],
		campaigns=[campaign()],
		items=[{"name": "COFFEE", "item_group": "Beverages"}],
	)

	overview = module.get_item_overview(" COFFEE ")

	assert overview["base_price"]["price_list"] == "Standard Selling"
	assert [row["name"] for row in overview["promotions"]] == ["RPD-1"]


def _get_all(child_rows, campaigns, items, rules=None, schedules=None):
	"""Answer every doctype the view reads, honouring equality and ``in`` filters."""
	answers = {
		"RASO Product Discount Item": child_rows,
		"RASO Product Discount": campaigns,
		"Item": items,
		"RASO Group Discount": rules or [],
		"RASO Group Discount Schedule": schedules or [],
	}

	def get_all(doctype, filters=None, **kwargs):
		return [dict(row) for row in answers.get(doctype, []) if _matches(row, filters)]

	return get_all


def _matches(row, filters):
	"""Apply the filters the fixtures actually carry; anything else is ignored."""
	for fieldname, value in (filters or {}).items():
		if fieldname not in row:
			continue
		if isinstance(value, tuple) and value and value[0] == "in":
			if row[fieldname] not in value[1]:
				return False
		elif row[fieldname] != value:
			return False
	return True
