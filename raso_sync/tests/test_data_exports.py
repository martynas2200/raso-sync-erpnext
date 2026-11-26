"""Timestamp helpers must speak the site's timezone, not the process default."""

from __future__ import annotations

import importlib
import sys
from datetime import date, datetime, timezone
from xml.etree.ElementTree import Element

import pytest


def exports_module(fake_frappe, monkeypatch, timezone_name="Europe/Vilnius"):
	"""Import the helper module with a fixed system timezone."""
	monkeypatch.setattr(fake_frappe.utils, "get_system_timezone", lambda: timezone_name)
	sys.modules.pop("raso_sync.data_exports", None)
	return importlib.import_module("raso_sync.data_exports")


def test_add_date_converts_aware_values_to_the_system_timezone(fake_frappe, monkeypatch):
	exports = exports_module(fake_frappe, monkeypatch, "Europe/Vilnius")

	row = Element("Row")
	exports.add_date(row, datetime(2026, 7, 15, 12, 0, tzinfo=timezone.utc))

	# July in Europe/Vilnius is EEST (UTC+3).
	assert row.findtext("RecDate") == "2026-07-15T15:00:00"


def test_add_date_follows_the_dst_offset(fake_frappe, monkeypatch):
	exports = exports_module(fake_frappe, monkeypatch, "Europe/Vilnius")

	row = Element("Row")
	exports.add_date(row, datetime(2026, 1, 15, 12, 0, tzinfo=timezone.utc))

	# January in Europe/Vilnius is EET (UTC+2).
	assert row.findtext("RecDate") == "2026-01-15T14:00:00"


def test_add_date_leaves_naive_values_untouched(fake_frappe, monkeypatch):
	"""Frappe stores naive timestamps in the site timezone already."""
	exports = exports_module(fake_frappe, monkeypatch, "Europe/Vilnius")

	row = Element("Row")
	exports.add_date(row, datetime(2026, 1, 15, 12, 0))

	assert row.findtext("RecDate") == "2026-01-15T12:00:00"


def test_add_date_skips_empty_values(fake_frappe, monkeypatch):
	exports = exports_module(fake_frappe, monkeypatch, "Europe/Vilnius")

	row = Element("Row")
	exports.add_date(row, None)

	assert row.find("RecDate") is None


def test_add_date_honours_a_custom_label(fake_frappe, monkeypatch):
	exports = exports_module(fake_frappe, monkeypatch, "Europe/Vilnius")

	row = Element("Row")
	exports.add_date(row, datetime(2026, 1, 15, 12, 0), "EditDate")

	assert row.findtext("EditDate") == "2026-01-15T12:00:00"


def test_system_today_derives_from_the_system_clock(fake_frappe, monkeypatch):
	exports = exports_module(fake_frappe, monkeypatch, "Europe/Vilnius")
	monkeypatch.setattr(exports, "now_datetime", lambda: datetime(2026, 1, 15, 23, 30))

	assert exports.system_today() == date(2026, 1, 15)


def test_parse_date_from_converts_offsets_to_the_system_timezone(fake_frappe, monkeypatch):
	exports = exports_module(fake_frappe, monkeypatch, "Europe/Vilnius")

	parsed = exports.parse_date_from(datetime(2026, 1, 15, 12, 0, tzinfo=timezone.utc))

	assert parsed == datetime(2026, 1, 15, 14, 0)
	assert parsed.tzinfo is None


def test_parse_date_from_keeps_naive_values(fake_frappe, monkeypatch):
	"""Naive values are already in the site timezone, the same as the stored ``modified``."""
	exports = exports_module(fake_frappe, monkeypatch, "Europe/Vilnius")

	assert exports.parse_date_from("2026-01-15 12:00:00") == datetime(2026, 1, 15, 12, 0)


def test_parse_date_from_accepts_a_date_only_value(fake_frappe, monkeypatch):
	exports = exports_module(fake_frappe, monkeypatch, "Europe/Vilnius")

	assert exports.parse_date_from("2000-01-01") == datetime(2000, 1, 1)


@pytest.mark.parametrize("value", [None, ""])
def test_parse_date_from_returns_none_when_absent(fake_frappe, monkeypatch, value):
	exports = exports_module(fake_frappe, monkeypatch, "Europe/Vilnius")

	assert exports.parse_date_from(value) is None


def test_parse_date_from_rejects_unparseable_values(fake_frappe, monkeypatch):
	exports = exports_module(fake_frappe, monkeypatch, "Europe/Vilnius")

	with pytest.raises(ValueError):
		exports.parse_date_from("not-a-date")


def test_parse_date_from_rejects_values_frappe_silently_drops(fake_frappe, monkeypatch):
	"""frappe.utils.get_datetime() returns None instead of raising - that must not become an empty filter."""
	exports = exports_module(fake_frappe, monkeypatch, "Europe/Vilnius")
	monkeypatch.setattr(exports, "get_datetime", lambda value: None)

	with pytest.raises(ValueError):
		exports.parse_date_from("2026-01-15 12:00:00")
