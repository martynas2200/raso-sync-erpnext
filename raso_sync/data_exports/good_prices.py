from dataclasses import dataclass
from datetime import date, datetime
from xml.etree.ElementTree import Element, SubElement

import frappe

from raso_sync.data_exports import add_date, parse_date_from, system_today


@dataclass(frozen=True)
class PriceQuery:
	"""Filters for :func:`barcode_prices`; only ``price_list`` is required."""

	price_list: str | None
	item_codes: list[str] | None = None
	barcodes: list[str] | None = None
	price_docnames: list[str] | None = None
	modified_since: datetime | None = None
	today: date | None = None


def barcode_prices(query: PriceQuery):
	"""The price the till receives for every barcode right now.

	One row per barcode: the UOM's own active price when it has one, otherwise the
	stock-UOM price multiplied by that UOM's conversion factor. A barcode whose UOM
	has neither gets no row, because the till cannot charge it either.

	An empty ``query.price_list`` yields no rows instead of every selling list's
	prices, because only one list is ever exported.

	Returns rows of ``item_code, barcode, uom, qty, price, modified``.
	"""
	today = query.today or system_today()

	if not query.price_list:
		return []

	params = {"today": today, "price_list": query.price_list}

	direct_filters = [
		"ip.selling = 1",
		"ip.price_list = %(price_list)s",
		"(ip.valid_from IS NULL OR ip.valid_from <= %(today)s)",
		"(ip.valid_upto IS NULL OR ip.valid_upto >= %(today)s)",
		"ib.barcode IS NOT NULL",
	]
	# The derived half is driven by the barcode, so its filters are its own.
	derived_filters = []

	if query.item_codes:
		direct_filters.append("ib.parent IN %(item_codes)s")
		derived_filters.append("AND ib.parent IN %(item_codes)s")
		params["item_codes"] = tuple(query.item_codes)

	if query.barcodes:
		direct_filters.append("ib.barcode IN %(barcodes)s")
		derived_filters.append("AND ib.barcode IN %(barcodes)s")
		params["barcodes"] = tuple(query.barcodes)

	if query.modified_since:
		direct_filters.append("ip.modified >= %(modified)s")
		params["modified"] = query.modified_since.strftime("%Y-%m-%d %H:%M:%S")

	if query.price_docnames:
		direct_filters.append("ip.name IN %(price_docnames)s")
		derived_filters.append(
			"""AND ib.parent IN (
						SELECT ip2.item_code
						FROM `tabItem Price` ip2
						WHERE ip2.name IN %(price_docnames)s
					)"""
		)
		params["price_docnames"] = tuple(query.price_docnames)

	# NOTE: The first subquery is needed in case of multiple valid prices per item/barcode to get the latest one.
	return frappe.db.sql(
		f"""
		SELECT
			item_code,
			barcode,
			uom,
			qty,
			price,
			modified
		FROM (
			SELECT
				u.*,
				ROW_NUMBER() OVER (
					PARTITION BY u.barcode
					ORDER BY u.is_derived, u.valid_from DESC, u.modified DESC
				) AS rn
			FROM (
				SELECT
					ip.price_list_rate AS price,
					ip.item_code,
					ip.packing_unit AS qty,
					ip.modified,
					ip.valid_from,
					ib.uom,
					ib.barcode,
					0 AS is_derived
				FROM `tabItem Price` ip
				INNER JOIN `tabItem Barcode` ib ON ip.item_code = ib.parent AND ip.uom = ib.uom
				WHERE {" AND ".join(direct_filters)}

				UNION ALL

				SELECT
					ROUND(
						(
							SELECT ip.price_list_rate
							FROM `tabItem Price` ip
							WHERE ip.item_code = ib.parent
								AND ip.uom = i.stock_uom
								AND ip.selling = 1
								AND (ip.valid_from IS NULL OR ip.valid_from <= %(today)s)
								AND (ip.valid_upto IS NULL OR ip.valid_upto >= %(today)s)
								AND ip.price_list = %(price_list)s
							ORDER BY ip.valid_from DESC, ip.modified DESC
							LIMIT 1
						) * ucd.conversion_factor,
						2
					) AS price,
					ib.parent AS item_code,
					0 AS qty,
					NULL AS modified,
					NULL AS valid_from,
					ib.uom,
					ib.barcode,
					1 AS is_derived
				FROM `tabItem Barcode` ib
				INNER JOIN `tabItem` i ON i.name = ib.parent
				LEFT JOIN `tabUOM Conversion Detail` ucd
					ON ucd.parent = ib.parent AND ucd.uom = ib.uom
				WHERE ib.barcode IS NOT NULL
					AND ib.barcode != ''
					AND ib.uom IS NOT NULL
					AND ib.uom != ''
					AND ib.uom != i.stock_uom
					AND ucd.conversion_factor > 1
					{" ".join(derived_filters)}
					AND EXISTS (
						SELECT 1
						FROM `tabItem Barcode` base
						WHERE base.parent = ib.parent
							AND base.uom = i.stock_uom
							AND base.barcode IS NOT NULL
							AND base.barcode != ''
					)
					AND NOT EXISTS (
						SELECT 1
						FROM `tabItem Price` ip
						WHERE ip.item_code = ib.parent
							AND ip.uom = ib.uom
							AND ip.selling = 1
							AND (ip.valid_from IS NULL OR ip.valid_from <= %(today)s)
							AND (ip.valid_upto IS NULL OR ip.valid_upto >= %(today)s)
							AND ip.price_list = %(price_list)s
					)
					AND EXISTS (
						SELECT 1
						FROM `tabItem Price` ip
						WHERE ip.item_code = ib.parent
							AND ip.uom = i.stock_uom
							AND ip.selling = 1
							AND (ip.valid_from IS NULL OR ip.valid_from <= %(today)s)
							AND (ip.valid_upto IS NULL OR ip.valid_upto >= %(today)s)
							AND ip.price_list = %(price_list)s
					)
			) u
		) ranked
		WHERE rn = 1
	""",
		params,
		as_dict=True,
	)


