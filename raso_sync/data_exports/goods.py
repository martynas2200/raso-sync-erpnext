"""GoodsSync - items and barcodes (data type 3)."""

from dataclasses import dataclass
from xml.etree.ElementTree import Element, SubElement

import frappe
from frappe.utils import flt

from raso_sync.data_exports import add_date, format_decimal, parse_date_from, system_today

NAME_MAX_LENGTH = 80
DEFAULT_VAT_CODE = "1"
DEFAULT_EXTRA_INFO = "1"
WEIGHING_UOM_KEYWORDS = ("kg", "kilogr")


@dataclass(frozen=True)
class BarcodeUomInfo:
	"""Conversion details for a barcode whose UOM differs from the item's stock UOM.

	The conversion factor scales the derived price and the deposit quantity of a barcode
	sold in a larger UOM. The base barcode and active price only decide whether the goods
	name is marked as a multi-unit pack.
	"""

	conversion_factor: float
	base_barcode: str | None
	has_active_price: bool

	@property
	def is_package(self) -> bool:
		"""Multi-unit pack: base barcode, more than one stock unit, and no price of its own."""
		return bool(self.base_barcode and self.conversion_factor > 1 and not self.has_active_price)

	@property
	def deposit_multiplier(self) -> float:
		"""``deposit_package_count`` is per stock UOM, so a pack holds this many times as many."""
		return self.conversion_factor if self.conversion_factor > 0 else 1


def get_barcode_uom_info(item_names, price_list):
	"""``(item, uom) -> BarcodeUomInfo`` for barcode UOMs that differ from the stock UOM."""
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
					AND ip.price_list = %(price_list)s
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

	return {
		(row.get("item_code"), row.get("uom")): BarcodeUomInfo(
			conversion_factor=flt(row.get("conversion_factor")),
			base_barcode=row.get("base_barcode"),
			has_active_price=bool(row.get("has_active_price")),
		)
		for row in rows
	}


@dataclass(frozen=True)
class VatCodeMap:
	"""Item Tax Template -> RASO VAT code, from the configured mapping rows.

	The settings store a labelled code (``"1 (A)"``) while the packet carries the bare
	number, so the label is parsed once here. Items with no mapped template fall back
	to ``DEFAULT_VAT_CODE``.
	"""

	by_template: dict[str, str]

	@classmethod
	def from_mappings(cls, mappings) -> "VatCodeMap":
		"""Read the mappings; rows without a template or a code are ignored."""
		by_template = {}
		for mapping in mappings or []:
			template = mapping.get("item_tax_template")
			label = mapping.get("fiscal_vat_code") or ""
			if template and label.split():
				by_template[template] = label.split()[0]
		return cls(by_template)

	def for_item(self, item_tax_templates: str | None) -> str:
		"""VAT code of the first mapped tax template on the item, else the default."""
		for template in (item_tax_templates or "").split(","):
			if template in self.by_template:
				return self.by_template[template]
		return DEFAULT_VAT_CODE


@dataclass(frozen=True)
class GoodsConfig:
	"""Settings-derived values the goods packet needs, read once per export."""

	deposit_barcode: str | None
	vat_codes: VatCodeMap

	@classmethod
	def from_settings(cls, settings) -> "GoodsConfig":
		deposit_barcode = None
		if settings.deposit_package_item:
			deposit_barcode = frappe.db.get_value(
				"Item Barcode", {"parent": settings.deposit_package_item}, "barcode"
			)
		return cls(
			deposit_barcode=deposit_barcode,
			vat_codes=VatCodeMap.from_mappings(settings.item_tax_template_mappings),
		)


def goods(full_sync: int = 1, date_from=None, docnames: list[str] | None = None):
	"""Return the ``GoodsSync`` XML root for DataType 3."""
	date_from = parse_date_from(date_from) if full_sync == 0 else None
	rows = _fetch_goods_rows(modified_since=date_from, docnames=docnames)

	settings = frappe.get_single("RASO Sync Settings")
	config = GoodsConfig.from_settings(settings)
	barcode_uom_info = get_barcode_uom_info(_barcode_uom_items(rows), settings.price_list)

	root = Element("GoodsSync")
	root.set("FullSync", str(full_sync))

	for row in rows:
		if row.get("disabled") and full_sync == 1:
			continue
		_append_goods(root, row, barcode_uom_info.get((row.get("name"), row.get("uom"))), config)

	return root


