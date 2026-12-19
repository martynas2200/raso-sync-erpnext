"""RASO Sync Settings interval validation and the cron interval mapping."""

from __future__ import annotations

import importlib
import sys

import pytest

SETTINGS_PATH = "raso_sync.raso_sync.doctype.raso_sync_settings.raso_sync_settings"
SCHEDULER_PATH = "raso_sync.utils.scheduler_manager"


@pytest.fixture
def settings_module(fake_frappe):
	sys.modules.pop(SETTINGS_PATH, None)
	sys.modules.pop(SCHEDULER_PATH, None)

	def throw(message, exc=None):
		raise fake_frappe.ValidationError(message)

	fake_frappe.throw = throw
	return importlib.import_module(SETTINGS_PATH)


@pytest.fixture
def scheduler(fake_frappe):
	sys.modules.pop(SCHEDULER_PATH, None)
	return importlib.import_module(SCHEDULER_PATH)


def make_settings(module, fetch=0, send=0):
	doc = module.RASOSyncSettings()
	doc.fetch_sales_interval_minutes = fetch
	doc.send_check_interval_minutes = send
	return doc


@pytest.mark.parametrize("value", [0, 10, 30, 60, 1440])
def test_intervals_accept_disabled_and_supported_range(settings_module, value):
	insert = make_settings(settings_module, fetch=value, send=value)
	insert.validate()


@pytest.mark.parametrize("value", [1, 9, 1441, 2880])
def test_send_check_interval_rejects_out_of_range(settings_module, value):
	doc = make_settings(settings_module, send=value)
	with pytest.raises(settings_module.frappe.ValidationError, match="Send Check Interval"):
		doc.validate()


@pytest.mark.parametrize("value", [1, 9, 1441, 2880])
def test_fetch_interval_rejects_out_of_range(settings_module, value):
	doc = make_settings(settings_module, fetch=value)
	with pytest.raises(settings_module.frappe.ValidationError, match="Fetch Sales Interval"):
		doc.validate()


@pytest.mark.parametrize(
	"minutes, expected",
	[
		(15, "*/15 * * * *"),
		(59, "*/59 * * * *"),
		(60, "0 */1 * * *"),
		(90, "30 */1 * * *"),
		(120, "0 */2 * * *"),
		(1440, "0 0 * * *"),
	],
)
def test_cron_format_every_n_minutes(scheduler, minutes, expected):
	assert scheduler.cron_format_every_n_minutes(minutes) == expected
