import functools
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from typing import ClassVar

import frappe
import pymssql

from ..utils.app_logging import get_logger
from ..utils.system_notifications import clear_server_unavailable_notification_mark
from .exceptions import RASOServerUnavailableError

logger = get_logger("raso_sync.db")

DEFAULT_LOGIN_TIMEOUT = 60
INTERACTIVE_LOGIN_TIMEOUT = 10


@dataclass(frozen=True)
class MSSQLConfig:
	host: str
	user: str
	password: str
	database: str
	port: int = 1433
	encryption: str = "request"
	login_timeout: int = DEFAULT_LOGIN_TIMEOUT


class MSSQLConnection:
	def __init__(self, config: MSSQLConfig):
		self.host = config.host
		self.user = config.user
		self.password = config.password
		self.database = config.database
		self.port = config.port
		self.encryption = config.encryption
		self.login_timeout = config.login_timeout
		self._connection: pymssql.Connection | None = None
		self._is_connected = False
		# Number of job-scoped sessions currently using this connection
		self._session_depth = 0

	def _connect(self) -> pymssql.Connection:
		try:
			logger.info(
				f"Opening MSSQL connection to host={self.host}, port={self.port}, "
				f"database={self.database}, user={self.user}, encryption={self.encryption}"
			)
			conn = pymssql.connect(
				server=self.host,
				user=self.user,
				password=self.password,
				database=self.database,
				port=self.port,
				encryption=self.encryption,
				as_dict=True,  # Return results as dictionaries
				autocommit=True,
				login_timeout=self.login_timeout,
			)
			self._is_connected = True

			self._update_sync_status(is_running=True)

			logger.info(f"Connected to MSSQL database at {self.host}:{self.port}/{self.database}")
			return conn
		except pymssql.OperationalError as e:
			# Server unreachable or connection timed out
			self._is_connected = False
			self._update_sync_status(is_running=False)
			frappe.log_error("RASO DB Connection", f"MSSQL Server Unavailable/Timeout: {e!s}")
			raise RASOServerUnavailableError(
				f"Database connection failed (server unavailable or timed out): {e!s}"
			) from e
		except pymssql.Error as e:
			self._is_connected = False
			self._update_sync_status(is_running=False)
			frappe.log_error("RASO DB Connection", f"MSSQL Connection Error: {e!s}")
			raise frappe.ValidationError(f"Database connection failed: {e!s}") from e

	def connect(self) -> pymssql.Connection:
		if self._connection is None or not self._is_connected:
			self._connection = self._connect()
		return self._connection

	def close(self):
		if self._connection is not None:
			try:
				self._connection.close()
				logger.info("Database connection closed")
			except pymssql.Error as e:
				logger.warning(f"Error closing connection: {e!s}")
			finally:
				self._connection = None
				self._is_connected = False

				clear_server_unavailable_notification_mark()
				self._update_sync_status(is_running=False)

	def is_connected(self) -> bool:
		return self._is_connected and self._connection is not None

	@staticmethod
	def _update_sync_status(is_running: bool):
		frappe.publish_realtime("raso_sync_status_update", {"is_running": is_running})

	@contextmanager
	def cursor(self):
		"""
		Context manager for one database statement.
		The connection is in autocommit mode.
		Stored procedures manage their own transactions and are atomic per call.
		"""
		conn = self.connect()
		cursor = conn.cursor()
		try:
			yield cursor
		except Exception as e:
			logger.error(f"Cursor operation error: {e!s}")
			raise
		finally:
			cursor.close()
			# if cursor used WITHOUT a session, like manual.test_connection
			if self._session_depth <= 0:
				self.close()

	def __del__(self):
		connection = getattr(self, "_connection", None)
		if connection is not None:
			try:
				connection.close()
			except Exception:
				pass


