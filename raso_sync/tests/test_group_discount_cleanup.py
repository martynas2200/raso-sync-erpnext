"""Expired group discount cleanup: which rules may be removed, without a site."""

import importlib
import re
import sqlite3
import sys
from collections import namedtuple
from datetime import date

import pytest

MODULE_PATH = "raso_sync.raso_sync.doctype.raso_group_discount.raso_group_discount"
PARAM_RE = re.compile(r"%\((\w+)\)s")

SCHEMA = """
CREATE TABLE "tabRASO Group Discount Schedule" (
	parent TEXT,
	parenttype TEXT,
	idx INTEGER,
	schedule_mode TEXT,
	date_from TEXT,
	date_to TEXT
);
"""


ScheduleDb = namedtuple("ScheduleDb", "conn deleted")


@pytest.fixture
def controller(fake_frappe):
	sys.modules.pop(MODULE_PATH, None)
	return importlib.import_module(MODULE_PATH)


@pytest.fixture
def schedule_db(controller, fake_frappe):
	"""A real sqlite table for the schedule rows plus a recorder for deletes."""
	conn = sqlite3.connect(":memory:")
	conn.row_factory = sqlite3.Row
	conn.executescript(SCHEMA)

	def sql(query, params=None, as_dict=False, **kwargs):
		args = []
		translated = PARAM_RE.sub(lambda match: args.append((params or {})[match.group(1)]) or "?", query)
		rows = [dict(row) for row in conn.execute(translated, args).fetchall()]
		return rows if as_dict else [tuple(row.values()) for row in rows]

	deleted = []

	def delete(doctype, filters):
		deleted.append((doctype, filters.get("name") or filters.get("parent")))

	fake_frappe.db = type("Db", (), {"sql": staticmethod(sql), "delete": staticmethod(delete)})()
	return ScheduleDb(conn, deleted)


def add_schedule(db, parent, mode="Period", date_to=None):
	db.conn.execute(
		'INSERT INTO "tabRASO Group Discount Schedule" (parent, schedule_mode, date_to) VALUES (?, ?, ?)',
		(parent, mode, date_to.isoformat() if date_to else None),
	)


def test_a_rule_with_a_recurring_schedule_is_never_ended(controller, schedule_db):
	add_schedule(schedule_db, "RGD-WEEKLY", mode="Weekly")
	assert controller.ended_rule_names(date(2026, 12, 1)) == []


def test_a_rule_is_ended_only_when_every_period_has_passed(controller, schedule_db):
	add_schedule(schedule_db, "RGD-PAST", date_to=date(2026, 11, 20))
	add_schedule(schedule_db, "RGD-OPEN", date_to=date(2026, 12, 31))
	# One row still running keeps the whole rule alive.
	add_schedule(schedule_db, "RGD-MIXED", date_to=date(2026, 11, 20))
	add_schedule(schedule_db, "RGD-MIXED", date_to=date(2026, 12, 31))
	# A period without an end date cannot be proven over either.
	add_schedule(schedule_db, "RGD-OPEN-ENDED", date_to=None)

	assert controller.ended_rule_names(date(2026, 12, 1)) == ["RGD-PAST"]


def test_cleanup_removes_the_schedules_then_the_rule(controller, schedule_db):
	add_schedule(schedule_db, "RGD-PAST", date_to=date(2026, 11, 1))
	add_schedule(schedule_db, "RGD-OPEN", date_to=date(2026, 12, 31))

	assert controller.cleanup_expired_group_discounts(days=7) == 1
	assert schedule_db.deleted == [
		("RASO Group Discount Schedule", "RGD-PAST"),
		("RASO Group Discount", "RGD-PAST"),
	]


def test_zero_days_keeps_everything(controller, schedule_db):
	add_schedule(schedule_db, "RGD-PAST", date_to=date(2020, 1, 1))

	assert controller.cleanup_expired_group_discounts(days=0) == 0
	assert schedule_db.deleted == []
