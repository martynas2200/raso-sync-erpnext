import frappe
from frappe.custom.doctype.custom_field.custom_field import delete_custom_fields
from frappe.custom.doctype.property_setter.property_setter import make_property_setter

from raso_sync.raso_sync.doctype.raso_sync_settings.raso_sync_settings import RASOSyncSettings

RASO_ID_FIELD = "raso_id"
MODULE = "Raso Sync"
RATE_PRECISION = 4
PROPERTY_SETTERS = (
	("Sales Invoice Item", "rate", "precision", str(RATE_PRECISION), "Int"),
	("Item Barcode", "uom", "reqd", "1", "Check"),
)

REMOVABLE_CUSTOM_FIELDS = {
	"Sales Invoice": ["raso_receipt_no"],
	"Item Group": [
		"raso_id",
		"pos_section",
		"pos_department_no",
		"is_refundable",
		"is_visible_in_catalog",
		"column_break_raso",
	],
}


def run_migrations():
	fill_missing_raso_ids()
	recreate_scheduler_jobs()
	ensure_property_setters()


def ensure_property_setters():
	"""Apply the ERPNext-side overrides this app depends on. Idempotent."""
	fill_missing_barcode_uom()

	for doctype, fieldname, property, value, property_type in PROPERTY_SETTERS:
		filters = {"doc_type": doctype, "field_name": fieldname, "property": property}
		if frappe.db.exists("Property Setter", filters):
			continue

		setter = make_property_setter(
			doctype, fieldname, property, value, property_type, validate_fields_for_doctype=False
		)
		frappe.db.set_value("Property Setter", setter.name, "module", MODULE, update_modified=False)
		print(f"Set {doctype}.{fieldname} {property}={value}.")


def fill_missing_barcode_uom():
	"""Give barcodes without a UOM the item's stock UOM."""
	filled = frappe.db.sql(
		"""
		update `tabItem Barcode` ib
		inner join `tabItem` i on i.name = ib.parent
		set ib.uom = i.stock_uom
		where ifnull(ib.uom, '') = '' and ifnull(i.stock_uom, '') != ''
		"""
	)

	if filled:
		frappe.db.commit()
		print(f"Filled UOM from the stock UOM for {filled} Item Barcodes.")


def fill_missing_raso_ids():
	"""Give every Item Group a numeric id; existing values are never renumbered."""
	if not frappe.get_meta("Item Group").has_field(RASO_ID_FIELD):
		return

	rows = frappe.get_all("Item Group", fields=["name", RASO_ID_FIELD], order_by="creation asc")
	values = [str(row.get(RASO_ID_FIELD) or "").strip() for row in rows]
	next_id = max((int(value) for value in values if value.isdigit()), default=0)

	filled = 0
	for row, value in zip(rows, values, strict=True):
		if value:
			continue
		next_id += 1
		frappe.db.set_value("Item Group", row.name, RASO_ID_FIELD, str(next_id), update_modified=False)
		filled += 1

	if filled:
		frappe.db.commit()
		print(f"Filled RASO ID for {filled} Item Groups (last id: {next_id}).")


def recreate_scheduler_jobs():
	"""Recreate scheduler jobs after migration/container rebuild."""
	try:
		settings = RASOSyncSettings.get_settings()
		settings.on_update()
	except Exception as e:
		frappe.log_error(
			"RASO Jobs creation failed during migration", f"Error recreating RASO Sync scheduler jobs: {e!s}"
		)


def remove_app_customizations():
	"""Delete the custom fields and property setters this app owns; runs before uninstall."""
	delete_custom_fields(REMOVABLE_CUSTOM_FIELDS, bypass_hooks=True)

	affected = set(frappe.get_all("Property Setter", {"module": MODULE}, pluck="doc_type"))
	frappe.db.delete("Property Setter", {"module": MODULE})
	for doctype in affected:
		frappe.clear_cache(doctype=doctype)

	frappe.db.commit()
