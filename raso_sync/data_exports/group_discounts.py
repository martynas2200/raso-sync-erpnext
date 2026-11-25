"""GDiscountsSync - group discounts and sale prohibitions (data type 6)."""

from datetime import datetime
from xml.etree.ElementTree import Element, SubElement

import frappe

from raso_sync.data_exports import add_date, format_date, format_decimal, format_time

WEEKDAY_FIELDS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
ALL_WEEKDAYS = "1234567"
DEFAULT_SUM_TO = "999999"

# Dummy dates for a recurring daily window (BasedOnTime = 1)
WEEKLY_START_DATE = "2000-01-01"
WEEKLY_END_DATE = "2099-12-31"

SCHEDULE_MODE_WEEKLY = "Weekly"
SCHEDULE_MODE_PERIOD = "Period"

RULE_TYPE_DISCOUNT = "Group Discount"
RULE_TYPE_PROHIBITION = "Sale Prohibition"

POS_TYPE_ALL = "All"
POS_TYPE_POS = "POS only"
POS_TYPE_SCO = "Self-checkout only"
POS_TYPE_CODES = {POS_TYPE_ALL: None, POS_TYPE_POS: "0", POS_TYPE_SCO: "1"}
NAME_MAX_LENGTH = 256


def group_discounts(full_sync=1, date_from=None, docnames=None):
	"""Return the ``GDiscountsSync`` XML root for DataType 6.

	Parameters:
	- full_sync: accepted for the exporter call convention; the packet is always partial
	- date_from: ISO datetime string, filters on the parent rule's ``modified``
	- docnames: exact ``RASO Group Discount`` names to export
	"""
	where_conditions = []
	params = {}

	if full_sync == 0 and date_from:
		where_conditions.append("r.modified >= %(modified)s")
		params["modified"] = datetime.fromisoformat(date_from)

	if docnames:
		where_conditions.append("r.name IN %(docnames)s")
		params["docnames"] = tuple(docnames)

	where_clause = f"WHERE {' AND '.join(where_conditions)}" if where_conditions else ""

	rows = frappe.db.sql(
		f"""
        SELECT
            r.name AS rule,
            r.rule_name,
            r.rule_type,
            r.discount_percentage,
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
            ig.raso_id AS group_code
        FROM `tabRASO Group Discount` r
        INNER JOIN `tabRASO Group Discount Schedule` s ON s.parent = r.name
        LEFT JOIN `tabItem Group` ig ON ig.name = r.item_group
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
	"""Append one ``<GDiscounts>`` element, or skip the row when it cannot be expressed."""
	group_code = row.get("group_code")
	raso_id = row.get("raso_id")
	if not group_code or not raso_id:
		return
	# TODO: check if the rule is a child of a group under the setting root. Otherwise, the rule is not usable.

	weekdays = _weekdays_for_schedule(row)
	if not weekdays:
		# Weekdays is mandatory for a usable rule.
		return

	based_on_time, starts_at, ends_at = schedule_window(row)
	if row.get("schedule_mode") == "Period" and not starts_at:
		return

	is_prohibition = row.get("rule_type") == RULE_TYPE_PROHIBITION
	discount = "0" if is_prohibition else format_decimal(row.get("discount_percentage"))

	element = SubElement(root, "GDiscounts")

	SubElement(element, "ID").text = str(raso_id)
	SubElement(element, "StoreCode").text = (row.get("store_code") or "").strip()
	SubElement(element, "ExtraInfo").text = str(group_code)
	# Sum bounds stay wide open so the rule applies to every matching line.
	SubElement(element, "SumFrom").text = "0"
	SubElement(element, "SumTo").text = DEFAULT_SUM_TO
	# TODO: dig deeper how till gets rows added up
	SubElement(element, "Name").text = (row.get("rule_name") or "")[:NAME_MAX_LENGTH]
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

	enabled = bool(row.get("rule_enabled")) and bool(row.get("schedule_enabled"))
	SubElement(element, "Enabled").text = "1" if enabled else "0"

	add_date(element, row.get("rule_creation"))


def _weekdays_from_flags(row) -> str:
	"""Compact weekday string from the ``mon``..``sun`` checkboxes (``"123456"``)."""
	return "".join(
		str(index) for index, fieldname in enumerate(WEEKDAY_FIELDS, start=1) if row.get(fieldname)
	)


def _weekdays_for_schedule(row) -> str:
	"""Weekdays to send for one schedule row."""
	if row.get("schedule_mode") == SCHEDULE_MODE_PERIOD:
		return ALL_WEEKDAYS
	return _weekdays_from_flags(row)


def schedule_window(row) -> tuple[int, str | None, str | None]:
	"""Return ``(BasedOnTime, StartsAt, EndsAt)`` for one schedule row."""
	mode = row.get("schedule_mode") or SCHEDULE_MODE_WEEKLY
	start_time = format_time(row.get("time_from"))
	end_time = format_time(row.get("time_to"))

	if mode == SCHEDULE_MODE_PERIOD:
		start_date = format_date(row.get("date_from"))
		end_date = format_date(row.get("date_to"))
		if not (start_date and end_date):
			return 0, None, None
		return 0, f"{start_date}T{start_time or '00:00:00'}", f"{end_date}T{end_time or '23:59:59'}"

	if start_time and end_time:
		return 1, f"{WEEKLY_START_DATE}T{start_time}", f"{WEEKLY_END_DATE}T{end_time}"

	return 0, None, None
