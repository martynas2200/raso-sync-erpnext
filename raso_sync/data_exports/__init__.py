"""Shared helpers for building the RASO XML export documents."""

from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from xml.etree.ElementTree import SubElement
from zoneinfo import ZoneInfo

from frappe.utils import (
	get_datetime,
	get_system_timezone,
	get_time,
	getdate,
	now_datetime,
)

WEEKDAY_FIELDS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
ALL_WEEKDAYS = "1234567"
# Dummy dates for a recurring daily window (BasedOnTime = 1)
WEEKLY_START_DATE = "2000-01-01"
WEEKLY_END_DATE = "2099-12-31"
SCHEDULE_MODE_WEEKLY = "Weekly"
SCHEDULE_MODE_PERIOD = "Period"
RULE_TYPE_DISCOUNT = "Group Discount"
RULE_TYPE_PROHIBITION = "Sale Prohibition"


def has_value(value) -> bool:
	"""True unless the field is empty - midnight and ``0`` are valid values."""
	return value is not None and value != ""


def format_date(value) -> str | None:
	"""``yyyy-MM-dd`` for a Date field or SQL value; ``None`` when empty."""
	return getdate(value).isoformat() if has_value(value) else None


def format_time(value) -> str | None:
	"""``HH:MM:SS`` for a Time field or SQL value; ``None`` when empty."""
	return get_time(value).strftime("%H:%M:%S") if has_value(value) else None


DECIMAL_PLACES = 6
_DECIMAL_QUANTUM = Decimal(1).scaleb(-DECIMAL_PLACES)


def _as_decimal(value) -> Decimal:
	"""Parse a form/SQL value without going through a binary float."""
	if value is None or value == "":
		return Decimal(0)
	try:
		return Decimal(str(value).strip())
	except (InvalidOperation, ValueError):
		return Decimal(0)


def format_decimal(value) -> str:
	"""Plain decimal for an XML numeric element; ``%g`` would emit ``1e+06``."""
	number = _as_decimal(value)
	if not number.is_finite():
		return "0"

	try:
		number = number.quantize(_DECIMAL_QUANTUM, rounding=ROUND_HALF_UP)
	except InvalidOperation:
		pass

	text = format(number, "f")
	if "." in text:
		text = text.rstrip("0").rstrip(".")

	return text if text not in ("", "-0") else "0"


def system_timezone() -> ZoneInfo:
	"""The site's configured timezone (System Settings -> time_zone)."""
	return ZoneInfo(get_system_timezone())


def system_now() -> datetime:
	"""Current time in the site's timezone, naive - the format Frappe stores."""
	return now_datetime()


def system_today() -> date:
	"""Today's date in the site's timezone."""
	return now_datetime().date()


def parse_date_from(value) -> datetime | None:
	"""Parse a ``dateFrom`` value into a naive datetime in the site's timezone."""
	if not has_value(value):
		return None

	parsed = get_datetime(value)
	if not isinstance(parsed, datetime):
		raise ValueError(f"date {value!r} is not a valid ISO 8601 datetime.")

	if parsed.tzinfo is not None:
		parsed = parsed.astimezone(system_timezone()).replace(tzinfo=None)

	return parsed


def add_date(group_elem, datetime_value, label: str = "RecDate"):
	"""Append a timestamp element to ``group_elem``."""
	if not datetime_value:
		return

	ts = get_datetime(datetime_value)
	if ts.tzinfo is not None:
		ts = ts.astimezone(system_timezone()).replace(tzinfo=None)

	rec_date_elem = SubElement(group_elem, label)
	rec_date_elem.text = ts.isoformat(timespec="seconds")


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
