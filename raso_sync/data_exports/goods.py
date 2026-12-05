from typing import NamedTuple
from xml.etree.ElementTree import Element, SubElement

import frappe
from frappe.utils import flt

from raso_sync.data_exports import add_date, format_decimal, parse_date_from, system_today


class BarcodeUomInfo(NamedTuple):
	conversion_factor: float
	base_barcode: str | None
	has_active_price: bool


def _get_barcode_uom_info(item_names, price_list):
	"""Conversion details per (item, uom) for barcode UOMs that differ from the stock UOM.

	The conversion factor drives both the package content and the deposit quantity of a barcode sold in a larger UOM.
	Base barcode and active price only decide whether package
	content is emitted as an existing package price is custom and must not be overridden by multiplication.
	"""
	if not item_names:
		return {}

	rows = frappe.db.sql(
		"""
		SELECT
			ib.parent AS item_code,
			ib.uom AS uom,
			ucd.conversion_factor AS conversion_factor,
			(
				SELECT MIN(base.barcode)
				FROM `tabItem Barcode` base
				WHERE base.parent = ib.parent
					AND base.uom = i.stock_uom
					AND base.barcode IS NOT NULL
					AND base.barcode != ''
			) AS base_barcode,
			EXISTS (
				SELECT 1
				FROM `tabItem Price` ip
				WHERE ip.item_code = ib.parent
					AND ip.uom = ib.uom
					AND ip.selling = 1
					AND (ip.valid_from IS NULL OR ip.valid_from <= %(today)s)
					AND (ip.valid_upto IS NULL OR ip.valid_upto >= %(today)s)
					AND (%(price_list)s IS NULL OR ip.price_list = %(price_list)s)
			) AS has_active_price
		FROM `tabItem Barcode` ib
		INNER JOIN `tabItem` i ON i.name = ib.parent
		LEFT JOIN `tabUOM Conversion Detail` ucd
			ON ucd.parent = ib.parent AND ucd.uom = ib.uom
		WHERE ib.parent IN %(item_names)s
			AND ib.uom IS NOT NULL
			AND ib.uom != i.stock_uom
		GROUP BY ib.parent, ib.uom, ucd.conversion_factor, i.stock_uom
	""",
		{"item_names": tuple(item_names), "today": system_today(), "price_list": price_list or None},
		as_dict=True,
	)

	info = {}
	for row in rows:
		info[(row.get("item_code"), row.get("uom"))] = BarcodeUomInfo(
			conversion_factor=flt(row.get("conversion_factor")),
			base_barcode=row.get("base_barcode"),
			has_active_price=bool(row.get("has_active_price")),
		)
	return info


