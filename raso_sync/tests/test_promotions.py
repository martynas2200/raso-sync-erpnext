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
def module(fake_frappe, monkeypatch):
	nestedset = types.ModuleType("frappe.utils.nestedset")
	nestedset.get_ancestors_of = lambda doctype, name: []
	fake_frappe.utils.nestedset = nestedset

	# ``good_prices`` holds the base-price query and caches ``frappe`` too.
	for name in (MODULE_PATH, "raso_sync.data_exports", "raso_sync.data_exports.good_prices"):
		sys.modules.pop(name, None)
	monkeypatch.setitem(sys.modules, "frappe.utils.nestedset", nestedset)

	# ``promotions`` imports these Frappe endpoints at module level.
	api_module = types.ModuleType("frappe.api")
	v2_module = types.ModuleType("frappe.api.v2")
	v2_module.document_list = lambda doctype: []
	api_module.v2 = v2_module
	desk_module = types.ModuleType("frappe.desk")
	reportview_module = types.ModuleType("frappe.desk.reportview")
	reportview_module.compress = lambda rows: {"keys": [], "values": [], "user_info": {}}
	desk_module.reportview = reportview_module
	monkeypatch.setitem(sys.modules, "frappe.api", api_module)
	monkeypatch.setitem(sys.modules, "frappe.api.v2", v2_module)
	monkeypatch.setitem(sys.modules, "frappe.desk", desk_module)
	monkeypatch.setitem(sys.modules, "frappe.desk.reportview", reportview_module)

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
		# Midnight timedelta is 0
		({"time_from": "00:00:00", "time_to": "09:00:00"}, [item_row()], "outside"),
		({"time_from": "00:00:00", "time_to": "18:00:00"}, [item_row()], "running"),
		(
			{"time_from": datetime.timedelta(0), "time_to": datetime.timedelta(hours=9)},
			[item_row()],
			"outside",
		),
	],
)
def test_product_status(module, overrides, rows, expected):
	assert module.product_status(campaign(**overrides), rows, TUESDAY) == expected


def test_product_statuses_reads_campaigns_with_their_item_rows(module, fake_frappe, monkeypatch):
	monkeypatch.setattr(module, "now_datetime", lambda: TUESDAY)
	fake_frappe.get_all = _get_all(
		child_rows=[
			item_row(parent="RPD-1"),
			item_row(parent="RPD-2"),
			item_row(parent="RPD-3"),
		],
		campaigns=[
			campaign(),
			campaign(name="RPD-2", enabled=0),
			campaign(name="RPD-3", date_from="2027-01-01", date_to="2027-01-31"),
		],
		items=[],
	)

	statuses = module.product_statuses(["RPD-1", "RPD-2", "RPD-3"])

	assert statuses == {"RPD-1": "running", "RPD-2": "off", "RPD-3": "scheduled"}


def test_a_campaign_with_every_item_switched_off_is_off(module, fake_frappe, monkeypatch):
	monkeypatch.setattr(module, "now_datetime", lambda: TUESDAY)
	fake_frappe.get_all = _get_all(
		child_rows=[item_row(enabled=0)],
		campaigns=[campaign()],
		items=[],
	)

	assert module.product_statuses(["RPD-1"]) == {"RPD-1": "off"}


def test_a_campaign_without_item_rows_still_has_a_status(module, fake_frappe, monkeypatch):
	monkeypatch.setattr(module, "now_datetime", lambda: TUESDAY)
	fake_frappe.get_all = _get_all(child_rows=[], campaigns=[campaign()], items=[])

	assert module.product_statuses(["RPD-1"]) == {"RPD-1": "running"}


def test_no_campaign_names_means_no_product_status_queries(module, fake_frappe):
	calls = []
	fake_frappe.get_all = lambda *args, **kwargs: calls.append(args) or []

	assert module.product_statuses([]) == {}
	assert calls == []


def test_the_product_list_rows_carry_their_derived_status(module, fake_frappe, monkeypatch):
	monkeypatch.setattr(module, "now_datetime", lambda: TUESDAY)
	seen = {}

	def document_list(doctype, args):
		seen["doctype"] = doctype
		seen["args"] = args
		return [{"name": "RPD-1"}, {"name": "RPD-2"}]

	def compress_rows(rows):
		seen["rows"] = rows
		return rows

	monkeypatch.setattr(module, "_document_list", document_list)
	monkeypatch.setattr(module, "_compress_rows", compress_rows)
	fake_frappe.get_all = _get_all(
		child_rows=[item_row(parent="RPD-1"), item_row(parent="RPD-2")],
		campaigns=[campaign(), campaign(name="RPD-2", enabled=0)],
		items=[],
	)

	rows = module.product_discount_list(
		cmd="raso_sync.api.promotions.product_discount_list",
		doctype="RASO Product Discount",
		view="List",
		fields=["`tabRASO Product Discount`.`name`"],
		filters=[],
		order_by="`tabRASO Product Discount`.`modified` desc",
		start=0,
		page_length=20,
	)

	assert [row["raso_status"] for row in rows] == ["running", "off"]
	assert seen["rows"] == rows
	assert seen["doctype"] == "RASO Product Discount"
	assert seen["args"]["limit"] == 20
	assert seen["args"]["fields"] == ["`tabRASO Product Discount`.`name`"]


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


