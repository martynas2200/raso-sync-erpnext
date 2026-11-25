"""Shared helpers for building the RASO XML export documents."""

from xml.etree.ElementTree import SubElement
from zoneinfo import ZoneInfo

import frappe
from frappe.utils import flt, get_datetime, get_time, getdate


def has_value(value) -> bool:
	"""True unless the field is empty - midnight and ``0`` are valid values."""
	return value is not None and value != ""


def format_date(value) -> str | None:
	"""``yyyy-MM-dd`` for a Date field or SQL value; ``None`` when empty."""
	return getdate(value).isoformat() if has_value(value) else None


def format_time(value) -> str | None:
	"""``HH:MM:SS`` for a Time field or SQL value; ``None`` when empty."""
	return get_time(value).strftime("%H:%M:%S") if has_value(value) else None


def format_decimal(value) -> str:
	"""Percentage as an invariant XML decimal (``10``, ``7.5``)."""
	return f"{flt(value):g}"


def add_date(group_elem, datetime_value, label: str = "RecDate"):
	"""Append a timestamp element to ``group_elem``."""
	if not datetime_value:
		return

	ts = get_datetime(datetime_value)
	if ts.tzinfo is not None:
		ts = ts.astimezone(ZoneInfo(frappe.utils.get_system_timezone())).replace(tzinfo=None)

	rec_date_elem = SubElement(group_elem, label)
	rec_date_elem.text = ts.isoformat(timespec="seconds")
