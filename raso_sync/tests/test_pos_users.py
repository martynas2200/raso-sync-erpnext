from __future__ import annotations

import base64
import importlib
import sys
import types
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from datetime import datetime

import pytest

import raso_sync


class FakeEmployee:
	status = "Active"
	first_name = "Asta"
	last_name = "Lietuviška"

	def get(self, key, default=None):
		return getattr(self, key, default)


@pytest.fixture
def users_module(fake_frappe, monkeypatch):
	"""Import raso_sync.api.pos_users with frappe, the XML formatter and the MSSQL
	sender replaced by minimal fakes."""
	fake_frappe.whitelist = lambda *a, **kw: (lambda fn: fn)
	fake_frappe.has_permission = lambda *a, **kw: True
	fake_frappe.PermissionError = fake_frappe.ValidationError

	def throw(message, exc=None):
		raise fake_frappe.ValidationError(message)

	fake_frappe.throw = throw
	fake_frappe.db = types.SimpleNamespace(
		get_value=lambda *a, **kw: None,
		exists=lambda *a, **kw: False,
		commit=lambda: None,
	)
	fake_frappe.get_all = lambda *a, **kw: []

	def get_doc(doctype, name=None):
		if doctype == "Employee":
			return FakeEmployee()
		raise AssertionError(f"unexpected get_doc({doctype})")

	fake_frappe.get_doc = get_doc

	fake_frappe.utils.now_datetime = lambda: datetime(2026, 11, 24, 9, 0, 0)
	fake_frappe.log_error = lambda *a, **kw: None
	fake_frappe.get_traceback = lambda: ""

	exporter = types.ModuleType("raso_sync.api.exporter")
	exporter.format_xml_response = lambda root: ET.tostring(root, encoding="unicode")

	send = types.ModuleType("raso_sync.tasks.send")
	send.insert_to_raso = lambda data_type, sync_data: 1

	class FakeServerUnavailable(fake_frappe.ValidationError):
		"""Stand-in for RASOServerUnavailableError (a frappe.ValidationError subclass)."""

	scopes = []

	@contextmanager
	def interactive_connection(login_timeout=10):
		scopes.append(login_timeout)
		yield object()

	db_connection = types.ModuleType("raso_sync.db.connection")
	db_connection.interactive_connection = interactive_connection

	db_exceptions = types.ModuleType("raso_sync.db.exceptions")
	db_exceptions.RASOServerUnavailableError = FakeServerUnavailable

	monkeypatch.setitem(sys.modules, "raso_sync.api.exporter", exporter)
	monkeypatch.setitem(sys.modules, "raso_sync.tasks.send", send)
	monkeypatch.setitem(sys.modules, "raso_sync.db.connection", db_connection)
	monkeypatch.setitem(sys.modules, "raso_sync.db.exceptions", db_exceptions)

	# Re-import every module of the stack so they bind this test's fake `frappe`.
	for name in (
		"raso_sync.api.pos_users",
		"raso_sync.data_exports",
		"raso_sync.data_exports.susers",
		"raso_sync.employee_mapping",
	):
		sys.modules.pop(name, None)

	module = importlib.import_module("raso_sync.api.pos_users")
	monkeypatch.setitem(sys.modules, "raso_sync.api.pos_users", module)

	# Test-visible handle (module attribute keeps the fixture returning one object).
	module.__test_server_unavailable__ = FakeServerUnavailable
	module.__test_scopes__ = scopes
	return module


def stub_registry(monkeypatch, users_module, rows):
	"""Patch the registry module the guards actually read"""
	monkeypatch.setattr(sys.modules["raso_sync.employee_mapping"], "get_mapping_rows", lambda: rows)


def prepare_send(monkeypatch, users_module, insert_to_raso):
	"""Stub everything around the send so only the ordering remains under test."""
	stub_registry(monkeypatch, users_module, [])
	monkeypatch.setattr(users_module, "get_sales_person_for_employee", lambda employee: None)
	monkeypatch.setattr(users_module, "ensure_sales_person", lambda employee, sp=None, name=None: "Asta SP")
	monkeypatch.setattr(users_module, "insert_to_raso", insert_to_raso)

	recorded = []
	monkeypatch.setattr(
		users_module,
		"append_mapping",
		lambda code, sales_person: recorded.append((code, sales_person)),
	)
	return recorded


