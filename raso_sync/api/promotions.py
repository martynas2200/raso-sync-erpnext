"""Which promotions touch an item endpoint."""

import frappe
from frappe import _
from frappe.utils import cint, get_time, getdate, now_datetime, unique
from frappe.utils import strip as clean_string
from frappe.utils.nestedset import get_ancestors_of

from raso_sync.data_exports import RULE_TYPE_PROHIBITION, has_value, weekdays_for_schedule
from raso_sync.data_exports.good_prices import barcode_prices

PRODUCT_DOCTYPE = "RASO Product Discount"
PRODUCT_ITEM_DOCTYPE = "RASO Product Discount Item"
GROUP_DOCTYPE = "RASO Group Discount"
GROUP_SCHEDULE_DOCTYPE = "RASO Group Discount Schedule"

STATUS_RUNNING = "running"
STATUS_OUTSIDE = "outside"  # are open but today's weekday or the current time is not
STATUS_SCHEDULED = "scheduled"
STATUS_ENDED = "ended"
STATUS_OFF = "off"

#: The order a list should show them in: what works today first.
STATUS_ORDER = {
	STATUS_RUNNING: 0,
	STATUS_OUTSIDE: 1,
	STATUS_SCHEDULED: 2,
	STATUS_ENDED: 3,
	STATUS_OFF: 4,
}

PRODUCT_FIELDS = (
	"name",
	"promotion_name",
	"discount_type",
	"enabled",
	"date_from",
	"date_to",
	"time_from",
	"time_to",
	"weekdays",
	"new_price",
	"discount_percent",
	"quantity",
	"amount_cap",
	"card_required",
	"store_code",
)

PRODUCT_ITEM_FIELDS = ("parent", "item_code", "uom", "role", "enabled")

GROUP_FIELDS = (
	"name",
	"promotion_name",
	"discount_type",
	"enabled",
	"item_group",
	"discount_percent",
	"card_required",
	"store_code",
)

GROUP_SCHEDULE_FIELDS = (
	"parent",
	"enabled",
	"schedule_mode",
	"mon",
	"tue",
	"wed",
	"thu",
	"fri",
	"sat",
	"sun",
	"time_from",
	"time_to",
	"date_from",
	"date_to",
)


def promotions_for_items(item_codes, moment=None, throw_on_denied=True, ignore_permissions=False):
	"""``{item_code: [promotion, ...]}`` for promotions naming the item or targeting its group subtree."""
	moment = moment or now_datetime()
	item_codes = [code for code in unique(clean_string(code) for code in item_codes or []) if code]
	if not item_codes:
		return {}

	# `get_all` below skips permission checks, so it is asked once, here.
	readable = (
		[PRODUCT_DOCTYPE, GROUP_DOCTYPE]
		if ignore_permissions
		else [
			doctype for doctype in (PRODUCT_DOCTYPE, GROUP_DOCTYPE) if frappe.has_permission(doctype, "read")
		]
	)
	if not readable:
		if throw_on_denied:
			raise frappe.PermissionError(_("Not permitted to read {0}.").format(_(PRODUCT_DOCTYPE)))
		return {}

	result = {code: [] for code in item_codes}

	if PRODUCT_DOCTYPE in readable:
		_add_product_campaigns(result, item_codes, moment)
	if GROUP_DOCTYPE in readable:
		_add_group_rules(result, item_codes, moment)

	for rows in result.values():
		rows.sort(
			key=lambda promotion: (
				STATUS_ORDER.get(promotion["status"], len(STATUS_ORDER)),
				str(promotion.get("valid_from") or ""),
			)
		)

	return result


@frappe.whitelist()
def get_item_overview(item_code):
	"""The Item and Item Price forms show the base price and the active promotions for an item."""
	item_code = clean_string(item_code)
	return {
		"base_price": base_price(item_code),
		"promotions": promotions_for_items([item_code]).get(item_code, []),
	}