def _fetch_goods_rows(modified_since=None, docnames=None):
	where_conditions = ["`tabItem`.`docstatus` != 2"]
	params = {}
	if modified_since:
		where_conditions.append("`tabItem`.`modified` >= %(modified)s")
		params["modified"] = modified_since.strftime("%Y-%m-%d %H:%M:%S")
	if docnames:
		where_conditions.append("`tabItem`.`name` IN %(docnames)s")
		params["docnames"] = tuple(docnames)

	where_clause = " AND ".join(where_conditions)
	# GROUP_CONCAT to get all tax templates assigned to the item in case of multiple assignments;
	# ordered so the "first mapped template" picked for the VAT code is deterministic.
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
            GROUP_CONCAT(DISTINCT `tabItem Tax`.`item_tax_template` ORDER BY `tabItem Tax`.`item_tax_template`) as item_tax_templates
        FROM `tabItem`
        INNER JOIN `tabItem Barcode` ON `tabItem`.`name` = `tabItem Barcode`.`parent`
        LEFT JOIN `tabItem Group` ON `tabItem`.`item_group` = `tabItem Group`.`name`
        LEFT JOIN `tabItem Tax` ON `tabItem`.`name` = `tabItem Tax`.`parent`
		WHERE {where_clause}
        GROUP BY `tabItem Barcode`.`barcode`
    """
	return frappe.db.sql(sql, params, as_dict=True)


def _barcode_uom_items(rows):
	"""Item names with at least one barcode in a UOM other than the stock UOM."""
	return {
		row.get("name")
		for row in rows
		if row.get("name") and row.get("uom") and row.get("uom") != row.get("stock_uom")
	}


def _append_goods(root, row, uom_info, config):
	goods_elem = SubElement(root, "Goods")
	_add_goods_name(goods_elem, row, uom_info)
	SubElement(goods_elem, "VatCode").text = config.vat_codes.for_item(row.get("item_tax_templates"))
	SubElement(goods_elem, "Unit").text = row.get("uom") or row.get("stock_uom", "")
	SubElement(goods_elem, "ExtraInfo").text = str(row.get("raso_id") or DEFAULT_EXTRA_INFO)
	SubElement(goods_elem, "Refundable").text = _flag(row.get("is_refundable"))

	department = row.get("pos_department_no")
	if department and department != 0:
		SubElement(goods_elem, "DepNo").text = str(department)

	_add_deposit(goods_elem, row, uom_info, config.deposit_barcode)

	if row.get("description"):
		SubElement(goods_elem, "Text").text = row.get("description")

	SubElement(goods_elem, "CommentRequired").text = "0"
	SubElement(goods_elem, "IsWeighing").text = _flag(_is_weighing_uom(row.get("stock_uom")))
	SubElement(goods_elem, "Enabled").text = _flag(not row.get("disabled"))
	SubElement(goods_elem, "ChangePriceManually").text = "0"
	add_date(goods_elem, row.get("modified"), "EditDate")


def _add_goods_name(goods_elem, row, uom_info):
	SubElement(goods_elem, "Code").text = (row.get("barcode") or "").strip()
	SubElement(goods_elem, "VCode").text = row.get("item_code", "")

	name = row.get("item_name") or row.get("item_code") or ""
	if uom_info and uom_info.is_package:
		name = f"{row.get('uom', '').upper()} {format_decimal(uom_info.conversion_factor)}x {name}"

	# NOTE: requires truncation to 80 characters for RASO compatibility
	SubElement(goods_elem, "Name").text = name[:NAME_MAX_LENGTH]


def _add_deposit(goods_elem, row, uom_info, deposit_barcode):
	deposit_count = row.get("deposit_package_count") or 0
	if deposit_count <= 0 or not deposit_barcode:
		return

	multiplier = uom_info.deposit_multiplier if uom_info else 1
	SubElement(goods_elem, "ExtraQty").text = format_decimal(deposit_count * multiplier)
	SubElement(goods_elem, "ExtraCode").text = deposit_barcode


def _is_weighing_uom(stock_uom):
	return any(keyword in (stock_uom or "").lower() for keyword in WEIGHING_UOM_KEYWORDS)


def _flag(value):
	return "1" if value else "0"
