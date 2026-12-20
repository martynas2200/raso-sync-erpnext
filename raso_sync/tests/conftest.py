"""
Pytest fixtures and test helpers for raso_sync.
These provide lightweight fakes for frappe and pymssql so tests
can run without a real Frappe site or MSSQL server.
"""

from __future__ import annotations

import datetime
import sys
import types
from collections.abc import Callable, Iterable
from typing import Any

import pytest


class FakeLogger:
	def __init__(self, name: str):
		self.name = name
		self.infos: list[str] = []
		self.errors: list[str] = []

	def setLevel(self, level) -> None:
		return None

	@staticmethod
	def _format(msg: str, args: tuple[Any, ...]) -> str:
		return msg % args if args else msg

	def debug(self, msg: str, *args: Any, **kwargs: Any) -> None:
		return None

	def info(self, msg: str, *args: Any, **kwargs: Any) -> None:
		self.infos.append(self._format(msg, args))

	def warning(self, msg: str, *args: Any, **kwargs: Any) -> None:
		return None

	def error(self, msg: str, *args: Any, **kwargs: Any) -> None:
		self.errors.append(self._format(msg, args))

	def exception(self, msg: str, *args: Any, **kwargs: Any) -> None:
		self.errors.append(self._format(msg, args))


@pytest.fixture
def fake_frappe(monkeypatch: pytest.MonkeyPatch):
	"""Inject a minimal fake `frappe` module into sys.modules.

	Exposes:
	- ValidationError: Exception subclass used by code under test
	- logger(name): returns a FakeLogger instance per name
	- log_error(title=None, message=None): records (title, message) of each call
	"""

	module = types.ModuleType("frappe")

	class ValidationError(Exception):
		pass

	module.ValidationError = ValidationError

	module._loggers = {}

	def logger(name: str) -> FakeLogger:
		if name not in module._loggers:
			module._loggers[name] = FakeLogger(name)
		return module._loggers[name]

	module.logger = logger  # type: ignore[attr-defined]

	module.logged_errors = []

	def log_error(title: str | None = None, message: str | None = None) -> None:
		module.logged_errors.append((title, message))

	module.log_error = log_error  # type: ignore[attr-defined]

	module.published_realtime = []

	def msgprint(*args, **kwargs):
		return None

	module.msgprint = msgprint  # type: ignore[attr-defined]

	# Decorators used by the whitelisted API modules; both return the function as-is.
	def whitelist(*args, **kwargs):
		if args and callable(args[0]) and len(args) == 1 and not kwargs:
			return args[0]
		return lambda fn: fn

	def validate_and_sanitize_search_inputs(fn):
		return fn

	module.whitelist = whitelist  # type: ignore[attr-defined]
	module.validate_and_sanitize_search_inputs = validate_and_sanitize_search_inputs  # type: ignore[attr-defined]

	def publish_realtime(*args, **kwargs):
		module.published_realtime.append((args, kwargs))

	module.publish_realtime = publish_realtime  # type: ignore[attr-defined]

	def _(text: str, lang: str | None = None, context: str | None = None) -> str:
		return text

	module._ = _  # type: ignore[attr-defined]

	translate_module = types.ModuleType("frappe.translate")
	translate_module.get_user_lang = lambda user: "en"  # type: ignore[attr-defined]

	utils_module = types.ModuleType("frappe.utils")

	def flt(value, precision=None):
		try:
			number = float(value or 0)
		except (TypeError, ValueError):
			number = 0.0
		return round(number, precision) if precision is not None else number

	utils_module.flt = flt  # type: ignore[attr-defined]

	def cint(value, default=0):
		try:
			return int(value)
		except (TypeError, ValueError):
			try:
				return int(float(value))
			except (TypeError, ValueError):
				return default

	# These mirror frappe.utils.getdate / get_time closely enough for the code under test.
	def getdate(value):
		if isinstance(value, datetime.datetime):
			return value.date()
		if isinstance(value, datetime.date):
			return value
		return datetime.date.fromisoformat(str(value).strip()[:10])

	def get_time(value):
		if isinstance(value, datetime.datetime):
			return value.time()
		if isinstance(value, datetime.time):
			return value
		if isinstance(value, datetime.timedelta):
			return (datetime.datetime.min + value).time()
		return datetime.time.fromisoformat(str(value).strip())

	def get_datetime(value):
		if isinstance(value, datetime.datetime):
			return value
		if isinstance(value, datetime.date):
			return datetime.datetime.combine(value, datetime.time())
		return datetime.datetime.fromisoformat(str(value).strip())

	def strip(value, chars=None):
		return (value or "").replace("\ufeff", "").replace("\u200b", "").strip(chars)

	def unique(values):
		seen = set()
		return [value for value in values if not (value in seen or seen.add(value))]

	utils_module.cint = cint  # type: ignore[attr-defined]
	utils_module.getdate = getdate  # type: ignore[attr-defined]
	utils_module.get_time = get_time  # type: ignore[attr-defined]
	utils_module.get_datetime = get_datetime  # type: ignore[attr-defined]
	utils_module.strip = strip  # type: ignore[attr-defined]
	utils_module.unique = unique  # type: ignore[attr-defined]
	utils_module.now_datetime = datetime.datetime.now  # type: ignore[attr-defined]
	utils_module.now = datetime.datetime.now  # type: ignore[attr-defined]
	utils_module.get_system_timezone = lambda: "UTC"  # type: ignore[attr-defined]

	user_module = types.ModuleType("frappe.utils.user")
	user_module.get_users_with_role = lambda role: []  # type: ignore[attr-defined]
	utils_module.user = user_module  # type: ignore[attr-defined]
	module.utils = utils_module  # type: ignore[attr-defined]

	model_module = types.ModuleType("frappe.model")
	document_module = types.ModuleType("frappe.model.document")

	class Document:
		def __init__(self, *args, **kwargs):
			pass

	document_module.Document = Document  # type: ignore[attr-defined]
	model_module.document = document_module  # type: ignore[attr-defined]
	module.model = model_module  # type: ignore[attr-defined]

	# Minimal werkzeug stand-in: the exporter module imports Response at import time.
	werkzeug_module = types.ModuleType("werkzeug")
	wrappers_module = types.ModuleType("werkzeug.wrappers")

	class Response:
		def __init__(self, *args, **kwargs):
			self.args = args
			self.kwargs = kwargs

	wrappers_module.Response = Response  # type: ignore[attr-defined]
	werkzeug_module.wrappers = wrappers_module  # type: ignore[attr-defined]

	# Make available to imports
	monkeypatch.setitem(sys.modules, "frappe", module)
	monkeypatch.setitem(sys.modules, "frappe.translate", translate_module)
	monkeypatch.setitem(sys.modules, "frappe.utils", utils_module)
	monkeypatch.setitem(sys.modules, "frappe.utils.user", user_module)
	monkeypatch.setitem(sys.modules, "frappe.model", model_module)
	monkeypatch.setitem(sys.modules, "frappe.model.document", document_module)
	monkeypatch.setitem(sys.modules, "werkzeug", werkzeug_module)
	monkeypatch.setitem(sys.modules, "werkzeug.wrappers", wrappers_module)
	return module


