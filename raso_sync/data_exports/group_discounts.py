"""GDiscountsSync - group discounts and sale prohibitions (data type 6)."""

from xml.etree.ElementTree import Element, SubElement

import frappe

from raso_sync.data_exports import (
	RULE_TYPE_PROHIBITION,
	add_date,
	format_decimal,
	parse_date_from,
	schedule_window,
	weekdays_for_schedule,
)
from raso_sync.raso_sync.doctype.raso_sync_settings.raso_sync_settings import RASOSyncSettings

DEFAULT_SUM_TO = "999999"
POS_TYPE_ALL = "All"
POS_TYPE_POS = "POS only"
POS_TYPE_SCO = "Self-checkout only"
POS_TYPE_CODES = {POS_TYPE_ALL: None, POS_TYPE_POS: "0", POS_TYPE_SCO: "1"}
NAME_MAX_LENGTH = 256


def group_discounts(full_sync: int = 1, date_from=None, docnames: list[str] | None = None):
	"""Return the ``GDiscountsSync`` XML root for DataType 6.

	Parameters:
	- full_sync: ignored
	- date_from: only documents modified at or after this timestamp
	- docnames: exact ``RASO Group Discount`` names to export
	"""
	where_conditions = []
	params = {}

	root_group = RASOSyncSettings.get_item_group_sync_root()
	params["root_lft"] = root_group.get("lft")
	params["root_rgt"] = root_group.get("rgt")

	date_from = parse_date_from(date_from) if full_sync == 0 else None
	if date_from:
		where_conditions.append("r.modified >= %(modified)s")
		params["modified"] = date_from.strftime("%Y-%m-%d %H:%M:%S")

	if docnames:
		where_conditions.append("r.name IN %(docnames)s")
		params["docnames"] = tuple(docnames)

	where_clause = f"WHERE {' AND '.join(where_conditions)}" if where_conditions else ""

	rows = frappe.db.sql(
		f"""
        SELECT
            r.name AS rule,
            r.promotion_name,
            r.discount_type,
            r.discount_percent,
            r.store_code,
            r.pos_type,
            r.card_required,
            r.enabled AS rule_enabled,
            r.creation AS rule_creation,
            s.raso_id,
            s.enabled AS schedule_enabled,
            s.schedule_mode,
            s.mon, s.tue, s.wed, s.thu, s.fri, s.sat, s.sun,
            s.time_from,
            s.time_to,
            s.date_from,
            s.date_to,
            ig.raso_id AS group_code,
            CASE WHEN ig.lft > %(root_lft)s AND ig.rgt < %(root_rgt)s THEN 1 ELSE 0 END AS in_sync_root
        FROM `tabRASO Group Discount` r
        INNER JOIN `tabRASO Group Discount Schedule` s ON s.parent = r.name
        INNER JOIN `tabItem Group` ig ON ig.name = r.item_group
        {where_clause}
        ORDER BY r.name, s.idx
    """,
		params,
		as_dict=1,
	)

	root = Element("GDiscountsSync")
	root.set("FullSync", "0")

	for row in rows:
		_append_row(root, row)

	return root


def _append_row(root, row):
	"""Append one ``<GDiscounts>`` element, or skip the row when it cannot be expressed.

	Rules whose Item Group is outside the sync root still travel as ``Enabled=0``:
	the packet has no delete, and RASO matches rows by ``(ID, StoreCode, ExtraInfo)``,
	so omitting them would leave an already-synced row active there forever.
	"""
	group_code = row.get("group_code")
	raso_id = row.get("raso_id")
	if not group_code or not raso_id:
		return

	weekdays = weekdays_for_schedule(row)
	if not weekdays:
		# Weekdays is mandatory for a usable rule.
		return

	based_on_time, starts_at, ends_at = schedule_window(row)
	if row.get("schedule_mode") == "Period" and not starts_at:
		return

	is_prohibition = row.get("discount_type") == RULE_TYPE_PROHIBITION
	discount = "0" if is_prohibition else format_decimal(row.get("discount_percent"))

	element = SubElement(root, "GDiscounts")

	SubElement(element, "ID").text = str(raso_id)
	SubElement(element, "StoreCode").text = (row.get("store_code") or "").strip()
	SubElement(element, "ExtraInfo").text = str(group_code)
	# Sum bounds stay wide open so the rule applies to every matching line.
	SubElement(element, "SumFrom").text = "0"
	SubElement(element, "SumTo").text = DEFAULT_SUM_TO
	SubElement(element, "Name").text = (row.get("promotion_name") or "")[:NAME_MAX_LENGTH]
	SubElement(element, "Discount").text = discount
	# Every rule here is scoped to an Item Group. 0 would make it a whole-receipt rule instead - for a prohibition that would block any sales or we get "5% off the receipt over 50 €" style rules
	SubElement(element, "DiscountForGroups").text = "1"
	SubElement(element, "BasedOnTime").text = str(based_on_time)
	SubElement(element, "SaleForbidden").text = "1" if is_prohibition else "0"
	SubElement(element, "CardRequired").text = "1" if row.get("card_required") else "0"
	SubElement(element, "Weekdays").text = weekdays

	if starts_at:
		SubElement(element, "StartsAt").text = starts_at
	if ends_at:
		SubElement(element, "EndsAt").text = ends_at

	pos_type = POS_TYPE_CODES.get(row.get("pos_type") or POS_TYPE_ALL)
	if pos_type is not None:
		SubElement(element, "PosType").text = pos_type

	enabled = (
		bool(row.get("rule_enabled")) and bool(row.get("schedule_enabled")) and bool(row.get("in_sync_root"))
	)
	SubElement(element, "Enabled").text = "1" if enabled else "0"

	add_date(element, row.get("rule_creation"))
