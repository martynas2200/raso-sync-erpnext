"""RASO Employee Mapping registry: code/sales-person lookups, 1:1 guards, row creation."""

import frappe
from frappe import _

MAPPING_DOCTYPE = "RASO Employee Mapping"
SETTINGS_DOCTYPE = "RASO Sync Settings"
MAPPING_FIELD = "employee_mappings"


def get_mapping_rows():
	return frappe.get_all(
		MAPPING_DOCTYPE,
		fields=["name", "raso_employee_code", "sales_person"],
	)


def get_sales_person_for_employee(employee):
	return frappe.db.get_value("Sales Person", {"employee": employee}, "name")


def get_mapping_for_employee(employee):
	sales_person = get_sales_person_for_employee(employee)
	if not sales_person:
		return None

	for row in get_mapping_rows():
		if row.get("sales_person") == sales_person:
			return row
	return None


def get_mapping_for_code(code):
	for row in get_mapping_rows():
		if row.get("raso_employee_code") == code:
			return row
	return None


def ensure_sales_person(employee, sales_person=None):
	"""Return the Employee's Sales Person, creating or linking it when necessary."""
	existing = get_sales_person_for_employee(employee)
	if existing:
		if sales_person and sales_person != existing:
			frappe.throw(_("Employee {0} is already linked to Sales Person {1}.").format(employee, existing))
		return existing

	if not sales_person:
		sales_person = (frappe.db.get_value("Employee", employee, "employee_name") or "").strip()
		if not sales_person:
			frappe.throw(_("Missing Employee Name for {0}. Cannot create Sales Person.").format(employee))
		if frappe.db.exists("Sales Person", sales_person):
			frappe.throw(
				_(
					"A Sales Person named {0} already exists and belongs to another employee. "
					"Select it in the Sales Person field or fix this inconsistency by editing the existing Sales Person instead."
				).format(sales_person)
			)
		return (
			frappe.get_doc(
				{
					"doctype": "Sales Person",
					"sales_person_name": sales_person,
					"employee": employee,
					"is_group": 0,
					"enabled": 1,
				}
			)
			.insert(ignore_permissions=True)
			.name
		)

	# Checks before linking an existing one
	doc = frappe.get_doc("Sales Person", sales_person)
	if doc.is_group:
		frappe.throw(
			_("Sales Person {0} is a group, please select a different Sales Person.").format(sales_person)
		)
	if doc.employee and doc.employee != employee:
		frappe.throw(
			_("Sales Person {0} is already linked to Employee {1}.").format(sales_person, doc.employee)
		)
	if not doc.employee:
		doc.employee = employee
		doc.save(ignore_permissions=True)
	return doc.name


def assert_mapping_is_free(employee, code, sales_person):
	"""Reject a code/sales-person pair that is already taken: the mapping is 1:1."""
	for row in get_mapping_rows():
		row_code = row.get("raso_employee_code")
		row_sales_person = row.get("sales_person")

		if row_code == code and row_sales_person != sales_person:
			frappe.throw(
				_("RASO code {0} is already mapped to Sales Person {1}. Pick a different code.").format(
					code, row_sales_person
				)
			)

		if row_sales_person == sales_person and row_code != code:
			frappe.throw(
				_("Employee {0} / Sales Person {1} is already passed to RASO as code {2}.").format(
					employee, sales_person, row_code
				)
			)


def append_mapping(code, sales_person):
	"""Append the child row directly: saving the Single would rebuild scheduler jobs."""
	settings = frappe.get_doc(SETTINGS_DOCTYPE)
	next_idx = max([row.idx or 0 for row in settings.get(MAPPING_FIELD) or []] or [0]) + 1

	frappe.get_doc(
		{
			"doctype": MAPPING_DOCTYPE,
			"parent": SETTINGS_DOCTYPE,
			"parenttype": SETTINGS_DOCTYPE,
			"parentfield": MAPPING_FIELD,
			"idx": next_idx,
			"raso_employee_code": code,
			"sales_person": sales_person,
		}
	).insert(ignore_permissions=True)