def good_prices(full_sync: int = 1, date_from=None, docnames: list[str] | None = None):
	"""
	Returns XML document directly of GoodsPrices (Item Prices) - DataType 4
	ERPNext is the authority for which price applies right now, so rows are always
	sent undated and only prices valid on the current date are exported.

	Barcodes whose UOM has no price of its own are sent with the stock-UOM
	price multiplied by the conversion factor; a barcode keeping its own
	active price is never recomputed.
	"""
	settings = frappe.get_single("RASO Sync Settings")
	shop_no = settings.shop_no or "1"

	date_from = parse_date_from(date_from) if full_sync == 0 else None

	root = Element("GoodsPricesSync")
	root.set("FullSync", str(full_sync))

	for price in barcode_prices(
		PriceQuery(
			price_list=settings.price_list,
			price_docnames=docnames,
			modified_since=date_from,
		)
	):
		_append_price_row(root, shop_no, price)

	return root


def _append_price_row(root, shop_no, row):
	price_elem = SubElement(root, "GoodsPrices")

	SubElement(price_elem, "GoodsCode").text = str(row.get("barcode") or "").strip()
	SubElement(price_elem, "ShopNo").text = shop_no

	#! Do NOT emit DateFrom/DateTo here.
	# RASO routes each DataType to exactly one import procedure, so dated rows in a DataType 4 packet are silently dropped.
	# DataType 7 prices identify a row by goods + shop + qty + DateFrom + DateTo, so changing a validity window inserts a new row and leaves the old one enabled, where overlapping windows resolve to the cheapest price.
	# ERPNext is the authority instead: it decides which price applies today and that single undated row is what we send.

	SubElement(price_elem, "Qty").text = str(row.get("qty", 0))
	SubElement(price_elem, "Price").text = str(row.get("price", 0.0))
	SubElement(price_elem, "Enabled").text = "1"
	add_date(price_elem, row.get("modified"), "EditDate")
