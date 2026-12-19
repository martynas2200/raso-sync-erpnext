"""The daily discount-retention entry point, without a site."""

import importlib
import os
import sys
import types
from datetime import datetime, timedelta

import pytest

import raso_sync

MODULE_PATH = "raso_sync.tasks.maintenance"
PRODUCT_PATH = "raso_sync.raso_sync.doctype.raso_product_discount.raso_product_discount"
GROUP_PATH = "raso_sync.raso_sync.doctype.raso_group_discount.raso_group_discount"


@pytest.fixture
def maintenance(fake_frappe, fake_pymssql, monkeypatch):
	background_jobs = types.ModuleType("frappe.utils.background_jobs")
	background_jobs.is_job_enqueued = lambda job_id: False  # type: ignore[attr-defined]
	fake_frappe.utils.background_jobs = background_jobs

	# Stub the package so importing maintenance does not pull in the fetch chain.
	tasks = types.ModuleType("raso_sync.tasks")
	tasks.__path__ = [os.path.join(os.path.dirname(raso_sync.__file__), "tasks")]  # type: ignore[attr-defined]
	tasks.with_msgprint_logging = lambda logger: lambda fn: fn  # type: ignore[attr-defined]
	tasks.get_exports = lambda **kwargs: []  # type: ignore[attr-defined]
	tasks.process_export_record = lambda record: None  # type: ignore[attr-defined]
	tasks.update_export_status = lambda *args, **kwargs: None  # type: ignore[attr-defined]

	monkeypatch.setitem(sys.modules, "frappe.utils.background_jobs", background_jobs)
	monkeypatch.setitem(sys.modules, "raso_sync.tasks", tasks)

	sys.modules.pop(MODULE_PATH, None)
	return importlib.import_module(MODULE_PATH)


@pytest.fixture
def cleanups(maintenance, monkeypatch):
	"""Both doctype cleanups replaced by recorders, in call order."""
	product = importlib.import_module(PRODUCT_PATH)
	group = importlib.import_module(GROUP_PATH)
	called = []

	monkeypatch.setattr(product, "cleanup_expired_campaigns", lambda: called.append("product") or 2)
	monkeypatch.setattr(group, "cleanup_expired_group_discounts", lambda: called.append("group") or 1)
	return called, group


def test_it_runs_both_cleanups(maintenance, cleanups):
	called, _group = cleanups

	assert maintenance.cleanup_expired_discounts() is None
	assert called == ["product", "group"]


def test_one_failure_does_not_stop_the_other(maintenance, cleanups, monkeypatch):
	called, group = cleanups

	def boom():
		raise RuntimeError("db is down")

	monkeypatch.setattr(group, "cleanup_expired_group_discounts", boom)

	maintenance.cleanup_expired_discounts()

	assert called == ["product"]


def test_it_is_registered_on_daily_maintenance():
	hooks = importlib.import_module("raso_sync.hooks")

	assert (
		"raso_sync.tasks.maintenance.cleanup_expired_discounts" in hooks.scheduler_events["daily_maintenance"]
	)


def test_retries_only_stuck_processing(maintenance, monkeypatch):
	now = datetime(2026, 12, 18, 12, 0)
	stuck = now - timedelta(minutes=maintenance.STUCK_PROCESSING_MINUTES + 1)
	exports_by_status = {
		3: [{"SyncDataExportId": 10}],
		4: [{"SyncDataExportId": 11}],
		2: [
			{"SyncDataExportId": 1, "EditDate": stuck},
			{"SyncDataExportId": 2, "EditDate": now - timedelta(minutes=5)},
			{"SyncDataExportId": 3, "RecDate": stuck},
			{"SyncDataExportId": 4},
		],
	}
	processed = []

	def process_export_record(record):
		processed.append(record["SyncDataExportId"])
		return "success"

	monkeypatch.setattr(maintenance, "get_exports", lambda status: exports_by_status.get(status, []))
	monkeypatch.setattr(maintenance, "now_datetime", lambda: now)
	monkeypatch.setattr(maintenance, "process_export_record", process_export_record)

	result = maintenance.check_for_errors_in_previous_imports()

	assert [record["SyncDataExportId"] for record in result] == [10, 11, 1, 3]
	assert processed == [10, 11, 1, 3]


def test_failed_retry_resets_status_to_error(maintenance, monkeypatch):
	now = datetime(2026, 12, 18, 12, 0)
	stuck = {"SyncDataExportId": 1, "EditDate": now - timedelta(hours=2)}
	failed = {"SyncDataExportId": 2}
	exports_by_status = {2: [stuck], 3: [failed], 4: []}

	def process_export_record(record):
		if record["SyncDataExportId"] == 1:
			raise RuntimeError("boom")
		return "success"

	status_updates = []
	logged_errors = []

	def log_error(title):
		logged_errors.append(title)
		return types.SimpleNamespace(name="ERROR-LOG-1")

	monkeypatch.setattr(maintenance, "get_exports", lambda status: exports_by_status.get(status, []))
	monkeypatch.setattr(maintenance, "now_datetime", lambda: now)
	monkeypatch.setattr(maintenance, "process_export_record", process_export_record)
	monkeypatch.setattr(maintenance.frappe, "log_error", log_error)
	monkeypatch.setattr(
		maintenance,
		"update_export_status",
		lambda sync_id, status, message=None: status_updates.append((sync_id, status, message)),
	)

	processed = maintenance.check_for_errors_in_previous_imports()

	assert [record["SyncDataExportId"] for record in processed] == [2, 1]
	assert status_updates == [(1, 3, "See error log ERROR-LOG-1 for details in ERPNext.")]
	assert logged_errors == ["RASO Retry of Failed Export"]
