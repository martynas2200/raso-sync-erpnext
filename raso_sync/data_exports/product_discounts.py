"""DiscountsSync - item and campaign discounts (data type 5)"""

from xml.etree.ElementTree import Element, SubElement

import frappe

from raso_sync.data_exports import add_date
from raso_sync.utils.product_discounts import (
	NAME_MAX_LENGTH,
	barcodes_for_items,
	build_rows,
	with_tombstones,
)

logger = frappe.logger("raso_sync")

CAMPAIGN_FIELDS = (
	"campaign_id",
	"promotion_name",
	"discount_type",
	"store_code",
	"pos_type",
	"card_required",
	"card_type",
	"card_group",
	"date_from",
	"date_to",
	"time_from",
	"time_to",
	"weekdays",
	"quantity",
	"new_price",
	"discount_percent",
	"amount_cap",
	"receipt_text",
	"acode",
	"sent_barcodes",
	"creation",
)


def product_discounts(full_sync: int = 1, date_from=None, docnames: list[str] | None = None):
	"""Return the ``DiscountsSync`` XML root for DataType 5.

	``FullSync`` is always ``0``: at RASO config 65 = 0 a full-sync packet is
	insert-only, and the timestamp ids used here are above the full-sync disable
	cutoff, so a full sync could never switch a campaign off anyway.

	Parameters:
	- full_sync: ignored
	- date_from: ignored (documents are exported whole)
	- docnames: exact ``RASO Product Discount`` names to export
	"""
	where_clause = ""
	params = {}
	if docnames:
		where_clause = "WHERE c.name IN %(docnames)s"
		params["docnames"] = tuple(docnames)

	rows = frappe.db.sql(
		f"""
		SELECT
			c.name AS campaign,
			c.campaign_id,
			c.promotion_name,
			c.discount_type,
			c.store_code,
			c.pos_type,
			c.card_required,
			c.card_type,
			c.card_group,
			c.date_from,
			c.date_to,
			c.time_from,
			c.time_to,
			c.weekdays,
			c.quantity,
			c.new_price,
			c.discount_percent,
			c.amount_cap,
			c.receipt_text,
			c.acode,
			c.sent_barcodes,
			c.creation,
			c.enabled AS campaign_enabled,
			i.idx AS item_idx,
			i.enabled AS item_enabled,
			i.item_code,
			i.uom,
			i.role,
			i.set_group,
			i.quantity_override
		FROM `tabRASO Product Discount` c
		LEFT JOIN `tabRASO Product Discount Item` i ON i.parent = c.name
		{where_clause}
		ORDER BY c.name, i.idx
	""",
		params,
		as_dict=1,
	)

	campaigns = {}
	for row in rows:
		campaign = campaigns.get(row["campaign"])
		if campaign is None:
			campaign = {field: row.get(field) for field in CAMPAIGN_FIELDS}
			campaign["enabled"] = row.get("campaign_enabled")
			campaign["items"] = []
			campaigns[row["campaign"]] = campaign

		if row.get("item_code"):
			campaign["items"].append(
				{
					"item_code": row.get("item_code"),
					"uom": row.get("uom"),
					"enabled": row.get("item_enabled"),
					"role": row.get("role"),
					"set_group": row.get("set_group"),
					"quantity_override": row.get("quantity_override"),
				}
			)

	barcodes = barcodes_for_items(
		[item.get("item_code") for campaign in campaigns.values() for item in campaign["items"]]
	)

	wire_rows = []
	for promotion_name, campaign in campaigns.items():
		try:
			wire_rows.extend(with_tombstones(campaign, build_rows(campaign, barcodes)))
		except ValueError as error:
			# Never let one broken campaign stop the rest of the packet.
			logger.warning("Skipping %s: %s", promotion_name, error)

	root = Element("DiscountsSync")
	root.set("FullSync", "0")

	for row in wire_rows:
		append_row(root, row)

	return root


def append_row(root, row):
	"""Append one ``<Discounts>`` element (field set from the wire contract)."""
	element = SubElement(root, "Discounts")

	SubElement(element, "ID").text = str(row["ID"])
	SubElement(element, "StoreCode").text = row["StoreCode"]
	SubElement(element, "ProductCode").text = row["ProductCode"]
	SubElement(element, "AID").text = str(row["AID"])
	SubElement(element, "Name").text = (row["Name"] or "")[:NAME_MAX_LENGTH]
	# Always present: for type 7 an omitted Status arrives as NULL, which switches
	# the till to the legacy Amount-multiplier formula.
	SubElement(element, "Status").text = row["Status"]
	SubElement(element, "Quantity").text = row["Quantity"]
	SubElement(element, "Price").text = row["Price"]
	SubElement(element, "DiscountAmount").text = row["DiscountAmount"]
	SubElement(element, "Amount").text = row["Amount"]
	SubElement(element, "Weekdays").text = row["Weekdays"]
	SubElement(element, "StartsAt").text = row["StartsAt"]
	SubElement(element, "EndsAt").text = row["EndsAt"]
	SubElement(element, "CardRequired").text = str(row["CardRequired"])
	SubElement(element, "AppliesToProduct").text = str(row["AppliesToProduct"])
	SubElement(element, "DiscountFromProduct").text = str(row["DiscountFromProduct"])
	SubElement(element, "Type").text = row["Type"]

	if row.get("Group") is not None:
		SubElement(element, "Group").text = str(row["Group"])

	SubElement(element, "Enabled").text = str(row["Enabled"])
	add_date(element, row.get("RecDate"))
	SubElement(element, "BasedOnTime").text = str(row["BasedOnTime"])

	if row.get("ACode"):
		SubElement(element, "ACode").text = row["ACode"]
	if row.get("CardType") is not None:
		SubElement(element, "CardType").text = str(row["CardType"])
	if row.get("CardGroup"):
		SubElement(element, "CardGroup").text = row["CardGroup"]
	if row.get("PosType") is not None:
		SubElement(element, "PosType").text = row["PosType"]
