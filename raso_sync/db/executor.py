"""
Database procedure executor for running stored procedures with arguments.
Provides type-safe execution and result mapping.
"""

from enum import Enum
from typing import Any
from xml.etree import ElementTree as ET

import frappe
import pymssql

from ..utils.app_logging import get_logger
from .connection import MSSQLConnectionManager

logger = get_logger("raso_sync.db")


class ParameterDirection(str, Enum):
	INPUT = "INPUT"
	OUTPUT = "OUTPUT"
	INOUT = "INOUT"


class ProcedureParameter:
	"""
	Represents a parameter for a stored procedure.
	Handles type conversion and validation.
	"""

	def __init__(
		self,
		name: str,
		value: Any,
		param_type: str = "VARCHAR",
		direction: str | ParameterDirection = ParameterDirection.INPUT,
	):
		self.name = name if name.startswith("@") else f"@{name}"
		self.value = value
		self.param_type = param_type
		self.direction = ParameterDirection(direction)

	def get_declaration(self) -> str:
		return f"{self.name} {self.param_type}"

	def __repr__(self) -> str:
		return f"<Parameter {self.name}={self.value}>"


class ProcedureExecutor:
	def __init__(self, procedure_name: str):
		self.procedure_name = procedure_name
		self.parameters: list[ProcedureParameter] = []
		self.connection = MSSQLConnectionManager.get_connection()

	def add_parameter(
		self,
		name: str,
		value: Any,
		param_type: str = "VARCHAR",
		direction: str | ParameterDirection = ParameterDirection.INPUT,
	) -> "ProcedureExecutor":
		param = ProcedureParameter(name, value, param_type, direction)
		self.parameters.append(param)
		return self

	def add_parameters(self, params: list[dict[str, Any]]) -> "ProcedureExecutor":
		for param in params:
			self.add_parameter(
				name=param["name"],
				value=param["value"],
				param_type=param.get("param_type", "VARCHAR"),
				direction=param.get("direction", ParameterDirection.INPUT),
			)
		return self

	def _build_command(self) -> str:
		param_strings = []
		for param in self.parameters:
			if param.direction == ParameterDirection.INPUT:
				param_strings.append(f"{param.name} = %s")
			else:
				param_strings.append(f"{param.name} {param.param_type} OUTPUT")

		params_str = ", ".join(param_strings) if param_strings else ""

		if params_str:
			return f"EXEC {self.procedure_name} {params_str}"
		else:
			return f"EXEC {self.procedure_name}"

	def _get_input_values(self) -> list[Any]:
		return [
			param.value
			for param in self.parameters
			if param.direction in (ParameterDirection.INPUT, ParameterDirection.INOUT)
		]

	def execute(self) -> dict[str, Any]:
		"""
		Execute the stored procedure.

		Returns:
		    dict: Execution result with keys: success, rows_affected, result_set, message
		"""
		try:
			with self.connection.cursor() as cursor:
				command = self._build_command()
				values = self._get_input_values()

				logger.debug(
					f"Executing procedure: {self.procedure_name} with {len(self.parameters)} parameters"
				)

				if values:
					cursor.execute(command, values)
				else:
					cursor.execute(command)

				# Fetch results if any
				result_set = []
				try:
					result_set = cursor.fetchall()
				except (pymssql.Error, AttributeError):
					# Procedure might not return results
					pass

				rows_affected = cursor.rowcount

				result = {
					"success": True,
					"rows_affected": rows_affected,
					"result_set": result_set,
					"message": f"Procedure executed successfully. Rows affected: {rows_affected}",
				}

				logger.info(f"Procedure {self.procedure_name} executed. Rows affected: {rows_affected}")
				return result

		except pymssql.Error as e:
			error_msg = f"Procedure execution error in {self.procedure_name}: {e!s}"
			logger.error(error_msg)
			frappe.log_error(error_msg, "Procedure Execution")
			raise frappe.ValidationError(error_msg) from e

	def execute_scalar(self) -> Any | None:
		result = self.execute()
		if result["result_set"] and len(result["result_set"]) > 0:
			row = result["result_set"][0]
			if isinstance(row, dict):
				return next(iter(row.values()))
			return row[0]
		return None

	def execute_single_row(self) -> dict[str, Any] | None:
		result = self.execute()
		if result["result_set"] and len(result["result_set"]) > 0:
			return result["result_set"][0]
		return None

	def execute_row_list(self) -> list[dict[str, Any]]:
		result = self.execute()
		return result["result_set"]


class ProcedureBuilder:
	@staticmethod
	def create(procedure_name: str) -> ProcedureExecutor:
		return ProcedureExecutor(procedure_name)

	@staticmethod
	def execute_procedure(procedure_name: str, parameters: dict[str, Any] | None = None) -> dict[str, Any]:
		executor = ProcedureBuilder.create(procedure_name)

		if parameters:
			for name, value in parameters.items():
				# Convert XML elements to string payloads for pymssql
				payload = ET.tostring(value, encoding="unicode") if isinstance(value, ET.Element) else value
				executor.add_parameter(name, payload)

		return executor.execute()