def base_price(item_code):
	"""The price the till charges for each barcode UOM, before any promotion."""
	item_code = clean_string(item_code)
	if not item_code:
		return {"price_list": "", "prices": []}

	price_list = frappe.db.get_single_value("RASO Sync Settings", "price_list") or ""
	prices = {}
	for row in barcode_prices(item_codes=[item_code], price_list=price_list):
		uom = clean_string(row.get("uom"))
		if uom and row.get("price") is not None and uom not in prices:
			prices[uom] = row.get("price")

	return {
		"price_list": price_list,
		"prices": [{"uom": uom, "price": prices[uom]} for uom in sorted(prices)],
	}


def product_status(campaign, item_rows, moment):
	"""Status of one campaign for one item, given that item's rows."""
	if not cint(campaign.get("enabled")) or not any(row["enabled"] for row in item_rows):
		return STATUS_OFF
	return _campaign_window_status(campaign, moment)


def _campaign_window_status(campaign, moment):
	"""Status from a campaign's own dates, weekdays and daily window."""
	status = _span_status(campaign.get("date_from"), campaign.get("date_to"), moment)
	if status:
		return status

	days = clean_string(campaign.get("weekdays"))
	if days and str(moment.isoweekday()) not in days:
		return STATUS_OUTSIDE
	if not _inside_window(campaign.get("time_from"), campaign.get("time_to"), moment):
		return STATUS_OUTSIDE

	return STATUS_RUNNING


def product_statuses(names, moment=None):
	"""``{campaign_name: status}`` for the given RASO Product Discount campaigns at ``moment``."""
	names = [name for name in names if name]
	if not names:
		return {}

	campaigns = frappe.get_all(
		PRODUCT_DOCTYPE,
		filters={"name": ("in", names)},
		fields=["name", "enabled", "date_from", "date_to", "time_from", "time_to", "weekdays"],
	)
	item_rows = frappe.get_all(
		PRODUCT_ITEM_DOCTYPE,
		filters={"parenttype": PRODUCT_DOCTYPE, "parent": ("in", names)},
		fields=["parent", "enabled"],
	)
	items_by_campaign = {}
	for row in item_rows:
		items_by_campaign.setdefault(row["parent"], []).append(row)

	moment = moment or now_datetime()
	statuses = {}
	for campaign in campaigns:
		rows = items_by_campaign.get(campaign["name"], [])
		# A campaign without item rows (an ungated Receipt Text) still runs; otherwise one
		# item row has to be enabled.
		if not cint(campaign.get("enabled")) or (rows and not any(row["enabled"] for row in rows)):
			statuses[campaign["name"]] = STATUS_OFF
		else:
			statuses[campaign["name"]] = _campaign_window_status(campaign, moment)
	return statuses


def group_status(rule, schedules, moment):
	"""``(status, schedule)`` for one group rule; the schedule is the one to show."""
	if not cint(rule.get("enabled")):
		return STATUS_OFF, None

	best = None
	for schedule in schedules:
		if not cint(schedule.get("enabled")):
			continue
		status = _schedule_status(schedule, moment)
		order = (STATUS_ORDER[status], str(schedule.get("date_from") or ""))
		if best is None or order < best[0]:
			best = (order, status, schedule)

	if not best:
		return STATUS_OFF, None
	return best[1], best[2]


def group_statuses(names, moment=None):
	"""``{rule_name: status}`` for the given RASO Group Discount rules at ``moment``."""
	names = [name for name in names if name]
	if not names:
		return {}

	rules = frappe.get_all(
		GROUP_DOCTYPE,
		filters={"name": ("in", names)},
		fields=["name", "enabled"],
	)
	schedules = frappe.get_all(
		GROUP_SCHEDULE_DOCTYPE,
		filters={"parenttype": GROUP_DOCTYPE, "parent": ("in", names)},
		fields=list(GROUP_SCHEDULE_FIELDS),
		order_by="parent, idx",
	)
	schedules_by_rule = {}
	for schedule in schedules:
		schedules_by_rule.setdefault(schedule["parent"], []).append(schedule)

	moment = moment or now_datetime()
	return {
		rule["name"]: group_status(rule, schedules_by_rule.get(rule["name"], []), moment)[0] for rule in rules
	}


