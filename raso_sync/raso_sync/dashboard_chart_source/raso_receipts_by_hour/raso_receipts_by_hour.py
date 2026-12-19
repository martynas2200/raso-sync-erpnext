"""
Dashboard chart source: RASO receipt count per hour of the day.
"""

import frappe
from frappe import _
from frappe.query_builder.functions import Extract
from frappe.utils import add_days, cint, get_weekday, get_weekdays, getdate
from frappe.utils.dashboard import cache_source
from frappe.utils.dateutils import get_from_date_from_timespan

SALES_INVOICE = "Sales Invoice"
DEFAULT_TIMESPAN = "Last Month"
TIMESPANS = ("Last Week", "Last Month", "Last Quarter", "Last Year")


@frappe.whitelist()
@cache_source
def get(
	chart_name: str | None = None,
	chart: str | dict | None = None,
	no_cache: bool | None = None,
	filters: str | dict | None = None,
	from_date: str | None = None,
	to_date: str | None = None,
	timespan: str | None = None,
	time_interval: str | None = None,
	heatmap_year: str | None = None,
):
	"""Return one series of receipt counts for hours 00:00 .. 23:00."""
	if chart_name:
		chart = frappe.get_doc("Dashboard Chart", chart_name, check_permission="read")
	else:
		chart = frappe._dict(frappe.parse_json(chart))

	filters = _filters(filters)
	period = filters.get("period") or DEFAULT_TIMESPAN
	if period == "Select Date Range":
		start, end = _window(period, *_date_range(filters.get("date_range")))
	else:
		start, end = _window(period)

	weekday = filters.get("weekday")
	weekday = weekday if weekday in get_weekdays() else None

	return {
		"labels": [f"{hour:02d}:00" for hour in range(24)],
		"datasets": [{"name": _(chart.name), "values": _hourly_receipt_counts(start, end, weekday)}],
	}


def _filters(filters) -> dict:
	"""The chart's filter values as a dict (the filter dialog sends one)."""
	filters = frappe.parse_json(filters)
	return filters if isinstance(filters, dict) else {}


def _date_range(value) -> tuple:
	"""(from_date, to_date) from the dialog's Date Range filter, when it is set."""
	if isinstance(value, list | tuple) and len(value) == 2:
		return (value[0] or None, value[1] or None)
	return (None, None)


def _window(period, from_date=None, to_date=None) -> tuple:
	"""Inclusive (start, end) dates for the chart's period or selected date range."""
	end = getdate(to_date) if to_date else getdate()
	if period == "Select Date Range" and from_date:
		start = getdate(from_date)
	else:
		if period not in TIMESPANS:
			period = DEFAULT_TIMESPAN
		start = getdate(get_from_date_from_timespan(end, period))

	if start > end:
		start, end = end, start

	return start, end


def _hourly_receipt_counts(start, end, weekday=None) -> list[int]:
	"""Receipts per hour of the day; the database groups the rows."""
	si = frappe.qb.DocType(SALES_INVOICE)
	filters = [
		["posting_date", "between", [start, end]],
		["posting_time", "is", "set"],
		["raso_receipt_no", "is", "set"],
		["docstatus", "<", 2],
		["is_return", "=", 0],
	]
	if weekday:
		filters.append(["posting_date", "in", _weekday_dates(start, end, weekday)])

	rows = frappe.get_list(
		SALES_INVOICE,
		fields=[Extract("hour", si.posting_time).as_("hour"), {"COUNT": "*", "as": "count"}],
		filters=filters,
		group_by="1",
		order_by="1 asc",
		limit_page_length=0,
	)

	counts = [0] * 24
	for row in rows:
		counts[cint(row.hour)] = cint(row.count)

	return counts


def _weekday_dates(start, end, weekday) -> list:
	"""The dates in [start, end] that fall on the given weekday name."""
	dates = []
	day = start
	while day <= end:
		if get_weekday(day) == weekday:
			dates.append(day)
		day = add_days(day, 1)
	return dates
