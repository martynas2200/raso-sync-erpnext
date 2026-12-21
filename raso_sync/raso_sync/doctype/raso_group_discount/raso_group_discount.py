"""RASO Group Discount - group discounts and sale prohibitions for the POS.

Each document is one rule; every schedule row becomes one row in the exported packet.
"""

from datetime import timedelta

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, flt, get_time, getdate, now_datetime

from raso_sync.data_exports import (
	RULE_TYPE_PROHIBITION,
	SCHEDULE_MODE_PERIOD,
	has_value,
	weekdays_for_schedule,
)
from raso_sync.raso_sync.doctype.raso_sync_settings.raso_sync_settings import RASOSyncSettings
from raso_sync.utils.raso_ids import available_raso_ids

PARENT_DOCTYPE = "RASO Group Discount"
SCHEDULE_DOCTYPE = "RASO Group Discount Schedule"
MIN_RASO_ID = 20200101000000000
STORE_CODE_MAX_LENGTH = 20
DISCOUNT_PERCENT_MAX = 100


class RASOGroupDiscount(Document):
	def validate(self):
		self._assign_raso_ids()
		self._validate_discount_type()
		self._validate_item_group()
		self._validate_store_code()
		self._validate_identity_frozen()
		self._validate_schedule_removal()
		self._validate_schedules()
		self._warn_on_conflicting_rules()

	def _assign_raso_ids(self):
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

		fresh = available_raso_ids(SCHEDULE_DOCTYPE, "raso_id", taken=seen)
		for row in self.schedules:
			if not row.raso_id:
				row.raso_id = next(fresh)

	def _validate_discount_type(self):
		if self.discount_type == RULE_TYPE_PROHIBITION:
			cleared = []
			if flt(self.discount_percent):
				self.discount_percent = 0
				cleared.append(_("Discount Percent"))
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

		percentage = flt(self.discount_percent)
		if not 0 < percentage <= DISCOUNT_PERCENT_MAX:
			frappe.throw(
				_("Discount Percent must be greater than 0 and at most {0} for a group discount.").format(
					DISCOUNT_PERCENT_MAX
				)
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

		root = RASOSyncSettings.get_item_group_sync_root()
		if not (group.get("lft") > root.get("lft") and group.get("rgt") < root.get("rgt")):
			frappe.throw(
				_("Item Group {0} is outside the synced Item Group subtree ({1}).").format(
					self.item_group, root.get("name")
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
		if not weekdays_for_schedule(row):
			frappe.throw(_("Row {0}: select at least one weekday.").format(row.idx))

	def _validate_identity_frozen(self):
		"""The till keys a group discount row on (ID, StoreCode, ExtraInfo)."""
		before = self.get_doc_before_save()
		if not before:
			return

		changed = []
		if (before.item_group or "").strip() != (self.item_group or "").strip():
			changed.append(_("Item Group"))
		if (before.store_code or "").strip() != (self.store_code or "").strip():
			changed.append(_("Store Code"))
		if changed:
			frappe.throw(
				_(
					"{0} is locked: the rule went live when it was first saved, and the till keys its"
					" rows on Item Group and Store Code. Create a new rule for other goods or shops."
				).format(", ".join(changed))
			)

		saved = {row.name: row for row in before.schedules if row.name}
		current = {row.name: row for row in self.schedules if row.name}
		changed_ids = [
			str(row.raso_id)
			for name, row in saved.items()
			if name in current and str(current[name].raso_id or "") != str(row.raso_id or "")
		]
		if changed_ids:
			frappe.throw(
				_("There is no need to edit the RASO ID of a schedule row ({0}).").format(
					", ".join(changed_ids)
				)
			)

	def _validate_schedule_removal(self):
		before = self.get_doc_before_save()
		if not before:
			return

		saved = {row.name: row for row in before.schedules if row.name}
		current = {row.name for row in self.schedules if row.name}
		removed = sorted(
			str(row.raso_id) for name, row in saved.items() if name not in current and row.raso_id
		)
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
			fields=["name", "discount_type"],
			limit_page_length=0,
		)
		if not others:
			return

		frappe.msgprint(
			_("{0} other enabled rule(s) target Item Group {1}.").format(len(others), self.item_group),
			indicator="orange",
			alert=True,
		)


def ended_rule_names(cutoff):
	"""Names of rules whose every schedule row is a period that ended before ``cutoff``.

	A recurring (``Weekly``) row, or a period without an end date, keeps the rule alive:
	the till would go on applying those rows forever, so they are never removed here.
	"""
	return [
		row["parent"]
		for row in frappe.db.sql(
			"""
			SELECT s.parent
			FROM `tabRASO Group Discount Schedule` s
			GROUP BY s.parent
			HAVING SUM(CASE WHEN s.schedule_mode = %(period)s THEN 0 ELSE 1 END) = 0
				AND SUM(CASE WHEN s.date_to IS NULL OR s.date_to >= %(cutoff)s THEN 1 ELSE 0 END) = 0
			""",
			{"period": SCHEDULE_MODE_PERIOD, "cutoff": getdate(cutoff).isoformat()},
			as_dict=True,
		)
	]


def cleanup_expired_group_discounts(days=None):
	"""Remove rules that ended more than N days ago.

	Only rules built from ``Period`` schedules are eligible, so nothing is removed
	while a schedule can still fire at the till - no disable-first dance is needed.
	"""
	limit = cint(days if days is not None else RASOSyncSettings.get_cleanup_days())
	if limit <= 0:
		return 0

	cutoff = getdate(now_datetime()) - timedelta(days=limit)
	names = ended_rule_names(cutoff)

	for name in names:
		frappe.db.delete(SCHEDULE_DOCTYPE, {"parent": name})
		frappe.db.delete(PARENT_DOCTYPE, {"name": name})

	if names:
		frappe.logger("raso_sync").info(
			"Removed %d group discount rule(s) that ended before %s", len(names), cutoff
		)

	return len(names)


__all__ = ["RASOGroupDiscount"]