def _document_list(doctype, args):
	"""Run Frappe's standard document list endpoint with ``args`` as the request form."""
	from frappe.api.v2 import document_list

	form_dict = frappe.local.form_dict
	try:
		frappe.local.form_dict = args
		return document_list(doctype)
	finally:
		frappe.local.form_dict = form_dict


def _v2_query(args):
	"""Map the list view's query args to the form ``document_list`` reads (``page_length`` becomes ``limit``)."""
	query = {key: value for key, value in args.items() if key not in ("cmd", "doctype", "view")}
	query["limit"] = query.pop("page_length", query.get("limit", 20))
	return query


def _compress_rows(rows):
	"""Shape rows like ``frappe.desk.reportview.get`` returns (``keys``/``values``/``user_info``)."""
	# Both v16 and v17 list views read this shape from a custom ``listview.method``.
	from frappe.desk.reportview import compress

	return compress(rows)


@frappe.whitelist()
def group_discount_list(**query):
	"""Desk list rows for RASO Group Discount with ``raso_status`` attached via ``document_list``."""
	rows = _document_list(GROUP_DOCTYPE, _v2_query(query))
	statuses = group_statuses(row.get("name") for row in rows)
	rows = [{**row, "raso_status": statuses.get(row.get("name"))} for row in rows]
	return _compress_rows(rows)


@frappe.whitelist()
def product_discount_list(**query):
	"""Desk list rows for RASO Product Discount with ``raso_status`` attached via ``document_list``."""
	rows = _document_list(PRODUCT_DOCTYPE, _v2_query(query))
	statuses = product_statuses(row.get("name") for row in rows)
	rows = [{**row, "raso_status": statuses.get(row.get("name"))} for row in rows]
	return _compress_rows(rows)


def _schedule_status(schedule, moment):
	status = _span_status(schedule.get("date_from"), schedule.get("date_to"), moment)
	if status:
		return status

	days = weekdays_for_schedule(schedule)
	if days and str(moment.isoweekday()) not in days:
		return STATUS_OUTSIDE
	if not _inside_window(schedule.get("time_from"), schedule.get("time_to"), moment):
		return STATUS_OUTSIDE

	return STATUS_RUNNING


def _span_status(date_from, date_to, moment):
	"""``scheduled``/``ended`` when the dates exclude ``moment``, else ``None``."""
	today = getdate(moment)
	if date_from and today < getdate(date_from):
		return STATUS_SCHEDULED
	if date_to and today > getdate(date_to):
		return STATUS_ENDED
	return None


def _inside_window(time_from, time_to, moment):
	"""True when ``moment`` is inside the optional daily window (open when absent)."""
	if not (has_value(time_from) and has_value(time_to)):
		return True
	return get_time(time_from) <= moment.time() <= get_time(time_to)


def _add_product_campaigns(result, item_codes, moment):
	child_rows = frappe.get_all(
		PRODUCT_ITEM_DOCTYPE,
		filters={"parenttype": PRODUCT_DOCTYPE, "item_code": ("in", item_codes)},
		fields=list(PRODUCT_ITEM_FIELDS),
		order_by="parent, idx",
	)
	if not child_rows:
		return

	rows_by_campaign = {}
	for row in child_rows:
		rows_by_campaign.setdefault(row["parent"], []).append(row)

	campaigns = frappe.get_all(
		PRODUCT_DOCTYPE,
		filters={"name": ("in", list(rows_by_campaign))},
		fields=list(PRODUCT_FIELDS),
		order_by="modified desc",
	)

	for campaign in campaigns:
		rows_by_item = {}
		for row in rows_by_campaign.get(campaign["name"], []):
			rows_by_item.setdefault(row["item_code"], []).append(row)

		for item_code, item_rows in rows_by_item.items():
			result.setdefault(item_code, []).append(_flatten_product_campaign(campaign, item_rows, moment))


