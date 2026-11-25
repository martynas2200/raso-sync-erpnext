"""RASO Group Discount - group discounts and sale prohibitions for the POS.

Each document is one rule; every schedule row becomes one row in the exported packet.
"""

from datetime import datetime, timedelta

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, flt, get_time, getdate, now_datetime

from raso_sync.data_exports import has_value
from raso_sync.data_exports.group_discounts import (
	RULE_TYPE_PROHIBITION,
	SCHEDULE_MODE_PERIOD,
	_weekdays_for_schedule,
)

SCHEDULE_DOCTYPE = "RASO Group Discount Schedule"
MIN_RASO_ID = 20200101000000000
STORE_CODE_MAX_LENGTH = 20


def format_raso_id(value: datetime) -> str:
	"""``yyyyMMddHHmmssfff`` - the timestamp-shaped ID the POS expects."""
	return value.strftime("%Y%m%d%H%M%S") + f"{value.microsecond // 1000:03d}"


class RASOGroupDiscount(Document):
	def validate(self):
		self._assign_raso_ids()
		self._validate_rule_type()
		self._validate_item_group()
		self._validate_store_code()
		self._validate_schedule_removal()
		self._validate_schedules()
		self._warn_on_conflicting_rules()

	def on_trash(self):
		# Disable first; deleting is only allowed once the disable has had time to be sent.
		if self.modified and (getdate() - getdate(self.modified)).days < 1:
			frappe.throw(
				_(
					"A RASO group discount can only be deleted a day after it was last changed."
					" Untick Enabled first to switch the rule off in the POS."
				)
			)

	def _assign_raso_ids(self):
		"""Give every new schedule row a stable, unique ``yyyyMMddHHmmssfff`` ID."""
		seen = set()
		for row in self.schedules:
			if row.raso_id:
				if cint(row.raso_id) < MIN_RASO_ID:
					frappe.throw(
						_("Row {0}: RASO ID {1} is not valid for a current rule.").format(
							row.idx, row.raso_id
						)
					)
				if row.raso_id in seen:
					frappe.throw(_("Row {0}: RASO ID {1} is used twice.").format(row.idx, row.raso_id))
				seen.add(row.raso_id)

		candidate = now_datetime()
		candidate = candidate.replace(microsecond=(candidate.microsecond // 1000) * 1000)

		for row in self.schedules:
			if row.raso_id:
				continue

			candidate += timedelta(milliseconds=1)
			value = format_raso_id(candidate)
			while value in seen or _raso_id_in_use(value):
				candidate += timedelta(milliseconds=1)
				value = format_raso_id(candidate)

			row.raso_id = value
			seen.add(value)

	def _validate_rule_type(self):
		if self.rule_type == RULE_TYPE_PROHIBITION:
			cleared = []
			if flt(self.discount_percentage):
				self.discount_percentage = 0
				cleared.append(_("Discount Percentage"))
			if cint(self.card_required):
				self.card_required = 0
				cleared.append(_("Card Required"))
			if cleared:
				frappe.msgprint(
					_("{0} cleared - not used by a sale prohibition.").format(", ".join(cleared)),
					indicator="orange",
					alert=True,
				)
			return

		percentage = flt(self.discount_percentage)
		if not 0 < percentage <= 100:
			frappe.throw(
				_("Discount Percentage must be greater than 0 and at most 100 for a group discount.")
			)

	def _validate_item_group(self):
		group = frappe.db.get_value(
			"Item Group",
			self.item_group,
			["raso_id", "lft", "rgt", "item_group_name"],
			as_dict=True,
		)
		if not group:
			frappe.throw(_("Item Group {0} does not exist.").format(self.item_group))

		if not group.get("raso_id"):
			frappe.throw(
				_("Item Group {0} has no RASO ID yet. Save the group once and try again.").format(
					self.item_group
				)
			)

		root_name = getattr(frappe.get_single("RASO Sync Settings"), "root_item_group", None)
		if not root_name:
			return

		root = frappe.db.get_value("Item Group", root_name, ["lft", "rgt"], as_dict=True)
		if not root:
			frappe.throw(_("Configured Sync Root Item Group {0} was not found.").format(root_name))

		if not (group.get("lft") > root.get("lft") and group.get("rgt") < root.get("rgt")):
			frappe.throw(
				_("Item Group {0} is outside the synced Item Group subtree ({1}).").format(
					self.item_group, root_name
				)
			)

	def _validate_store_code(self):
		self.store_code = (self.store_code or "").strip()
		if len(self.store_code) > STORE_CODE_MAX_LENGTH:
			frappe.throw(_("Store Code must be at most {0} characters.").format(STORE_CODE_MAX_LENGTH))

	def _validate_schedules(self):
		enabled_rows = [row for row in self.schedules if cint(row.enabled)]
		if not enabled_rows:
			frappe.throw(_("At least one enabled schedule row is required."))

		for row in self.schedules:
			row.schedule_mode = row.schedule_mode or "Weekly"
			self._validate_schedule_window(row)
			self._validate_schedule_weekdays(row)

	def _validate_schedule_window(self, row):
		start_time = get_time(row.time_from) if has_value(row.time_from) else None
		end_time = get_time(row.time_to) if has_value(row.time_to) else None

		if bool(start_time) != bool(end_time):
			frappe.throw(_("Row {0}: set both From Time and To Time, or leave both empty.").format(row.idx))

		if start_time and end_time and start_time >= end_time:
			frappe.throw(
				_(
					"Row {0}: From Time must be earlier than To Time. A window that crosses midnight has to"
					" be split into two rows (for example 20:00-23:59:59 and 00:00-09:59:59)."
				).format(row.idx)
			)

		if row.schedule_mode != SCHEDULE_MODE_PERIOD:
			if row.date_from or row.date_to:
				frappe.throw(
					_("Row {0}: clear the dates for a weekly schedule, or switch the Mode to Period.").format(
						row.idx
					)
				)
			return

		date_from = getdate(row.date_from) if has_value(row.date_from) else None
		date_to = getdate(row.date_to) if has_value(row.date_to) else None
		if not (date_from and date_to):
			frappe.throw(_("Row {0}: a Period schedule needs both dates.").format(row.idx))
		if date_from > date_to:
			frappe.throw(_("Row {0}: From Date must be on or before To Date.").format(row.idx))

	def _validate_schedule_weekdays(self, row):
		if not _weekdays_for_schedule(row):
			frappe.throw(_("Row {0}: select at least one weekday.").format(row.idx))

	def _validate_schedule_removal(self):
		before = self.get_doc_before_save()
		if not before:
			return

		previous = {row.raso_id for row in before.schedules if row.raso_id}
		current = {row.raso_id for row in self.schedules if row.raso_id}
		removed = sorted(previous - current)
		if removed:
			frappe.throw(
				_(
					"Schedule rows that were already sent cannot be removed ({0}). Untick Enabled on the"
					" row instead."
				).format(", ".join(removed))
			)

	def _warn_on_conflicting_rules(self):
		if not (cint(self.enabled) and self.item_group):
			return

		filters = {"enabled": 1, "item_group": self.item_group}
		if self.name:
			filters["name"] = ("!=", self.name)

		others = frappe.get_all(
			"RASO Group Discount",
			filters=filters,
			fields=["name", "rule_type"],
			limit_page_length=0,
		)
		if not others:
			return

		frappe.msgprint(
			_("{0} other enabled rule(s) target Item Group {1}.").format(len(others), self.item_group),
			indicator="orange",
			alert=True,
		)


def _raso_id_in_use(value: str) -> bool:
	"""True when another schedule row already owns this GDiscounts ID."""
	return bool(frappe.db.exists(SCHEDULE_DOCTYPE, {"raso_id": value}))


__all__ = ["RASOGroupDiscount"]