@pytest.fixture
def fake_pymssql(monkeypatch: pytest.MonkeyPatch):
	"""Inject a minimal fake `pymssql` module with Error base class."""
	module = types.ModuleType("pymssql")

	class Error(Exception):
		pass

	class OperationalError(Error):
		pass

	class InterfaceError(Error):
		pass

	module.Error = Error
	module.OperationalError = OperationalError
	module.InterfaceError = InterfaceError

	def connect(*args, **kwargs):
		raise NotImplementedError("override pymssql.connect in your test")

	module.connect = connect

	# Provide placeholder types used in annotations
	class Connection:  # pragma: no cover - placeholder for type hints
		...

	class Cursor:  # pragma: no cover - placeholder for type hints
		...

	module.Connection = Connection
	module.Cursor = Cursor

	monkeypatch.setitem(sys.modules, "pymssql", module)
	return module


class FakeCursor:
	"""A minimal DB-API-like cursor for tests."""

	def __init__(
		self,
		rows: Iterable[Any] | None = None,
		rowcount: int | None = None,
		execute_error: BaseException | None = None,
		fetchall_error: BaseException | None = None,
	) -> None:
		self._rows = list(rows) if rows is not None else []
		self._rowcount = rowcount if rowcount is not None else len(self._rows)
		self._execute_error = execute_error
		self._fetchall_error = fetchall_error
		self.executed_command: str | None = None
		self.executed_params: list[Any] | tuple[Any, ...] | None = None
		self.close_count = 0

	# Context manager support
	def __enter__(self) -> FakeCursor:
		return self

	def __exit__(self, exc_type, exc, tb) -> None:
		return None

	def close(self) -> None:
		self.close_count += 1

	# DB-API surface used by code under test
	def execute(self, command: str, params: Iterable[Any] | None = None) -> None:
		self.executed_command = command
		if params is not None:
			self.executed_params = list(params)
		if self._execute_error:
			raise self._execute_error

	def fetchall(self):
		if self._fetchall_error:
			raise self._fetchall_error
		return list(self._rows)

	@property
	def rowcount(self) -> int:
		return self._rowcount


class FakeConnection:
	"""Connection that returns a configurable FakeCursor for each call."""

	def __init__(
		self,
		*,
		rows: Iterable[Any] | None = None,
		rowcount: int | None = None,
		execute_error: BaseException | None = None,
		fetchall_error: BaseException | None = None,
	) -> None:
		self._rows = rows
		self._rowcount = rowcount
		self._execute_error = execute_error
		self._fetchall_error = fetchall_error
		self.last_cursor: FakeCursor | None = None
		self.cursors: list[FakeCursor] = []
		self.commit_count = 0
		self.rollback_count = 0
		self.close_count = 0

	def commit(self) -> None:
		self.commit_count += 1

	def rollback(self) -> None:
		self.rollback_count += 1

	def close(self) -> None:
		self.close_count += 1

	def cursor(self) -> FakeCursor:
		cur = FakeCursor(
			rows=self._rows,
			rowcount=self._rowcount,
			execute_error=self._execute_error,
			fetchall_error=self._fetchall_error,
		)
		self.last_cursor = cur
		self.cursors.append(cur)
		return cur


@pytest.fixture
def fake_connection_factory() -> Callable[..., FakeConnection]:
	"""Factory fixture to create a FakeConnection with desired behavior."""

	def _factory(**kwargs: Any) -> FakeConnection:
		return FakeConnection(**kwargs)

	return _factory