class MSSQLConnectionManager:
	"""
	Per-site connection manager for MSSQL.
	Ensures only one connection per Frappe site to prevent connection conflicts.
	"""

	_connections: ClassVar[dict[str, MSSQLConnection]] = {}
	_interactive: ClassVar[ContextVar[MSSQLConnection | None]] = ContextVar(
		"raso_sync_interactive_connection", default=None
	)

	@staticmethod
	def _get_site_key() -> str:
		return frappe.local.site if hasattr(frappe.local, "site") else "default"

	@staticmethod
	def get_connection() -> MSSQLConnection:
		"""
		Get the connection for the current site.

		Inside interactive_connection() that request's own short-timeout connection wins; otherwise one connection per site is created and cached, which is what job workers reuse through @mssql_session.
		"""
		override = MSSQLConnectionManager._interactive.get()
		if override is not None:
			return override

		return MSSQLConnectionManager._cached_connection()

	@staticmethod
	def _cached_connection() -> MSSQLConnection:
		"""Cached per-site connection reused by job workers"""
		site_key = MSSQLConnectionManager._get_site_key()

		# Return existing connection if available
		if site_key in MSSQLConnectionManager._connections:
			conn = MSSQLConnectionManager._connections[site_key]
			if conn.is_connected() or conn._session_depth > 0:
				return conn
			else:
				# Connection was closed, remove it
				del MSSQLConnectionManager._connections[site_key]

		connection = MSSQLConnectionManager.new_connection()

		MSSQLConnectionManager._connections[site_key] = connection
		logger.info(f"Created new MSSQL connection for site: {site_key}")

		return connection

	@staticmethod
	def _create_connection(config: MSSQLConfig, login_timeout: int | None = None) -> MSSQLConnection:
		if login_timeout is not None:
			config = replace(config, login_timeout=login_timeout)
		return MSSQLConnection(config)

	@staticmethod
	def new_connection(login_timeout: int | None = None) -> MSSQLConnection:
		"""Create a connection instance that is NOT registered in the per-site cache."""
		return MSSQLConnectionManager._create_connection(
			MSSQLConnectionManager._get_config_from_settings(), login_timeout=login_timeout
		)

	@staticmethod
	def _get_config_from_settings() -> MSSQLConfig:
		try:
			settings_doc = frappe.get_doc("RASO Sync Settings")
		except frappe.DoesNotExistError:
			raise frappe.ValidationError(
				"RASO Sync Settings document not found. Please create and configure it."
			) from None

		# Validate required fields
		required_fields = {
			"ip": "Server IP Address",
			"database_username": "Database Username",
			"database_password": "Database Password",
			"database_name": "Database Name",
		}

		missing_fields = []
		for field, label in required_fields.items():
			if not getattr(settings_doc, field, None):
				missing_fields.append(label)

		if missing_fields:
			raise frappe.ValidationError(
				f"Missing required MSSQL configuration fields: {', '.join(missing_fields)}"
			)

		return MSSQLConfig(
			host=settings_doc.ip,
			user=settings_doc.database_username,
			password=settings_doc.get_password("database_password"),
			database=settings_doc.database_name,
			port=settings_doc.port or 1433,
			encryption=settings_doc.encryption or "request",
		)

	@staticmethod
	def close_connection(site_key: str | None):
		if site_key is None:
			site_key = MSSQLConnectionManager._get_site_key()

		if site_key in MSSQLConnectionManager._connections:
			MSSQLConnectionManager._connections[site_key].close()
			del MSSQLConnectionManager._connections[site_key]
			logger.info(f"Closed MSSQL connection for site: {site_key}")

	@staticmethod
	def close_all():
		for site_key in list(MSSQLConnectionManager._connections.keys()):
			MSSQLConnectionManager.close_connection(site_key)
		logger.info("All MSSQL connections closed")

	@staticmethod
	def reset():
		MSSQLConnectionManager.close_all()
		MSSQLConnectionManager._connections.clear()

	@staticmethod
	@contextmanager
	def session():
		"""Job-scoped connection session for the current site.

		Reuses a single MSSQL connection and keeps it alive for the duration of the block.

		Prefer the @mssql_session decorator on the enqueued job workers.
		"""
		site_key = MSSQLConnectionManager._get_site_key()
		connection = MSSQLConnectionManager._cached_connection()
		# NOTE: No eager connect

		connection._session_depth += 1
		try:
			yield connection
		finally:
			connection._session_depth -= 1
			# Only the outermost session is responsible for closing.
			if connection._session_depth <= 0:
				MSSQLConnectionManager.close_connection(site_key)


def mssql_session(func):
	"""Decorator that runs a job worker within a single MSSQL connection session."""

	@functools.wraps(func)
	def wrapper(*args, **kwargs):
		with MSSQLConnectionManager.session():
			return func(*args, **kwargs)

	return wrapper


@contextmanager
def interactive_connection(login_timeout: int = INTERACTIVE_LOGIN_TIMEOUT):
	"""Scope one synchronous web request to its own short-timeout connection."""
	connection = MSSQLConnectionManager.new_connection(login_timeout=login_timeout)
	token = MSSQLConnectionManager._interactive.set(connection)
	try:
		yield connection
	finally:
		MSSQLConnectionManager._interactive.reset(token)
		connection.close()