def test_susers_xml_matches_raso_contract(users_module):
	root = users_module.susers(
		code="3412",
		name="Asta",
		surname="Lietuviška",
		password="1234",
		group_code="A1",
	)

	assert root.tag == "SUsersSync"
	assert root.get("FullSync") == "0"

	rows = root.findall("SUsers")
	assert len(rows) == 1

	row = rows[0]
	assert row.findtext("Code") == "3412"
	assert row.findtext("Name") == "Asta"
	assert row.findtext("Surname") == "Lietuviška"
	assert row.findtext("GroupCode") == "A1"
	assert row.findtext("Psw") == base64.b64encode(b"1234").decode()
	assert row.findtext("Enabled") == "1"
	assert row.findtext("RecDate") == "2026-11-24T09:00:00"
	assert row.findtext("EditDate") == "2026-11-24T09:00:00"


def test_susers_xml_omits_group_code_when_empty(users_module):
	root = users_module.susers(
		code="2221",
		name="Kornelija",
		surname="Svarbauskaitė",
		password="23049587",
		group_code=None,
	)

	assert root.find("SUsers").find("GroupCode") is None


def test_password_limit_counts_utf8_bytes(users_module, fake_frappe):
	users_module.validate_password("a" * 31)

	with pytest.raises(fake_frappe.ValidationError):
		users_module.validate_password("a" * 32)

	# 16 Lithuanian characters are 32 UTF-8 bytes.
	with pytest.raises(fake_frappe.ValidationError):
		users_module.validate_password("ą" * 16)


def test_mapping_is_recorded_after_a_successful_send(users_module, monkeypatch):
	sent = []

	def insert_to_raso(data_type, sync_data, **kwargs):
		sent.append((data_type, sync_data, kwargs))
		return 42

	recorded = prepare_send(monkeypatch, users_module, insert_to_raso)

	result = users_module.pass_employee_to_raso(
		employee="HR-EMP-00001",
		code="3412",
		password="1234",
		group_code="A1",
	)

	assert sent and sent[0][0] == 9
	assert 'FullSync="0"' in sent[0][1]
	# insert_to_raso resolves its own connection; the controller hands it nothing...
	assert sent[0][2] == {}
	# ...so the send must stay wrapped in the request scope (short timeout by default).
	assert users_module.__test_scopes__ == [10]
	assert recorded == [("3412", "Asta SP")]
	assert result == {"raso_user_code": "3412", "sales_person": "Asta SP", "sync_import_id": 42}


def test_failed_send_leaves_no_mapping(users_module, monkeypatch, fake_frappe):
	def insert_to_raso(data_type, sync_data):
		raise RuntimeError("No SyncDataImportId returned from RASO database.")

	recorded = prepare_send(monkeypatch, users_module, insert_to_raso)

	with pytest.raises(fake_frappe.ValidationError) as excinfo:
		users_module.pass_employee_to_raso(
			employee="HR-EMP-00001",
			code="3412",
			password="1234",
			group_code="A1",
		)

	assert "Failed to send user to RASO" in str(excinfo.value)
	assert recorded == []


def test_unreachable_server_reports_a_plain_message_and_leaves_no_mapping(
	users_module, monkeypatch, fake_frappe
):
	def insert_to_raso(data_type, sync_data):
		raise users_module.__test_server_unavailable__("server unavailable")

	recorded = prepare_send(monkeypatch, users_module, insert_to_raso)

	with pytest.raises(fake_frappe.ValidationError) as excinfo:
		users_module.pass_employee_to_raso(
			employee="HR-EMP-00001",
			code="3412",
			password="1234",
			group_code="A1",
		)

	# The controller reports the failure to the dialog; it creates no bell notification.
	assert "unreachable" in str(excinfo.value)
	assert recorded == []


def test_taken_code_or_sales_person_is_rejected(users_module, monkeypatch, fake_frappe):
	stub_registry(
		monkeypatch,
		users_module,
		[
			{"raso_employee_code": "3412", "sales_person": "Someone Else"},
			{"raso_employee_code": "55", "sales_person": "Asta SP"},
		],
	)

	# The code already belongs to another Sales Person.
	with pytest.raises(fake_frappe.ValidationError):
		users_module.assert_mapping_is_free("HR-EMP-00001", "3412", "Asta SP")

	# The Sales Person already holds another code.
	with pytest.raises(fake_frappe.ValidationError):
		users_module.assert_mapping_is_free("HR-EMP-00001", "99", "Asta SP")

	# Re-sending an existing pair is fine.
	users_module.assert_mapping_is_free("HR-EMP-00001", "3412", "Someone Else")
	users_module.assert_mapping_is_free("HR-EMP-00001", "55", "Asta SP")
