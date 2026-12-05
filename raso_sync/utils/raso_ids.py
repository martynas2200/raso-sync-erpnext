"""Timestamp-shaped IDs shared by the RASO export packets."""

from collections.abc import Iterator
from datetime import datetime, timedelta

import frappe
from frappe.utils import now_datetime


def format_raso_id(value: datetime) -> str:
	"""``yyyyMMddHHmmssfff`` - the timestamp-shaped ID the POS expects."""
	return value.strftime("%Y%m%d%H%M%S") + f"{value.microsecond // 1000:03d}"


def millisecond_timestamp(now: datetime | None = None) -> datetime:
	"""``now`` truncated to milliseconds - the precision every RASO ID carries."""
	candidate = now or now_datetime()
	return candidate.replace(microsecond=(candidate.microsecond // 1000) * 1000)


def available_raso_ids(
	doctype: str,
	fieldname: str,
	now: datetime | None = None,
	taken=(),
) -> Iterator[str]:
	"""Yield ``yyyyMMddHHmmssfff`` IDs, a millisecond apart, that nothing owns yet."""
	claimed = set(taken)
	candidate = millisecond_timestamp(now)

	while True:
		value = format_raso_id(candidate)
		if value not in claimed and not frappe.db.exists(doctype, {fieldname: value}):
			claimed.add(value)
			yield value
		candidate += timedelta(milliseconds=1)