def test_group_statuses_reads_each_rule_with_its_own_schedules(module, fake_frappe, monkeypatch):
	monkeypatch.setattr(module, "now_datetime", lambda: TUESDAY)
	ended = {**PERIOD, "date_from": "2026-11-01", "date_to": "2026-11-30"}
	running = {**PERIOD, "date_from": "2026-12-01", "date_to": "2026-12-31"}
	future = {**running, "parent": "RGD-2", "date_from": "2027-01-01", "date_to": "2027-01-31"}
	fake_frappe.get_all = _get_all(
		child_rows=[],
		campaigns=[],
		items=[],
		rules=[RULE, {**RULE, "name": "RGD-2"}],
		schedules=[ended, running, future],
	)

	statuses = module.group_statuses(["RGD-1", "RGD-2"])

	assert statuses == {"RGD-1": "running", "RGD-2": "scheduled"}


def test_no_rule_names_means_no_status_queries(module, fake_frappe):
	calls = []
	fake_frappe.get_all = lambda *args, **kwargs: calls.append(args) or []

	assert module.group_statuses([]) == {}
	assert calls == []


def test_the_list_rows_carry_their_derived_status(module, fake_frappe, monkeypatch):
	monkeypatch.setattr(module, "now_datetime", lambda: TUESDAY)
	seen = {}

	def document_list(doctype, args):
		seen["doctype"] = doctype
		seen["args"] = args
		return [
			{"name": "RGD-1", "promotion_name": "Cheese week"},
			{"name": "RGD-2", "promotion_name": "Old rule"},
		]

	def compress_rows(rows):
		seen["rows"] = rows
		return rows

	monkeypatch.setattr(module, "_document_list", document_list)
	monkeypatch.setattr(module, "_compress_rows", compress_rows)
	fake_frappe.get_all = _get_all(
		child_rows=[],
		campaigns=[],
		items=[],
		rules=[RULE, {**RULE, "name": "RGD-2", "enabled": 0}],
		schedules=[PERIOD],
	)

	rows = module.group_discount_list(
		cmd="raso_sync.api.promotions.group_discount_list",
		doctype="RASO Group Discount",
		view="List",
		fields=["`tabRASO Group Discount`.`name`"],
		filters=[["RASO Group Discount", "enabled", "=", 1]],
		order_by="`tabRASO Group Discount`.`modified` desc",
		start=20,
		page_length=20,
	)

	assert [row["raso_status"] for row in rows] == ["running", "off"]
	assert seen["rows"] == rows
	assert seen["doctype"] == "RASO Group Discount"
	assert seen["args"] == {
		"fields": ["`tabRASO Group Discount`.`name`"],
		"filters": [["RASO Group Discount", "enabled", "=", 1]],
		"start": 20,
		"limit": 20,
		"order_by": "`tabRASO Group Discount`.`modified` desc",
	}


def test_list_view_query_args_are_mapped_generically(module):
	query = module._v2_query(
		{
			"cmd": "raso_sync.api.promotions.group_discount_list",
			"doctype": "RASO Group Discount",
			"view": "List",
			"fields": ["name"],
			"filters": [],
			"order_by": "modified desc",
			"start": 20,
			"page_length": 50,
			"any_future_arg": "x",
		}
	)

	assert query == {
		"fields": ["name"],
		"filters": [],
		"order_by": "modified desc",
		"start": 20,
		"limit": 50,
		"any_future_arg": "x",
	}
	assert module._v2_query({"fields": ["name"]}) == {"fields": ["name"], "limit": 20}


def test_the_rows_are_compressed_like_the_list_view_response(module, monkeypatch):
	calls = {}

	def compress(rows):
		calls["rows"] = rows
		return {"keys": ["name", "raso_status"], "values": [["RGD-1", "running"]], "user_info": {}}

	monkeypatch.setattr(module, "compress", compress)

	rows = [{"name": "RGD-1", "raso_status": "running"}]

	assert module._compress_rows(rows) == {
		"keys": ["name", "raso_status"],
		"values": [["RGD-1", "running"]],
		"user_info": {},
	}
	assert calls["rows"] is rows


def test_the_list_query_runs_through_frappe_document_list(module, fake_frappe, monkeypatch):
	original_form_dict = {"cmd": "raso_sync.api.promotions.group_discount_list"}
	fake_frappe.local = types.SimpleNamespace(form_dict=original_form_dict)
	calls = {}

	def document_list(doctype):
		calls["doctype"] = doctype
		calls["form_dict"] = fake_frappe.local.form_dict
		return [{"name": "RGD-1"}]

	monkeypatch.setattr(module, "document_list", document_list)

	rows = module._document_list("RASO Group Discount", {"fields": ["name"], "limit": 20})

	assert rows == [{"name": "RGD-1"}]
	assert calls["doctype"] == "RASO Group Discount"
	assert calls["form_dict"] == {"fields": ["name"], "limit": 20}
	assert fake_frappe.local.form_dict is original_form_dict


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


def test_a_campaign_row_carries_the_fields_a_print_label_needs(module, fake_frappe):
	fake_frappe.get_all = _get_all(
		child_rows=[item_row()],
		campaigns=[campaign(quantity=2, amount_cap=30)],
		items=[],
	)

	promotion = module.promotions_for_items(["COFFEE"], TUESDAY)["COFFEE"][0]

	assert promotion["quantity"] == 2
	assert promotion["amount_cap"] == 30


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


def test_ignore_permissions_skips_the_tables_permission_check(module, fake_frappe):
	# Label Maker renders for users who may print labels but may not open the
	# promotion doctypes; the caller opted out of the table permission check.
	def deny(*args, **kwargs):
		raise AssertionError("permission check should be skipped")

	fake_frappe.has_permission = deny
	fake_frappe.get_all = _get_all(
		child_rows=[item_row()],
		campaigns=[campaign()],
		items=[],
	)

	promotions = module.promotions_for_items(["COFFEE"], TUESDAY, ignore_permissions=True)

	assert [row["name"] for row in promotions["COFFEE"]] == ["RPD-1"]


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
