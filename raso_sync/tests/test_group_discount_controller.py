"""Controller checks that do not need a site."""

from __future__ import annotations

import importlib
import sys
from datetime import datetime
from types import SimpleNamespace

import pytest

MODULE_PATH = "raso_sync.raso_sync.doctype.raso_group_discount.raso_group_discount"
IDS_PATH = "raso_sync.utils.raso_ids"


@pytest.fixture
def controller(fake_frappe):
	sys.modules.pop(MODULE_PATH, None)
	return importlib.import_module(MODULE_PATH)


@pytest.fixture
def ids(fake_frappe):
	sys.modules.pop(IDS_PATH, None)
	return importlib.import_module(IDS_PATH)


def test_format_raso_id_is_a_millisecond_timestamp(ids):
	assert ids.format_raso_id(datetime(2026, 11, 24, 9, 5, 7, 42000)) == "20261124090507042"


def test_generated_ids_stay_above_the_accepted_minimum(ids, controller):
	assert int(ids.format_raso_id(datetime(2026, 11, 24))) > controller.MIN_RASO_ID


class Row:
	def __init__(self, name, raso_id, **values):
		self.name = name
		self.raso_id = raso_id
		for key, value in values.items():
			setattr(self, key, value)


def rule(controller, schedules=(), before=None, **values):
	doc = controller.RASOGroupDiscount()
	fields = {
		"item_group": "Alkoholiniai",
		"store_code": "",
		"schedules": list(schedules),
	}
	fields.update(values)
	for key, value in fields.items():
		setattr(doc, key, value)
	doc.get_doc_before_save = lambda: before
	return doc


def saved(**values):
	fields = {
		"item_group": "Alkoholiniai",
		"store_code": "",
		"schedules": [],
	}
	fields.update(values)
	return SimpleNamespace(**fields)


@pytest.fixture
def validation(controller, fake_frappe):
	def throw(message, **kwargs):
		raise fake_frappe.ValidationError(str(message))

	fake_frappe.throw = throw
	return controller


def test_first_save_is_not_frozen(validation):
	doc = rule(validation, item_group="Saldumynai", store_code="S1")

	doc._validate_identity_frozen()


def test_saved_rule_cannot_change_store_code(validation, fake_frappe):
	doc = rule(validation, before=saved(store_code="S1"), store_code="S2")

	with pytest.raises(fake_frappe.ValidationError, match="Store Code is locked"):
		doc._validate_identity_frozen()


def test_saved_rule_cannot_change_item_group(validation, fake_frappe):
	doc = rule(validation, before=saved(item_group="Alkoholiniai"), item_group="Saldumynai")

	with pytest.raises(fake_frappe.ValidationError, match="Item Group is locked"):
		doc._validate_identity_frozen()


def test_saved_rule_may_change_payload_fields(validation):
	before = saved(store_code="S1", schedules=[Row("row-a", "20261124100000001")])
	doc = rule(
		validation,
		before=before,
		store_code=" S1 ",
		discount_percent=25,
		enabled=0,
		schedules=[Row("row-a", "20261124100000001", time_from="08:00:00")],
	)

	doc._validate_identity_frozen()


def test_saved_schedule_row_cannot_change_raso_id(validation, fake_frappe):
	before = saved(schedules=[Row("row-a", "20261124100000001")])
	doc = rule(validation, before=before, schedules=[Row("row-a", "20261124100000002")])

	with pytest.raises(fake_frappe.ValidationError, match="no need to edit the RASO ID"):
		doc._validate_identity_frozen()


def test_swapping_raso_ids_between_saved_rows_is_refused(validation, fake_frappe):
	before = saved(
		schedules=[
			Row("row-a", "20261124100000001"),
			Row("row-b", "20261124100000002"),
		]
	)
	doc = rule(
		validation,
		before=before,
		schedules=[
			Row("row-a", "20261124100000002"),
			Row("row-b", "20261124100000001"),
		],
	)

	with pytest.raises(fake_frappe.ValidationError, match="no need to edit the RASO ID"):
		doc._validate_identity_frozen()


def test_adding_a_schedule_row_is_allowed(validation):
	before = saved(schedules=[Row("row-a", "20261124100000001")])
	doc = rule(
		validation,
		before=before,
		schedules=[
			Row("row-a", "20261124100000001"),
			Row(None, "20261124100000002"),
		],
	)

	doc._validate_identity_frozen()


def test_removed_schedule_row_is_refused(validation, fake_frappe):
	before = saved(schedules=[Row("row-a", "20261124100000001")])
	doc = rule(validation, before=before, schedules=[])

	with pytest.raises(fake_frappe.ValidationError, match="cannot be removed"):
		doc._validate_schedule_removal()


def test_removal_is_detected_even_if_the_raso_id_is_reused(validation, fake_frappe):
	before = saved(schedules=[Row("row-a", "20261124100000001")])
	doc = rule(validation, before=before, schedules=[Row(None, "20261124100000001")])

	with pytest.raises(fake_frappe.ValidationError, match="cannot be removed"):
		doc._validate_schedule_removal()
