import functools
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, ClassVar

import frappe
import pymssql

from ..utils.app_logging import get_logger
from ..utils.system_notifications import clear_server_unavailable_notification_mark
from .exceptions import RASOServerUnavailableError

logger = get_logger("raso_sync.db")

DEFAULT_LOGIN_TIMEOUT = 60
INTERACTIVE_LOGIN_TIMEOUT = 10


class MSSQLConnection:
	"""
	Manages a single MSSQL connection.
	Uses context managers for safe cursor operations.
	"""

	def __init__(
		self,
		host: str,
		user: str,
		password: str,
		database: str,
		port: int = 1433,
		encryption: str = "request",
		login_timeout: int = DEFAULT_LOGIN_TIMEOUT,
	):
		"""
		Initialize connection configuration.
		"""
		self.host = host
		self.user = user
		self.password = password
		self.database = database
		self.port = port
		self.encryption = encryption
		self.login_timeout = login_timeout
		self._connection: pymssql.Connection | None = None
		self._is_connected = False
		# Number of job-scoped sessions currently using this connection
		self._session_depth = 0

	def _connect(self) -> pymssql.Connection:
		"""
		Create a new MSSQL connection.

		Returns:
		    pymssql.Connection: Active database connection

		Raises:
		    frappe.ValidationError: If connection fails
		"""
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
		"""
		Get or create an active connection.

		Returns:
		    pymssql.Connection: Active database connection
		"""
		if self._connection is None or not self._is_connected:
			self._connection = self._connect()
		return self._connection

	def close(self):
		"""Close the active connection if it exists."""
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
		"""Check if connection is active."""
		return self._is_connected and self._connection is not None

	@staticmethod
	def _update_sync_status(is_running: bool):
		"""
		Send a real-time notification to the front-end about the synchronisation status.
		"""
		frappe.publish_realtime("raso_sync_status_update", {"is_running": is_running})

	@contextmanager
	def cursor(self):
		"""
		Context manager for database cursor operations.
		Automatically handles commit/rollback and cursor cleanup.

		Yields:
		    pymssql.Cursor: Database cursor

		Example:
		    with connection.cursor() as cursor:
		        cursor.execute("SELECT * FROM table")
		        results = cursor.fetchall()
		"""
		conn = self.connect()
		cursor = conn.cursor()
		try:
			yield cursor
			conn.commit()
		except Exception as e:
			conn.rollback()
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
		"""
		Get unique key for current Frappe site.

		Returns:
		    str: Site identifier
		"""
		return frappe.local.site if hasattr(frappe.local, "site") else "default"

	@staticmethod
	def get_connection() -> MSSQLConnection:
		"""
		Get the connection for the current site.

		Inside interactive_connection() that request's own short-timeout connection wins; otherwise one connection per site is created and cached, which is what job workers reuse through @mssql_session.

		Returns:
		    MSSQLConnection: Connection instance for current site

		Raises:
		    frappe.ValidationError: If configuration is invalid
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
	def _create_connection(config: dict[str, Any], login_timeout: int | None = None) -> MSSQLConnection:
		"""Build a connection instance from settings config, without caching it."""
		return MSSQLConnection(
			host=config["host"],
			user=config["user"],
			password=config["password"],
			database=config["database"],
			port=config.get("port", 1433),
			encryption=config.get("encryption", "request"),
			login_timeout=(
				login_timeout
				if login_timeout is not None
				else config.get("login_timeout", DEFAULT_LOGIN_TIMEOUT)
			),
		)

	@staticmethod
	def new_connection(login_timeout: int | None = None) -> MSSQLConnection:
		"""Create a connection instance that is NOT registered in the per-site cache.

		Raises:
		    frappe.ValidationError: If configuration is invalid
		"""
		return MSSQLConnectionManager._create_connection(
			MSSQLConnectionManager._get_config_from_settings(), login_timeout=login_timeout
		)

	@staticmethod
	def _get_config_from_settings() -> dict[str, Any]:
		"""
		Retrieve MSSQL configuration from Frappe settings.

		Returns:
		    dict: Configuration dictionary

		Raises:
		    frappe.ValidationError: If settings are not properly configured
		"""
		try:
			settings_doc = frappe.get_doc("RASO Sync Settings")
		except frappe.DoesNotExistError:
			raise frappe.ValidationError(
				"RASO Sync Settings document not found. Please create and configure it."
			)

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

		config = {
			"host": settings_doc.ip,
			"user": settings_doc.database_username,
			"password": settings_doc.get_password("database_password"),
			"database": settings_doc.database_name,
			"port": settings_doc.port or 1433,
			"encryption": settings_doc.encryption or "request",
		}

		return config

	@staticmethod
	def close_connection(site_key: str | None):
		"""
		Close connection for specific site or current site.

		Args:
		    site_key: Site identifier (uses current site if None)
		"""
		if site_key is None:
			site_key = MSSQLConnectionManager._get_site_key()

		if site_key in MSSQLConnectionManager._connections:
			MSSQLConnectionManager._connections[site_key].close()
			del MSSQLConnectionManager._connections[site_key]
			logger.info(f"Closed MSSQL connection for site: {site_key}")

	@staticmethod
	def close_all():
		"""Close all active connections across all sites."""
		for site_key in list(MSSQLConnectionManager._connections.keys()):
			MSSQLConnectionManager.close_connection(site_key)
		logger.info("All MSSQL connections closed")

	@staticmethod
	def reset():
		"""Reset all connections (close and clear)."""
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
