"""GoodsGroups export is scoped to the configured sync root."""

from __future__ import annotations

import importlib
import re
import sqlite3
import sys
from datetime import datetime
from types import SimpleNamespace

import pytest

PARAM_RE = re.compile(r"%\((\w+)\)s")

ROOT_GROUP = {"name": "Sync Root", "lft": 1, "rgt": 100, "raso_id": "1"}

SCHEMA = """
CREATE TABLE "tabItem Group" (
	name TEXT PRIMARY KEY,
	item_group_name TEXT,
	is_visible_in_catalog INTEGER DEFAULT 1,
	modified TEXT,
	creation TEXT,
	parent_item_group TEXT,
	lft INTEGER,
	rgt INTEGER,
	raso_id TEXT
);
"""


class GroupDb:
	def __init__(self):
		self.conn = sqlite3.connect(":memory:")
		self.conn.row_factory = sqlite3.Row
		self.conn.executescript(SCHEMA)
		self.conn.create_function("GREATEST", 2, max)

	def insert(self, **values):
		columns = ", ".join(f'"{column}"' for column in values)
		marks = ", ".join("?" for _ in values)
		self.conn.execute(f'INSERT INTO "tabItem Group" ({columns}) VALUES ({marks})', list(values.values()))

	def sql(self, query, params=None, as_dict=False, **kwargs):
		args = []

		def bind(match):
			args.append((params or {})[match.group(1)])
			return "?"

		translated = PARAM_RE.sub(bind, query)
		rows = [dict(row) for row in self.conn.execute(translated, args).fetchall()]
		for row in rows:
			for column in ("modified", "creation"):
				if isinstance(row.get(column), str):
					row[column] = datetime.fromisoformat(row[column])
		return rows if as_dict else [tuple(row.values()) for row in rows]


@pytest.fixture
def groups_module(fake_frappe):
	db = GroupDb()
	fake_frappe.db = SimpleNamespace(
		sql=db.sql,
		get_single_value=lambda doctype, field: ROOT_GROUP["name"],
		get_value=lambda doctype, name, fields=None, as_dict=False: dict(ROOT_GROUP),
	)

	def throw(message, exc=None):
		raise fake_frappe.ValidationError(message)

	fake_frappe.throw = throw
	sys.modules.pop("raso_sync.data_exports", None)
	sys.modules.pop("raso_sync.data_exports.good_groups", None)
	sys.modules.pop("raso_sync.raso_sync.doctype.raso_sync_settings.raso_sync_settings", None)
	return db, importlib.import_module("raso_sync.data_exports.good_groups")


def add_group(db, name, parent, lft, rgt, raso_id):
	db.insert(
		name=name,
		item_group_name=name,
		is_visible_in_catalog=1,
		modified="2026-12-18 10:00:00",
		creation="2026-12-18 09:00:00",
		parent_item_group=parent,
		lft=lft,
		rgt=rgt,
		raso_id=raso_id,
	)


def test_export_is_scoped_to_the_root_subtree(groups_module):
	db, mod = groups_module
	add_group(db, "Sync Root", None, 1, 100, "1")
	add_group(db, "Inside", "Sync Root", 2, 10, "10")
	add_group(db, "Nested", "Inside", 3, 4, "11")
	add_group(db, "Outside", None, 101, 102, "99")

	root = mod.good_groups(full_sync=1)
	rows = {row.findtext("Code"): row for row in root.findall("GoodsGroups")}

	assert set(rows) == {"10", "11"}
	assert rows["10"].findtext("Level") == "1"
	# The root itself is not exported, so its direct children carry no ParentCode.
	assert rows["10"].find("ParentCode") is None
	assert rows["11"].findtext("Level") == "2"
	assert rows["11"].findtext("ParentCode") == "10"


def test_missing_root_setting_raises(groups_module, fake_frappe):
	db, mod = groups_module
	fake_frappe.db.get_single_value = lambda *args: None

	with pytest.raises(fake_frappe.ValidationError, match="Sync Root Item Group"):
		mod.good_groups(full_sync=1)


def test_missing_root_item_group_raises(groups_module, fake_frappe):
	db, mod = groups_module
	fake_frappe.db.get_value = lambda *args, **kwargs: None

	with pytest.raises(fake_frappe.ValidationError, match="was not found"):
		mod.good_groups(full_sync=1)
