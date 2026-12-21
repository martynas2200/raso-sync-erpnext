"""Tests for the fetch task worker's resilience to RASO connection problems."""

from __future__ import annotations

import importlib
import os
import sys
import types

import raso_sync


def import_fetch_module(fake_frappe, monkeypatch):
	"""Import `raso_sync.tasks.fetch` with its heavy dependencies stubbed out."""

	class RASOServerUnavailableError(Exception):
		pass

	background_jobs = types.ModuleType("frappe.utils.background_jobs")
	background_jobs.is_job_enqueued = lambda job_id: False  # type: ignore[attr-defined]
	frappe_utils = types.ModuleType("frappe.utils")
	frappe_utils.background_jobs = background_jobs  # type: ignore[attr-defined]
	fake_frappe.utils = frappe_utils

	importer = types.ModuleType("raso_sync.api.importer")
	importer.import_data_internal = lambda **kwargs: {"status": "success"}  # type: ignore[attr-defined]

	working_hours = types.ModuleType("raso_sync.utils.working_hours")
	working_hours.is_within_working_hours = lambda: True  # type: ignore[attr-defined]

	db_connection = types.ModuleType("raso_sync.db.connection")
	db_connection.mssql_session = lambda func: func  # type: ignore[attr-defined]

	db_exceptions = types.ModuleType("raso_sync.db.exceptions")
	db_exceptions.RASOServerUnavailableError = RASOServerUnavailableError  # type: ignore[attr-defined]

	db_executor = types.ModuleType("raso_sync.db.executor")
	db_executor.ProcedureBuilder = type("ProcedureBuilder", (), {})  # type: ignore[attr-defined]

	notifications = types.ModuleType("raso_sync.utils.system_notifications")
	notifications.notify_server_unavailable = lambda: None  # type: ignore[attr-defined]

	# Stub the tasks package itself so importing fetch does not pull in the send chain.
	tasks = types.ModuleType("raso_sync.tasks")
	tasks.__path__ = [os.path.join(os.path.dirname(raso_sync.__file__), "tasks")]  # type: ignore[attr-defined]
	tasks.with_msgprint_logging = lambda logger: (lambda fn: fn)  # type: ignore[attr-defined]

	for name, module in {
		"frappe.utils": frappe_utils,
		"frappe.utils.background_jobs": background_jobs,
		"raso_sync.api.importer": importer,
		"raso_sync.utils.working_hours": working_hours,
		"raso_sync.db.connection": db_connection,
		"raso_sync.db.exceptions": db_exceptions,
		"raso_sync.db.executor": db_executor,
		"raso_sync.utils.system_notifications": notifications,
		"raso_sync.tasks": tasks,
	}.items():
		monkeypatch.setitem(sys.modules, name, module)

	sys.modules.pop("raso_sync.tasks.fetch", None)
	return importlib.import_module("raso_sync.tasks.fetch")


def test_worker_keeps_processing_when_status_report_fails(fake_frappe, fake_pymssql, monkeypatch):
	"""A failing status write must not abort the remaining export records."""
	mod = import_fetch_module(fake_frappe, monkeypatch)

	exports = [{"SyncDataExportId": 1}, {"SyncDataExportId": 2}]
	monkeypatch.setattr(mod, "get_exports", lambda *a, **kw: exports)

	processed: list[int] = []

	def process_export_record(export_record):
		processed.append(export_record["SyncDataExportId"])
		raise RuntimeError("import blew up")

	monkeypatch.setattr(mod, "process_export_record", process_export_record)

	status_updates: list[dict] = []

	def update_export_status(sync_id, status, message=None):
		status_updates.append({"sync_id": sync_id, "status": status})
		raise fake_frappe.ValidationError(
			"Procedure execution error in ie.usp_SyncDataExport_u: Not connected to any MS SQL server"
		)

	monkeypatch.setattr(mod, "update_export_status", update_export_status)

	# Must not raise even though every status write fails
	mod.execute_fetch_task_worker(ignore_workhours=True)

	assert processed == [1, 2]
	assert [update["sync_id"] for update in status_updates] == [1, 2]


def test_worker_aborts_and_notifies_when_raso_is_unavailable(fake_frappe, fake_pymssql, monkeypatch):
	mod = import_fetch_module(fake_frappe, monkeypatch)
	exceptions = sys.modules["raso_sync.db.exceptions"]

	monkeypatch.setattr(mod, "get_exports", lambda *a, **kw: [{"SyncDataExportId": 1}])

	def process_export_record(export_record):
		raise exceptions.RASOServerUnavailableError("server is down")

	monkeypatch.setattr(mod, "process_export_record", process_export_record)

	notified: list[bool] = []
	monkeypatch.setattr(mod, "notify_server_unavailable", lambda: notified.append(True))

	mod.execute_fetch_task_worker(ignore_workhours=True)

	assert notified == [True]


def test_enqueue_is_skipped_while_full_sync_is_running(fake_frappe, fake_pymssql, monkeypatch):
	mod = import_fetch_module(fake_frappe, monkeypatch)
	monkeypatch.setattr(mod, "is_job_enqueued", lambda job_id: job_id == "raso_sync_full_sync_task_worker")
	enqueued = []
	monkeypatch.setattr(fake_frappe, "enqueue", lambda *a, **kw: enqueued.append((a, kw)), raising=False)

	assert mod.execute_fetch_task() == {"status": "skipped"}
	assert enqueued == []