def goods(full_sync: int = 1, date_from=None, docnames: list[str] | None = None):
	"""
	Returns XML document of Goods (Items) - DataType 3

	Parameters:
	- full_sync: 1 for full sync, 0 for incremental
	- date_from: only documents modified at or after this timestamp
	- docnames: export only these documents

	"""
	root = Element("GoodsSync")
	root.set("FullSync", str(full_sync))

	where_conditions = ["`tabItem`.`docstatus` != 2"]
	params = {}
	date_from = parse_date_from(date_from) if full_sync == 0 else None
	if date_from:
		where_conditions.append("`tabItem`.`modified` >= %(modified)s")
		params["modified"] = date_from.strftime("%Y-%m-%d %H:%M:%S")

	if docnames:
		where_conditions.append("`tabItem`.`name` IN %(docnames)s")
		params["docnames"] = tuple(docnames)

	where_clause = " AND ".join(where_conditions)
	# GROUP_CONCAT to get all tax templates assigned to the item in case of multiple assignments.
	sql = f"""
        SELECT
            `tabItem`.`name`,
            `tabItem`.`item_code`,
            `tabItem`.`item_name`,
            `tabItem`.`stock_uom`,
            `tabItem`.`description`,
            `tabItem`.`disabled`,
            `tabItem`.`modified`,
            `tabItem`.`deposit_package_count`,
            `tabItem Barcode`.`barcode`,
            `tabItem Barcode`.`uom`,
            `tabItem Group`.`pos_department_no`,
            `tabItem Group`.`is_refundable`,
            `tabItem Group`.`raso_id`,
            GROUP_CONCAT(DISTINCT `tabItem Tax`.`item_tax_template`) as item_tax_templates
        FROM `tabItem`
        INNER JOIN `tabItem Barcode` ON `tabItem`.`name` = `tabItem Barcode`.`parent`
        LEFT JOIN `tabItem Group` ON `tabItem`.`item_group` = `tabItem Group`.`name`
        LEFT JOIN `tabItem Tax` ON `tabItem`.`name` = `tabItem Tax`.`parent`
		WHERE {where_clause}
        GROUP BY `tabItem Barcode`.`barcode`
    """

	results = frappe.db.sql(sql, params, as_dict=True)

	settings = frappe.get_single("RASO Sync Settings")
	deposit_package_item = settings.get("deposit_package_item")
	deposit_barcode = None
	if deposit_package_item:
		deposit_barcode = frappe.db.get_value("Item Barcode", {"parent": deposit_package_item}, "barcode")
	tax_template_vat_map = {}
	if settings.get("item_tax_template_mappings"):
		for mapping in settings.get("item_tax_template_mappings"):
			tax_template = mapping.get("item_tax_template")
			vat_code = mapping.get("fiscal_vat_code")
			if tax_template and vat_code:
				# extract just the number from "1 (A)" format
				vat_code_num = vat_code.split()[0]
				tax_template_vat_map[tax_template] = vat_code_num

	barcode_uom_items = {
		row.get("name")
		for row in results
		if row.get("name") and row.get("uom") and row.get("uom") != row.get("stock_uom")
	}
	barcode_uom_info = _get_barcode_uom_info(barcode_uom_items, settings.get("price_list"))

	for row in results:
		if row.get("disabled") and full_sync == 1:
			continue

		goods_elem = SubElement(root, "Goods")
		uom_info = barcode_uom_info.get((row.get("name"), row.get("uom")))
		is_package = (
			uom_info
			and uom_info.base_barcode
			and uom_info.conversion_factor > 1
			and not uom_info.has_active_price
		)

		SubElement(goods_elem, "Code").text = (row.get("barcode") or "").strip()
		SubElement(goods_elem, "VCode").text = row.get("item_code", "")

		# NOTE: requires truncation to 80 characters for RASO compatibility
		item_name_text = row.get("item_name", "") or row.get("item_code", "")

		if is_package:
			item_name_text = (
				f"{row.get('uom', '').upper()} {format_decimal(uom_info.conversion_factor)}x {item_name_text}"
			)

		SubElement(goods_elem, "Name").text = item_name_text[:80]

		# determine VAT code from tax template mapping or use default
		vat_code = "1"
		item_tax_templates = (row.get("item_tax_templates") or "").split(",")
		for tax_template in item_tax_templates:
			if tax_template in tax_template_vat_map:
				vat_code = tax_template_vat_map[tax_template]
				break

		SubElement(goods_elem, "VatCode").text = vat_code
		SubElement(goods_elem, "Unit").text = row.get("uom") or row.get("stock_uom", "")

		# if is_package:
		# 	SubElement(goods_elem, "PackageContentBarcode").text = uom_info.base_barcode.zfill(13)
		# 	SubElement(goods_elem, "PackageContentQty").text = format_decimal(uom_info.conversion_factor)

		# ! If the customer buys a package of 4 bottles, and an additional 1 separate nos, upon scanning a single nos, instead of total 5 items, the UI says 20 nos, this is a bug on their side.
		# Keeping these attributes disabled while config 207 = 1 (ar skanuojant tą pačią vienetinę prekę iš eilės, sumuoti tos prekės kiekį?)
		# We derive package price anyways as POS complains that no price is set for the package

		SubElement(goods_elem, "ExtraInfo").text = str(row.get("raso_id") or "1")
		SubElement(goods_elem, "Refundable").text = "1" if row.get("is_refundable") else "0"
		if row.get("pos_department_no") and row.get("pos_department_no") != 0:
			SubElement(goods_elem, "DepNo").text = str(row.get("pos_department_no", 1))

		deposit_count = row.get("deposit_package_count") or 0
		if deposit_count > 0 and deposit_barcode:
			# deposit_package_count is defined per stock UOM,
			# so a package barcode holds conversion_factor times as many deposits.
			multiplier = uom_info.conversion_factor if uom_info and uom_info.conversion_factor > 0 else 1
			SubElement(goods_elem, "ExtraQty").text = format_decimal(deposit_count * multiplier)
			SubElement(goods_elem, "ExtraCode").text = deposit_barcode

		if row.get("description"):
			SubElement(goods_elem, "Text").text = row.get("description", "")

		SubElement(goods_elem, "CommentRequired").text = "0"
		SubElement(goods_elem, "IsWeighing").text = (
			"1" if row.get("stock_uom") and "kg" in row.get("stock_uom", "").lower() else "0"
		)  # TODO unit setting
		SubElement(goods_elem, "Enabled").text = "0" if row.get("disabled") else "1"
		SubElement(goods_elem, "ChangePriceManually").text = "0"
		add_date(goods_elem, row.get("modified"), "EditDate")

	return root
