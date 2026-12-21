"""RASO Product Discount - item and campaign discounts for the POS.

A document is one campaign and one identity: the till merges these rows on (StoreCode, ProductCode, Quantity, CardRequired, StartsAt, EndsAt).
Payload fields (price, percentage, weekdays, name, items' Enabled flag) may be edited at any time;
"""

from datetime import timedelta

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, flt, get_time, getdate, now, now_datetime
from frappe.utils import (
	strip as clean_string,
)

from raso_sync.raso_sync.doctype.raso_sync_settings.raso_sync_settings import RASOSyncSettings
from raso_sync.utils.product_discounts import (
	DEFAULT_AMOUNT,
	advert_quantity,
	barcodes_for_items,
	build_rows,
	changed_row_quantities,
	collect_issues,
	format_sent_rows,
	next_campaign_id,
	till_identities,
)

logger = frappe.logger("raso_sync")

PARENT_DOCTYPE = "RASO Product Discount"
ITEM_DOCTYPE = "RASO Product Discount Item"
IDENTITY_FIELDS = (
	"store_code",
	"date_from",
	"date_to",
	"time_from",
	"time_to",
	"quantity",
	"card_required",
)


class RASOProductDiscount(Document):
	"""One campaign and one till identity."""

	def before_insert(self):
		if not self.get("campaign_id"):
			self.campaign_id = next_campaign_id()

	def validate(self):
		self.promotion_name = clean_string(self.get("promotion_name"))
		self.store_code = clean_string(self.get("store_code"))

		self._normalize_advert_gate()
		self._validate_issues()
		self._validate_identity_frozen()
		self._validate_item_identity()
		self._validate_identity_unique()

	def _normalize_advert_gate(self):
		"""An advert with no goods should have no gate otherwise it is dismissed by the till."""
		if clean_string(self.get("discount_type")) != "Receipt Text":
			return

		if not self._has_items():
			self.quantity = 0
			if flt(self.get("amount_cap")) == DEFAULT_AMOUNT:
				self.amount_cap = 0
			return

		if self.is_new():
			self.quantity = advert_quantity(self)

	def _has_items(self):
		return any(clean_string(row.get("item_code")) for row in self.get("items") or [])

	def on_trash(self):
		frappe.throw(
			_(
				"Product discounts are never deleted by hand. Untick Enabled to switch the campaign"
				" off, or let the scheduled cleanup remove campaigns that ended more than {0} days ago."
			).format(RASOSyncSettings.get_cleanup_days())
		)

	def _validate_issues(self):
		rows = [row for row in self.get("items") or [] if clean_string(row.get("item_code"))]
		barcodes = barcodes_for_items([row.item_code for row in rows])
		issues = collect_issues(self, barcodes)

		errors = [issue["message"] for issue in issues if issue["severity"] == "error"]
		if errors:
			frappe.throw("<br>".join(errors))

		warnings = [issue["message"] for issue in issues if issue["severity"] == "warning"]
		if warnings:
			frappe.msgprint("<br>".join(warnings), title=_("Check the campaign"), indicator="orange")

	def _validate_identity_frozen(self):
		# No previous version means this is the insert: the campaign goes live now.
		before = self.get_doc_before_save()
		if not before:
			return

		changed = [
			field
			for field in IDENTITY_FIELDS
			if _identity_value(field, before.get(field)) != _identity_value(field, self.get(field))
		]
		if not changed:
			return

		labels = ", ".join(self.meta.get_label(field) for field in changed)
		frappe.throw(
			_(
				"{0} is locked: the campaign went live when it was first saved, and these fields"
				" are the till's identity for its rows. Duplicate the campaign to run it with"
				" other dates or conditions."
			).format(labels)
		)

	def _validate_identity_unique(self):
		"""Refuse a new campaign whose till rows already exist in another campaign."""
		if not self.is_new():
			return
		if not (self.get("date_from") and self.get("date_to")):
			return

		items = [row for row in self.get("items") or [] if (row.get("item_code") or "").strip()]
		barcodes = barcodes_for_items([row.item_code for row in items])
		try:
			own = till_identities(build_rows(self, barcodes))
		except ValueError:
			return
		if not own:
			return

		rows = frappe.db.sql(
			"""
			SELECT
				c.name, c.campaign_id, c.promotion_name, c.discount_type, c.store_code,
				c.date_from, c.date_to, c.time_from, c.time_to, c.weekdays,
				c.card_required, c.card_type, c.card_group, c.pos_type, c.acode,
				c.quantity, c.new_price, c.discount_percent, c.amount_cap, c.receipt_text,
				c.creation, c.enabled AS campaign_enabled,
				i.item_code, i.uom, i.enabled AS item_enabled, i.role,
				i.set_group, i.quantity_override
			FROM `tabRASO Product Discount` c
			LEFT JOIN `tabRASO Product Discount Item` i ON i.parent = c.name
			WHERE c.name != %(name)s
				AND c.store_code = %(store_code)s
				AND c.date_from = %(date_from)s
				AND c.date_to = %(date_to)s
			ORDER BY c.name, i.idx
			""",
			{
				"name": self.name or "",
				"store_code": self.store_code or "",
				"date_from": self.date_from,
				"date_to": self.date_to,
			},
			as_dict=True,
		)

		campaigns = {}
		for row in rows:
			campaign = campaigns.get(row["name"])
			if campaign is None:
				campaign = {
					"campaign_id": row.get("campaign_id"),
					"promotion_name": row.get("promotion_name"),
					"discount_type": row.get("discount_type"),
					"store_code": row.get("store_code"),
					"date_from": row.get("date_from"),
					"date_to": row.get("date_to"),
					"time_from": row.get("time_from"),
					"time_to": row.get("time_to"),
					"weekdays": row.get("weekdays"),
					"card_required": row.get("card_required"),
					"card_type": row.get("card_type"),
					"card_group": row.get("card_group"),
					"pos_type": row.get("pos_type"),
					"acode": row.get("acode"),
					"quantity": row.get("quantity"),
					"new_price": row.get("new_price"),
					"discount_percent": row.get("discount_percent"),
					"amount_cap": row.get("amount_cap"),
					"receipt_text": row.get("receipt_text"),
					"creation": row.get("creation"),
					"enabled": row.get("campaign_enabled"),
					"items": [],
				}
				campaigns[row["name"]] = campaign
			if row.get("item_code"):
				campaign["items"].append(
					{
						"item_code": row.get("item_code"),
						"uom": row.get("uom"),
						"enabled": row.get("item_enabled"),
						"role": row.get("role"),
						"set_group": row.get("set_group"),
						"quantity_override": row.get("quantity_override"),
					}
				)

		other_barcodes = barcodes_for_items(
			[item["item_code"] for campaign in campaigns.values() for item in campaign["items"]]
		)
		collisions = []
		for name, campaign in campaigns.items():
			try:
				shared = own & till_identities(build_rows(campaign, other_barcodes))
			except ValueError:
				continue
			if shared:
				codes = sorted({key[1] for key in shared})
				collisions.append(f"{campaign.get('promotion_name') or name} ({', '.join(codes[:3])})")

		if collisions:
			frappe.throw(
				_(
					"These rows already exist in another campaign: {0}. The till would merge"
					" them instead of creating a new campaign - pick a different period or"
					" change Quantity/Card Required."
				).format("; ".join(collisions))
			)

	def _validate_item_identity(self):
		before = self.get_doc_before_save()
		if not before:
			return

		# Child names are stable across saves, so they separate saved rows (locked
		# apart from Enabled, Role and Set Slot) from rows added after the campaign
		# went live.
		saved = {row.get("name"): row for row in before.get("items") or [] if row.get("name")}
		current = {row.get("name"): row for row in self.get("items") or [] if row.get("name")}

		removed = [row for name, row in saved.items() if name not in current]
		if removed:
			labels = ", ".join(sorted({clean_string(row.get("item_code")) for row in removed}))
			frappe.throw(
				_(
					"Item rows cannot be removed once the campaign is saved ({0}). Untick Enabled on"
					" the row instead - that switches the discount off at the till."
				).format(labels)
			)

		changed = [
			clean_string(row.get("item_code"))
			for name, row in saved.items()
			if clean_string(row.get("item_code")) != clean_string(current[name].get("item_code"))
			or clean_string(row.get("uom")) != clean_string(current[name].get("uom"))
		]
		if changed:
			frappe.throw(
				_(
					"Item and UOM cannot change once the campaign is saved ({0}): the till identifies"
					" a row by its barcode. Untick Enabled on the old row and add a new one."
				).format(", ".join(sorted(set(changed))))
			)

		# Units per Set is the Quantity of a Product Set row, so it is an identity
		# column too - just one that lives on the row instead of the campaign.
		requantified = changed_row_quantities(before, self)
		if requantified:
			frappe.throw(
				_(
					"The row Quantity cannot change once the campaign is saved ({0}): the till"
					" merges on it, so a new value inserts a second campaign instead of updating"
					" this one. Duplicate the campaign to run it with another set size."
				).format(", ".join(requantified))
			)


