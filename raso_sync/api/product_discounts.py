"""Form helpers for RASO Product Discount of live preview and link autocomplete."""

import frappe
from frappe import _
from frappe.utils import cint

from raso_sync.utils.product_discounts import (
	barcode_base_prices,
	barcodes_for_items,
	build_examples,
	build_rows,
	collect_issues,
)


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def uoms_with_barcodes(doctype, txt, searchfield, start, page_len, filters):
	"""Link query for the child UOM field: only UOMs the item is actually sold in."""
	item_code = (filters or {}).get("item_code")
	if not item_code:
		return []

	return frappe.db.sql(
		"""
		SELECT DISTINCT ib.uom, ib.uom
		FROM `tabItem Barcode` ib
		WHERE ib.parent = %(item_code)s
			AND ib.uom IS NOT NULL
			AND ib.uom != ''
			AND ib.uom LIKE %(txt)s
		ORDER BY ib.uom
		LIMIT %(start)s, %(page_len)s
	""",
		{
			"item_code": item_code,
			"txt": f"%{txt or ''}%",
			"start": cint(start),
			"page_len": cint(page_len) or 20,
		},
	)


@frappe.whitelist()
def get_preview(data):
	"""Return validation messages and worked examples for a campaign."""
	doc = frappe.parse_json(data) if isinstance(data, str) else data
	if not isinstance(doc, dict):
		frappe.throw(_("A campaign document is required."))

	barcodes = barcodes_for_items([row.get("item_code") for row in doc.get("items") or []])
	issues = collect_issues(doc, barcodes)

	try:
		rows = build_rows(doc, barcodes)
	except ValueError as error:
		return {"issues": issues, "examples": [], "error": str(error)}

	prices = barcode_base_prices([row["ProductCode"] for row in rows if row["Type"] != "8"])
	return {"issues": issues, "examples": build_examples(doc, rows, prices)}
