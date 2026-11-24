"""Shared helpers for building the RASO XML export documents."""

from xml.etree.ElementTree import SubElement
from zoneinfo import ZoneInfo

import frappe


def add_date(group_elem, datetime_value, label: str = "RecDate"):
	"""Append a timestamp element to ``group_elem``."""
	ts = datetime_value
	if ts.tzinfo is not None:
		ts = ts.astimezone(ZoneInfo(frappe.utils.get_system_timezone())).replace(tzinfo=None)

	rec_date_elem = SubElement(group_elem, label)
	rec_date_elem.text = ts.isoformat(timespec="seconds")
