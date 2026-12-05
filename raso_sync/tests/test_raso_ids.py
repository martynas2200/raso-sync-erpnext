"""The timestamp-shaped IDs every RASO packet uses, without a site."""

import importlib
import sys
from datetime import datetime
from types import SimpleNamespace

import pytest

MODULE_PATH = "raso_sync.utils.raso_ids"
SCHEDULE_DOCTYPE = "RASO Group Discount Schedule"


@pytest.fixture
def ids(fake_frappe):
	sys.modules.pop(MODULE_PATH, None)
	return importlib.import_module(MODULE_PATH)


def stored(db_ids):
	"""A ``frappe.db`` stand-in that reports ``db_ids`` as already saved."""
	return SimpleNamespace(exists=lambda doctype, filters: filters["raso_id"] in db_ids)


def test_format_raso_id_is_a_millisecond_timestamp(ids):
	assert ids.format_raso_id(datetime(2026, 11, 24, 9, 5, 7, 42000)) == "20261124090507042"


def test_ids_are_handed_out_a_millisecond_apart(ids, fake_frappe):
	fake_frappe.db = stored(set())

	stream = ids.available_raso_ids(SCHEDULE_DOCTYPE, "raso_id", datetime(2026, 11, 24, 9, 5, 7, 999999))
	assert [next(stream) for _ in range(3)] == [
		"20261124090507999",
		"20261124090508000",  # the extra millisecond carries into the next second
		"20261124090508001",
	]


def test_claimed_and_stored_ids_are_skipped(ids, fake_frappe):
	fake_frappe.db = stored({"20261124090507042"})

	stream = ids.available_raso_ids(
		SCHEDULE_DOCTYPE,
		"raso_id",
		datetime(2026, 11, 24, 9, 5, 7, 42000),
		taken={"20261124090507043"},
	)
	assert [next(stream) for _ in range(3)] == [
		"20261124090507044",
		"20261124090507045",
		"20261124090507046",
	]


def test_a_handed_out_id_is_never_repeated(ids, fake_frappe):
	fake_frappe.db = stored(set())

	stream = ids.available_raso_ids(SCHEDULE_DOCTYPE, "raso_id", datetime(2026, 11, 24, 9, 5, 7, 42000))
	assert next(stream) == "20261124090507042"
	assert next(stream) == "20261124090507043"
