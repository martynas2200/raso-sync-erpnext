"""Controller checks that do not need a site."""

from __future__ import annotations

import importlib
import sys
from datetime import datetime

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