def _flatten_product_campaign(campaign, item_rows, moment):
	enabled_rows = [row for row in item_rows if row["enabled"]] or item_rows
	uoms = {clean_string(row.get("uom")) for row in enabled_rows} - {""}
	roles = {clean_string(row.get("role")) for row in enabled_rows} - {""}

	return {
		"doctype": PRODUCT_DOCTYPE,
		"name": campaign["name"],
		"promotion_name": campaign.get("promotion_name"),
		"discount_type": campaign.get("discount_type"),
		"new_price": campaign.get("new_price"),
		"discount_percent": campaign.get("discount_percent"),
		"quantity": campaign.get("quantity"),
		"amount_cap": campaign.get("amount_cap"),
		"card_required": cint(campaign.get("card_required")),
		"store_code": campaign.get("store_code"),
		"valid_from": campaign.get("date_from"),
		"valid_to": campaign.get("date_to"),
		"time_from": campaign.get("time_from"),
		"time_to": campaign.get("time_to"),
		"weekdays": campaign.get("weekdays"),
		"uom": uoms.pop() if len(uoms) == 1 else None,
		"role": roles.pop() if len(roles) == 1 else None,
		"status": product_status(campaign, item_rows, moment),
	}


def _add_group_rules(result, item_codes, moment):
	items = frappe.get_all("Item", filters={"name": ("in", item_codes)}, fields=["name", "item_group"])
	if not items:
		return

	rules = frappe.get_all(GROUP_DOCTYPE, filters={"enabled": 1}, fields=list(GROUP_FIELDS))
	rules = [rule for rule in rules if rule.get("discount_type") != RULE_TYPE_PROHIBITION]
	if not rules:
		return

	schedules = frappe.get_all(
		GROUP_SCHEDULE_DOCTYPE,
		filters={"parenttype": GROUP_DOCTYPE, "parent": ("in", [rule["name"] for rule in rules])},
		fields=list(GROUP_SCHEDULE_FIELDS),
		order_by="parent, idx",
	)
	schedules_by_rule = {}
	for schedule in schedules:
		schedules_by_rule.setdefault(schedule["parent"], []).append(schedule)

	chains = {}
	for item in items:
		item_group = clean_string(item.get("item_group"))
		if item_group not in chains:
			ancestors = get_ancestors_of("Item Group", item_group) if item_group else []
			chains[item_group] = {item_group, *ancestors}
		chain = chains[item_group]

		for rule in rules:
			if rule.get("item_group") not in chain:
				continue
			status, schedule = group_status(rule, schedules_by_rule.get(rule["name"], []), moment)
			result.setdefault(item["name"], []).append(_flatten_group_rule(rule, schedule, status))


def _flatten_group_rule(rule, schedule, status):
	schedule = schedule or {}

	return {
		"doctype": GROUP_DOCTYPE,
		"name": rule["name"],
		"promotion_name": rule.get("promotion_name"),
		"discount_type": rule.get("discount_type"),
		"new_price": None,
		"discount_percent": rule.get("discount_percent"),
		"card_required": cint(rule.get("card_required")),
		"store_code": rule.get("store_code"),
		# A rule's window lives in its schedules; the shown one is the nearest.
		"valid_from": schedule.get("date_from"),
		"valid_to": schedule.get("date_to"),
		"time_from": schedule.get("time_from"),
		"time_to": schedule.get("time_to"),
		"weekdays": weekdays_for_schedule(schedule) if schedule else None,
		"uom": None,
		"role": None,
		"status": status,
	}
