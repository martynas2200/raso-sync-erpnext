"""
Provision RASO POS users from an ERPNext Employee.
"""

import re

import frappe
from frappe import _

from raso_sync.api.exporter import format_xml_response
from raso_sync.data_exports.susers import susers
from raso_sync.db.connection import interactive_connection
from raso_sync.db.exceptions import RASOServerUnavailableError
from raso_sync.employee_mapping import (
	append_mapping,
	assert_mapping_is_free,
	ensure_sales_person,
	get_mapping_for_code,
	get_mapping_for_employee,
	get_sales_person_for_employee,
)
from raso_sync.tasks.send import insert_to_raso

RASO_USER_DATA_TYPE = 9
MAX_PASSWORD_BYTES = 31
CODE_PATTERN = re.compile(r"^[1-9]\d*$")


def validate_password(password):
	if not password:
		frappe.throw(_("A POS password is required."))

	size = len(password.encode("utf-8"))
	if size > MAX_PASSWORD_BYTES:
		frappe.throw(_("This password is too long for RASO."))


@frappe.whitelist()
def check_raso_mapping(employee, code=None):
	"""
	Advisory pre-flight for the dialog; the authoritative checks run on send.
	"""
	frappe.has_permission("Employee", "read", doc=employee, throw=True)

	payload = {
		"employee": employee,
		"sales_person": get_sales_person_for_employee(employee),
		"already_provisioned": None,
		"code_owner": None,
		"code_status": "free",
	}

	mapping = get_mapping_for_employee(employee)
	if mapping:
		payload["already_provisioned"] = {
			"raso_user_code": mapping.get("raso_employee_code"),
			"sales_person": mapping.get("sales_person"),
		}

	code = str(code).strip() if code is not None else None
	owner = get_mapping_for_code(code)
	if owner:
		payload["code_owner"] = {
			"raso_user_code": owner.get("raso_employee_code"),
			"sales_person": owner.get("sales_person"),
		}
		is_own_code = bool(mapping) and owner.get("name") == mapping.get("name")
		payload["code_status"] = "own" if is_own_code else "taken"

	return payload


@frappe.whitelist(methods=["POST"])
def pass_employee_to_raso(
	employee,
	code,
	password,
	group_code="D1",
	sales_person=None,
	first_name=None,
	last_name=None,
):
	"""Send one Employee to RASO as a POS user."""
	frappe.has_permission("Employee", "write", doc=employee, throw=True)
	employee_doc = frappe.get_doc("Employee", employee)

	if employee_doc.get("status") and employee_doc.get("status") != "Active":
		frappe.throw(
			_("Employee {0} is {1}; only active employees can be passed to RASO.").format(
				employee, employee_doc.get("status")
			)
		)

	code = str(code or "").strip()
	if not CODE_PATTERN.match(code):
		frappe.throw(_("RASO user code must be a positive integer."))

	validate_password(password)

	group_code = (group_code or "").strip()
	if not group_code:
		frappe.throw(_("A RASO user group code is required."))

	name = ((first_name if first_name is not None else employee_doc.get("first_name")) or "").strip()
	surname = ((last_name if last_name is not None else employee_doc.get("last_name")) or "").strip()
	if not name or not surname:
		frappe.throw(_("Both Name and Surname are required; RASO stores them separately."))

	sales_person = ensure_sales_person(employee, sales_person)
	assert_mapping_is_free(employee, code, sales_person)

	xml_payload = format_xml_response(
		susers(
			code=code,
			name=name,
			surname=surname,
			password=password,
			group_code=group_code,
		)
	)
	try:
		with interactive_connection():
			sync_import_id = insert_to_raso(data_type=RASO_USER_DATA_TYPE, sync_data=xml_payload)
	except RASOServerUnavailableError:
		frappe.throw(
			_(
				"The RASO server is unreachable, so the user was not sent. "
				"Nothing was saved; please try again once the server is back."
			)
		)
	except Exception as e:
		frappe.log_error(
			"RASO POS user send failed",
			f"employee={employee}, code={code}, error={e!s}\n\n{frappe.get_traceback()}",
		)
		frappe.throw(_("Failed to send user to RASO. Please check the RASO connection and try again."))

	try:
		append_mapping(code, sales_person)
		frappe.db.commit()
	except Exception:
		frappe.throw(
			_(
				"The user was sent to RASO but the employee mapping could not be saved. "
				"Add RASO code {0} to RASO Sync Settings manually."
			).format(code)
		)

	return {
		"raso_user_code": code,
		"sales_person": sales_person,
		"sync_import_id": sync_import_id,
	}