def _identity_value(field, value):
	if field in ("date_from", "date_to"):
		return getdate(value).isoformat() if value else ""
	if field in ("time_from", "time_to"):
		return get_time(value).strftime("%H:%M:%S") if value else ""
	if field == "quantity":
		return f"{flt(value or 0):.6f}"
	if field == "card_required":
		return "1" if cint(value) else "0"
	return ("" if value is None else str(value)).strip()


def mark_sent(docnames=None):
	"""Record which barcodes went out for the campaigns that produced rows."""
	stamp = now()
	marked = 0

	for name in _target_names(docnames):
		snapshot = _sent_rows_snapshot(name)
		if not snapshot:
			logger.warning("Not marking %s as sent: it exported no rows", name)
			continue

		frappe.db.set_value(
			PARENT_DOCTYPE,
			name,
			{"last_sent_on": stamp, "sent_barcodes": snapshot},
			update_modified=False,
		)
		marked += 1

	return marked


def _target_names(docnames):
	filters = {"name": ["in", list(docnames)]} if docnames else None
	return [
		row["name"]
		for row in frappe.get_all(PARENT_DOCTYPE, filters=filters, fields=["name"], limit_page_length=0)
	]


def _sent_rows_snapshot(docname):
	"""``ProductCode|Quantity`` of the rows this campaign is exporting."""
	try:
		doc = frappe.get_doc(PARENT_DOCTYPE, docname)
		barcodes = barcodes_for_items([row.item_code for row in doc.get("items") or []])
		rows = build_rows(doc, barcodes)
	except Exception:
		logger.warning("Could not snapshot sent barcodes for %s", docname, exc_info=True)
		return None

	return format_sent_rows(rows)


def cleanup_expired_campaigns(days=None):
	limit = cint(days if days is not None else RASOSyncSettings.get_cleanup_days())
	if limit <= 0:
		return 0

	cutoff = getdate(now_datetime()) - timedelta(days=limit)
	names = [
		row["name"]
		for row in frappe.get_all(
			PARENT_DOCTYPE,
			filters={"date_to": ["<", cutoff]},
			fields=["name"],
			limit_page_length=0,
		)
	]

	for name in names:
		frappe.db.delete(ITEM_DOCTYPE, {"parent": name})
		frappe.db.delete(PARENT_DOCTYPE, {"name": name})

	if names:
		frappe.logger("raso_sync").info(
			"Removed %d product discount campaign(s) that ended before %s", len(names), cutoff
		)

	return len(names)
