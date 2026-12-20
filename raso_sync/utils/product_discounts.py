"""Rules that turn a ``RASO Product Discount`` into ``DiscountsSync`` rows.

The till matches a row on ``(StoreCode, ProductCode,Quantity, CardRequired, StartsAt, EndsAt)``
"""

import frappe
from frappe import _
from frappe.utils import cint, flt, get_time, getdate, now_datetime, unique
from frappe.utils import strip as clean_string

from raso_sync.data_exports import (
	ALL_WEEKDAYS,
	format_date,
	format_decimal,
	format_time,
	has_value,
)
from raso_sync.data_exports.good_prices import PriceQuery, barcode_prices
from raso_sync.utils.raso_ids import available_raso_ids

NEW_PRICE = "New Price"
FIRST_N_UNITS = "First N Units"
EVERY_NTH_UNIT = "Every Nth Unit"
RECEIPT_THRESHOLD = "Receipt Threshold"
BUNDLE = "Bundle"
PRODUCT_SET = "Product Set"
GIFT = "Gift"
RECEIPT_TEXT = "Receipt Text"

ROLE_TRIGGER = "Trigger Good"
ROLE_DISCOUNTED = "Discounted Good"
ROLE_BOTH = "Trigger & Discount"

POS_TYPE_CODES = {"All": None, "POS only": "0", "Self-checkout only": "1"}

#: RASO reads ``Type`` as a string
POS_TYPES = {
	NEW_PRICE: {"type": "5", "pricing": "unit"},
	FIRST_N_UNITS: {"type": "6", "pricing": "unit"},
	EVERY_NTH_UNIT: {"type": "1", "pricing": "unit"},
	RECEIPT_THRESHOLD: {"type": "50", "pricing": "unit"},
	BUNDLE: {"type": "7", "pricing": "unit"},
	PRODUCT_SET: {"type": "9", "pricing": "set"},
	GIFT: {"type": "10", "pricing": "none"},
	RECEIPT_TEXT: {"type": "8", "pricing": "none"},
}

THRESHOLD_TYPES = {"50", "10"}  #: Types where ``Amount`` is a receipt money step
MIN_SET_SLOTS = 2
DEFAULT_AMOUNT = 9999
ID_ROW_SPACE = 1000
NAME_MAX_LENGTH = 256
AMOUNT_QUANTITY_CAP_LIMIT = 100
DISCOUNT_PERCENT_LIMIT = 100
RECEIPT_TEXT_MAX_LENGTH = 256
RECEIPT_WIDTH = 48
ADVERT_TRANSLATE_MAX_LENGTH = 3  #: An advert text up to this length is looked up in the till's translation table instead of being cut at ``#``.
STORE_CODE_MAX_LENGTH = 20
ACODE_MAX_LENGTH = 80
#: Only used by the form preview, never sent.
PREVIEW_CAMPAIGN_ID = "20260101000000000"


def get_spec(discount_type):
	return POS_TYPES.get(clean_string(discount_type))


def next_campaign_id(now=None):
	"""``yyyyMMddHHmmssfff`` - above the POS full-sync cutoff and unique."""
	return next(available_raso_ids("RASO Product Discount", "campaign_id", now))


def barcodes_for_items(item_codes):
	"""``{item_code: [{"barcode", "uom"}, ...]}`` - RASO identifies goods by barcode."""
	item_codes = [code for code in unique(clean_string(value) for value in item_codes or []) if code]
	if not item_codes:
		return {}

	rows = frappe.db.sql(
		"""
		SELECT parent AS item_code, barcode, uom
		FROM `tabItem Barcode`
		WHERE parent IN %(items)s
			AND barcode IS NOT NULL
			AND barcode != ''
		ORDER BY parent, barcode
	""",
		{"items": tuple(item_codes)},
		as_dict=1,
	)

	grouped = {}
	for row in rows:
		grouped.setdefault(row["item_code"], []).append({"barcode": row["barcode"], "uom": row.get("uom")})
	return grouped


def row_barcodes(item, barcodes_by_item):
	"""Barcodes a single item row sends: all of them, or only the chosen UOM.

	RASO matches a discount to goods by barcode, so an item with a unit EAN and a
	pack EAN is two till rows. Picking a UOM on the row keeps just one of them.
	"""
	barcodes = barcodes_by_item.get(clean_string(item.get("item_code"))) or []
	uom = clean_string(item.get("uom"))
	if not uom:
		return barcodes
	return [barcode for barcode in barcodes if clean_string(barcode.get("uom")) == uom]


def item_identity(row):
	"""The columns that make one item row's till entries distinct from another's.

	The UOM and role decide which barcodes are sent and with which flags, the slot
	decides the Group. Units per Set is not part of this key: it only turns into the
	row Quantity for a Product Set, which ``changed_row_quantities`` covers.
	"""
	return (
		clean_string(row.get("item_code")),
		clean_string(row.get("uom")),
		clean_string(row.get("role")),
		cint(row.get("set_group")),
	)


def item_identities(items):
	return {item_identity(row) for row in items or [] if clean_string(row.get("item_code"))}


def till_identity(row):
	"""The six columns the till merges on for one discount row."""
	return (
		clean_string(row.get("StoreCode")),
		clean_string(row.get("ProductCode")),
		format_decimal(row.get("Quantity")),
		cint(row.get("CardRequired")),
		row.get("StartsAt") or "",
		row.get("EndsAt") or "",
	)


def till_identities(rows):
	"""Till merge keys of the product rows. A type 8 advert without goods is keyed on the campaign id."""
	return {till_identity(row) for row in rows or []}


def changed_row_quantities(before, after):
	"""Items whose row Quantity would change between two versions of a campaign.

	Quantity is one of the six columns the till merges on, so a changed value makes it
	insert a new campaign instead of updating the stored row. For a Product Set the
	column comes from the row's Units per Set, which is why editing that on a live
	campaign is refused instead of silently splitting the campaign in two.
	"""
	before_type = (get_spec(before.get("discount_type")) or {}).get("type")
	after_type = (get_spec(after.get("discount_type")) or {}).get("type")
	if not before_type or not after_type:
		return []

	previous = {
		item_identity(row): _quantity(before, row, before_type)
		for row in before.get("items") or []
		if clean_string(row.get("item_code"))
	}

	changed = []
	for row in after.get("items") or []:
		key = item_identity(row)
		if key in previous and previous[key] != _quantity(after, row, after_type):
			changed.append(key[0])

	return unique(changed)


def build_rows(campaign, barcodes_by_item):
	"""Return the wire rows for one campaign.

	``campaign`` is a mapping (a Frappe document or a plain dict) and
	``barcodes_by_item`` maps ``item_code`` to the barcodes exported for that item.
	Raises ``ValueError`` when the campaign is too incomplete to be expressed.
	"""
	spec = get_spec(campaign.get("discount_type"))
	if not spec:
		raise ValueError(_("Discount Type {0} is not supported.").format(campaign.get("discount_type")))

	type_code = spec["type"]
	common = _common_fields(campaign, type_code)

	if type_code == "8":
		return _numbered_rows(_receipt_text_rows(campaign, common, barcodes_by_item))

	rows = []
	for item in campaign.get("items") or []:
		item_code = clean_string(item.get("item_code"))
		if not item_code:
			continue
		for barcode in row_barcodes(item, barcodes_by_item):
			rows.append(_item_row(campaign, item, barcode, common, spec))

	return _numbered_rows(rows)


def _common_fields(campaign, type_code):
	date_from = format_date(campaign.get("date_from"))
	date_to = format_date(campaign.get("date_to"))
	if not (date_from and date_to):
		raise ValueError(_("Both From Date and To Date are required."))

	time_from = format_time(campaign.get("time_from"))
	time_to = format_time(campaign.get("time_to"))
	# BasedOnTime has an asymmetric default inside the import procedure, so it is
	# always sent: 1 only when the campaign carries a daily time window.
	based_on_time = 1 if (time_from and time_to) else 0

	campaign_id = str(campaign.get("campaign_id") or PREVIEW_CAMPAIGN_ID)

	return {
		"ID": campaign_id,
		"AID": campaign_id,
		"StoreCode": clean_string(campaign.get("store_code")),
		"Weekdays": clean_string(campaign.get("weekdays")) or ALL_WEEKDAYS,
		"StartsAt": f"{date_from}T{time_from or '00:00:00'}",
		"EndsAt": f"{date_to}T{time_to or '23:59:59'}",
		"CardRequired": 1 if cint(campaign.get("card_required")) else 0,
		"CardType": cint(campaign.get("card_type")) or None,
		"CardGroup": clean_string(campaign.get("card_group")) or None,
		"Type": type_code,
		"BasedOnTime": based_on_time,
		"ACode": clean_string(campaign.get("acode")) or None,
		"PosType": POS_TYPE_CODES.get(campaign.get("pos_type") or "All"),
		"RecDate": campaign.get("creation"),
	}


def _numbered_rows(rows):
	for index, row in enumerate(rows):
		row["ID"] = _row_id(row["AID"], index)
	return rows


def _row_id(campaign_id, index):
	base = str(campaign_id)
	if not base.isdigit():
		return base
	return str(int(base) // ID_ROW_SPACE * ID_ROW_SPACE + index % ID_ROW_SPACE)


def _receipt_text_rows(campaign, common, barcodes_by_item):
	"""Type 8: one advert row, plus one row per barcode of the goods that gate it.

	With no items the advert is ungated and prints on every receipt. ``ProductCode``
	is NOT NULL and part of the till key, so it carries the campaign id.
	"""
	items = [row for row in campaign.get("items") or [] if clean_string(row.get("item_code"))]
	if not items:
		return [_receipt_text_row(campaign, common)]

	return [
		_receipt_text_row(campaign, common, item, barcode)
		for item in items
		for barcode in row_barcodes(item, barcodes_by_item)
	]


def _receipt_text_row(campaign, common, item=None, barcode=None):
	enabled = cint(campaign.get("enabled")) and (barcode is None or cint(item.get("enabled")))
	return {
		**common,
		"ProductCode": clean_string((barcode or {}).get("barcode")) or common["AID"],
		"Name": (campaign.get("receipt_text") or campaign.get("promotion_name") or "")[
			:RECEIPT_TEXT_MAX_LENGTH
		],
		# Status "P" makes the till print Name; any other value prints itself.
		"Status": "P",
		"Quantity": _quantity(campaign, item, "8") if barcode else "0",
		"Price": format_decimal(_advert_gate_value(campaign)) if barcode else "0",
		"DiscountAmount": "0",
		# Type 8 never reads Amount; 9999 keeps it off the "0 disables the row" trap.
		"Amount": format_decimal(DEFAULT_AMOUNT),
		"AppliesToProduct": 0,
		"DiscountFromProduct": 0,
		"Group": None,
		"Enabled": 1 if enabled else 0,
	}


def _advert_gate_value(campaign):
	"""Goods value a receipt text waits for; 0 = no minimum.

	9999 is the shared "no limit" default and no basket reaches it, so it reads as 0
	instead of a gate that would block the advert forever.
	"""
	value = flt(campaign.get("amount_cap"))
	return 0 if value >= DEFAULT_AMOUNT else max(value, 0)


def advert_quantity(campaign):
	"""Units a gated receipt text waits for; it never goes below one unit."""
	return max(flt(campaign.get("quantity")), 1)


def _item_row(campaign, item, barcode, common, spec):
	type_code = spec["type"]
	price, discount_amount = _pricing(campaign, spec)
	applies_to, from_product = _role_flags(item, type_code)

	row = dict(common)
	row.update(
		{
			"ProductCode": clean_string(barcode.get("barcode")),
			"Name": (campaign.get("promotion_name") or "")[:NAME_MAX_LENGTH],
			# Type 7 reads Status to pick the bundle formula; an empty (but present)
			# value selects the normal mode. NULL would select the legacy multiplier.
			"Status": "",
			"Quantity": _quantity(campaign, item, type_code),
			"Price": price,
			"DiscountAmount": discount_amount,
			"Amount": _amount(campaign, type_code),
			"AppliesToProduct": applies_to,
			"DiscountFromProduct": from_product,
			"Group": cint(item.get("set_group")) if type_code == "9" else None,
			"Enabled": 1 if cint(campaign.get("enabled")) and cint(item.get("enabled")) else 0,
		}
	)
	return row


def _pricing(campaign, spec):
	mode = spec["pricing"]
	if mode == "none":
		return "0", "0"

	new_price = flt(campaign.get("new_price"))
	if mode == "set":
		return format_decimal(new_price), "0"

	# At the till Price always beats DiscountAmount, so only one is ever sent.
	if new_price > 0:
		return format_decimal(new_price), "0"
	return "0", format_decimal(campaign.get("discount_percent"))


def _amount(campaign, type_code):
	if type_code in THRESHOLD_TYPES:
		value = campaign.get("amount_cap")
		if not has_value(value) or flt(value) <= 0:
			# Type 50 divides the basket sum by Amount, so 0 silently discounts
			# nothing; type 10 never gifts. Refuse instead of sending a dead row.
			raise ValueError(_("Amount must be greater than 0 for this discount type."))
		return format_decimal(value)
	if type_code == "9":
		# Product Set ignores Amount
		return format_decimal(DEFAULT_AMOUNT)

	value = campaign.get("amount_cap")
	return format_decimal(value if has_value(value) else DEFAULT_AMOUNT)


def _quantity(campaign, item, type_code):
	if type_code == "9":
		value = item.get("quantity_override")
		return format_decimal(value if has_value(value) else 1)

	value = campaign.get("quantity")
	# A gated advert always waits for at least one unit.
	if type_code == "8":
		return format_decimal(advert_quantity(campaign))

	return format_decimal(value if has_value(value) else 1)


def _role_flags(item, type_code):
	if type_code not in ("7", "10"):
		return 0, 0

	role = clean_string(item.get("role"))
	if role == ROLE_BOTH:
		return 1, 1
	if role == ROLE_DISCOUNTED:
		return 1, 0
	if role == ROLE_TRIGGER:
		return 0, 1
	return 0, 0


SENT_ROW_SEPARATOR = "\n"


def format_sent_rows(rows):
	"""Snapshot the identity of the rows being sent as ``ProductCode|Quantity``.

	``Quantity`` is recorded because it is the only merge-key column that cannot be
	derived from the (frozen) campaign header, so a tombstone can address exactly
	the row the till stored. A type 8 advert without goods records the campaign-id
	row it writes, so adding goods later switches that ungated row off.
	"""
	return SENT_ROW_SEPARATOR.join(f"{row['ProductCode']}|{row['Quantity']}" for row in rows)


def parse_sent_rows(text):
	"""Reverse :func:`format_sent_rows`; tolerates blanks and stray whitespace."""
	entries = []
	for line in (text or "").split(SENT_ROW_SEPARATOR):
		code, _, quantity = line.partition("|")
		code = clean_string(code)
		if code:
			entries.append((code, clean_string(quantity)))
	return entries


def with_tombstones(campaign, rows):
	"""Add ``Enabled=0`` rows for barcodes that were sent before and are gone now."""
	rows = [dict(row) for row in rows]
	sent = [entry for entry in parse_sent_rows(campaign.get("sent_barcodes")) if entry[1]]
	if not sent or not rows:
		return _numbered_rows(rows)

	present = {(row["ProductCode"], row["Quantity"]) for row in rows}
	template = rows[0]
	tombstones = []
	for code, quantity in sent:
		if (code, quantity) in present:
			continue
		tombstone = dict(template)
		tombstone.update(
			{
				"ProductCode": code,
				"Quantity": quantity,
				"Enabled": 0,
				"Price": "0",
				"DiscountAmount": "0",
				"Amount": format_decimal(DEFAULT_AMOUNT),
			}
		)
		tombstones.append(tombstone)

	return _numbered_rows(rows + tombstones)


def collect_issues(campaign, barcodes_by_item):
	"""Return ``[{"severity": "error"|"warning", "message": str}]`` for one campaign.

	Only rules decidable from the campaign shape belong here: the form preview
	(``get_preview``) shows this very list before anything is saved. Rules that need a
	stored document - frozen identity fields, removed rows, a till-key collision with
	another campaign - live in the ``RASO Product Discount`` controller instead.
	"""
	issues = []

	def error(message):
		issues.append({"severity": "error", "message": str(message)})

	def warning(message):
		issues.append({"severity": "warning", "message": str(message)})

	spec = get_spec(campaign.get("discount_type"))
	if not spec:
		error(_("Select a Discount Type."))
		return issues

	type_code = spec["type"]
	items = [row for row in (campaign.get("items") or []) if clean_string(row.get("item_code"))]

	_validate_text_columns(campaign, error)
	_validate_window(campaign, error, warning)
	_validate_weekdays(campaign, error)
	_validate_pricing(campaign, spec, error)

	if type_code == "8":
		_validate_receipt_text(campaign, error, warning)
		if not items:
			# Nothing is bound, so the text prints everywhere and the minimums are idle.
			_warn_unused_minimums(campaign, warning)
			return issues
	elif not items:
		error(_("Add at least one item."))
		return issues

	enabled_items = [row for row in items if cint(row.get("enabled"))]
	if not enabled_items:
		warning(_("No item is enabled - the campaign will only switch rows off at the till."))

	_validate_item_rows(items, barcodes_by_item, error)
	_warn_sent_drift(campaign, items, type_code, barcodes_by_item, warning)
	_validate_repeated_rows(campaign, items, type_code, barcodes_by_item, error)
	_validate_quantity(campaign, type_code, error)
	_validate_amount(campaign, type_code, error, warning)

	if type_code == "8":
		return issues

	_validate_roles(campaign, type_code, enabled_items, error)
	_validate_set(type_code, enabled_items, error)

	# An absolute price cannot be right for every barcode of a multi-UOM item: the
	# pack barcode would get the single-unit price. Picking one UOM makes it safe.
	if flt(campaign.get("new_price")) > 0:
		multi_uom = [
			row.get("item_code")
			for row in items
			if len({clean_string(barcode.get("uom")) for barcode in row_barcodes(row, barcodes_by_item)}) > 1
		]
		if multi_uom:
			error(
				_(
					"{0} has barcodes in several UOMs. Use a percentage discount, or pick one UOM on"
					" the row, because one absolute price would be applied to every barcode."
				).format(", ".join(unique(multi_uom)))
			)

	return issues


def _validate_item_rows(items, barcodes_by_item, error):
	"""Every row needs a barcode: RASO identifies goods by barcode."""
	for row in items:
		if row_barcodes(row, barcodes_by_item):
			continue
		uom = clean_string(row.get("uom"))
		if uom:
			error(_("Item {0} has no barcode in UOM {1}.").format(row.get("item_code"), uom))
		else:
			error(
				_("Item {0} has no barcode. RASO identifies goods by barcode.").format(row.get("item_code"))
			)


def _validate_receipt_text(campaign, error, warning):
	text = clean_string(campaign.get("receipt_text"))
	if not text:
		error(_("Receipt Text is required for a receipt text campaign."))
	elif len(text) > RECEIPT_TEXT_MAX_LENGTH:
		error(_("Receipt Text must be at most {0} characters.").format(RECEIPT_TEXT_MAX_LENGTH))
	elif "#" in text:
		# The printer drops everything from the first '#' - it is not a line break.
		warning(
			_(
				"Receipt Text contains '#' and the till drops everything after it, so the printed"
				" text will be cut short. Remove the '#'."
			)
		)


def _warn_unused_minimums(campaign, warning):
	"""A receipt text with no items prints everywhere, so its minimums measure nothing."""
	if not (flt(campaign.get("quantity")) or _advert_gate_value(campaign)):
		return
	warning(
		_(
			"Quantity and Amount measure the items on the campaign, and this one has none, so the"
			" text prints on every receipt. You may add items to print it only sometimes."
		)
	)


def _warn_sent_drift(campaign, items, type_code, barcodes_by_item, warning):
	"""Warn when a sent campaign would switch already-sent barcodes off."""
	sent = [entry for entry in parse_sent_rows(campaign.get("sent_barcodes")) if entry[1]]
	if not sent:
		return

	current = {
		(clean_string(barcode.get("barcode")), _quantity(campaign, row, type_code))
		for row in items
		for barcode in row_barcodes(row, barcodes_by_item)
	}
	if type_code == "8" and not current:
		# The ungated advert is a single row keyed on the campaign id.
		current.add((str(campaign.get("campaign_id") or ""), "0"))
	gone = [entry for entry in sent if entry not in current]
	if gone:
		warning(
			_(
				"{0} barcode(s) that were already sent are no longer in this campaign; they will be"
				" switched off at the till on the next sync."
			).format(len(gone))
		)


def _validate_repeated_rows(campaign, items, type_code, barcodes_by_item, error):
	"""A barcode is unique in ERPNext, so the same till row can only come from listing
	the same item twice with the same effective quantity. The KV import aborts the whole
	packet on a duplicate key, so it is caught here instead.
	"""
	seen = set()
	repeated = []

	for row in items:
		quantity = _quantity(campaign, row, type_code)
		for barcode in row_barcodes(row, barcodes_by_item):
			key = (clean_string(barcode.get("barcode")), quantity)
			if key in seen:
				repeated.append(row.get("item_code"))
			seen.add(key)

	if repeated:
		error(
			_("{0} is listed more than once - the till would receive the same row twice.").format(
				", ".join(unique(repeated))
			)
		)


def _validate_text_columns(campaign, error):
	"""Text copied verbatim into fixed-width staging columns."""
	name = clean_string(campaign.get("promotion_name"))
	if not name:
		error(_("Promotion Name is required."))
	if len(name) > NAME_MAX_LENGTH:
		error(_("Promotion Name must be at most {0} characters.").format(NAME_MAX_LENGTH))

	store_code = clean_string(campaign.get("store_code"))
	if len(store_code) > STORE_CODE_MAX_LENGTH:
		error(_("Store Code must be at most {0} characters.").format(STORE_CODE_MAX_LENGTH))

	# ACode is VARCHAR(80) in staging and is copied verbatim into DiscountsApplied.
	if len(clean_string(campaign.get("acode"))) > ACODE_MAX_LENGTH:
		error(
			_(
				"Reporting Code must be at most {0} characters, otherwise the whole packet is"
				" rejected by the import."
			).format(ACODE_MAX_LENGTH)
		)


def _validate_window(campaign, error, warning):
	if not (campaign.get("date_from") and campaign.get("date_to")):
		error(_("Both From Date and To Date are required."))
		return

	date_from = getdate(campaign.get("date_from"))
	date_to = getdate(campaign.get("date_to"))
	if date_from > date_to:
		error(_("From Date must be on or before To Date."))
	if date_to < getdate(now_datetime()):
		warning(_("To Date is in the past - the campaign is already over."))

	time_from = campaign.get("time_from")
	time_to = campaign.get("time_to")
	if bool(has_value(time_from)) != bool(has_value(time_to)):
		error(_("Set both From Time and To Time, or leave both empty."))
		return

	if has_value(time_from) and has_value(time_to):
		if get_time(time_from) >= get_time(time_to):
			error(
				_("From Time must be earlier than To Time. A window that crosses midnight has to be split.")
			)


def _validate_weekdays(campaign, error):
	weekdays = clean_string(campaign.get("weekdays"))
	if not weekdays:
		error(_("Weekdays is required - an empty value switches the campaign off."))
		return
	if any(character not in "1234567" for character in weekdays):
		error(_("Weekdays may only contain the digits 1-7 (1 = Monday)."))


def _validate_pricing(campaign, spec, error):
	"""Every type takes exactly one price input, and which ones exist is per type.

	unit  (5, 6, 1, 50, 7)  - exactly one of New Price / Discount Percent
	set   (9)               - New Price only (the total set price)
	none  (10, 8)           - neither
	"""
	mode = spec["pricing"]
	if mode == "none":
		return

	new_price = flt(campaign.get("new_price"))
	percent = flt(campaign.get("discount_percent"))

	if new_price < 0:
		error(_("New Price cannot be negative."))
	if percent < 0 or percent > DISCOUNT_PERCENT_LIMIT:
		error(_("Discount Percent must be between 0 and 100."))

	if mode == "set":
		if new_price == 0:
			error(_("A Product Set needs a total set price greater than 0."))
		return

	if new_price > 0 and percent > 0:
		error(_("New Price and Discount Percent are both set - fill only one of them."))
	elif new_price <= 0 and percent <= 0:
		error(_("Fill either New Price or Discount Percent, otherwise the campaign discounts nothing."))


def _validate_quantity(campaign, type_code, error):
	quantity = flt(campaign.get("quantity"))

	# Type 9 reads Units per Set on each row; the campaign Quantity is hidden.
	if type_code in {"1", "6", "7", "10"} and quantity <= 0:
		error(_("Quantity must be greater than 0 for this discount type."))
	elif type_code in {"5", "8"} and quantity < 0:
		# A receipt text counts blank or 0 as one unit, so only negatives are wrong.
		error(_("Quantity cannot be negative."))


def _validate_amount(campaign, type_code, error, warning):
	value = campaign.get("amount_cap")
	amount = flt(value) if has_value(value) else DEFAULT_AMOUNT

	if type_code == "50":
		# Amount is the basket sum step: the till requires the basket to reach it and
		# grants ``baseSum / Amount`` units, so it is not a quantity cap and values
		# below 100 are valid (50 = "for every 50 EUR of basket"). 0 divides by zero
		# inside the till (the row then silently discounts nothing) and an omitted
		# value becomes 99999 during the import, which a normal basket never reaches.
		if not has_value(value) or amount <= 0:
			error(
				_(
					"Amount is the receipt sum step for this type and must be greater than 0"
					" (e.g. 50 means the promo applies for every 50 EUR of the basket)."
				)
			)
		elif amount == DEFAULT_AMOUNT:
			warning(
				_(
					"Amount 9999 is the generic 'no limit' default; a Receipt Threshold needs the"
					" basket sum that opens the promo (e.g. 50), otherwise it will never fire."
				)
			)
		return

	if type_code == "10":
		# The gift step is a money amount and may legitimately be small (e.g. 30).
		if not has_value(value) or amount <= 0:
			error(_("Amount is the receipt sum step for a Gift and must be greater than 0."))
		elif amount == DEFAULT_AMOUNT:
			warning(
				_(
					"Amount 9999 is the generic 'no limit' default; a Gift needs the basket sum that"
					" triggers it (e.g. 30), otherwise it will never fire."
				)
			)
		return

	if type_code == "8":
		# 0 means "no minimum receipt value"; the till compares it with the goods' sums.
		if amount < 0:
			error(_("Amount cannot be negative."))
		return

	if type_code == "9":
		# Product Set ignores Amount
		return

	if amount == 0:
		error(_("Amount 0 switches the row off at the till. Use 9999 for 'no limit'."))
	elif 0 < amount < AMOUNT_QUANTITY_CAP_LIMIT and flt(campaign.get("quantity")) > amount:
		warning(
			_(
				"Amount {0} is compared with the quantity on the receipt, so the campaign stops"
				" working once more than {0} units are sold. Use 9999 for 'no limit'."
			).format(format_decimal(amount))
		)


def _validate_roles(campaign, type_code, items, error):
	if type_code not in ("7", "10"):
		return

	roles = [clean_string(row.get("role")) for row in items]
	if any(not role for role in roles):
		error(_("Every item row needs a Role."))
		return

	triggers = [role for role in roles if role in (ROLE_TRIGGER, ROLE_BOTH)]
	gifts = [role for role in roles if role in (ROLE_DISCOUNTED, ROLE_BOTH)]

	if type_code == "7":
		if not triggers:
			error(_("A Bundle needs at least one Trigger row."))
		if not gifts:
			error(_("A Bundle needs at least one Discounted row."))
		return

	# Exactly one gift row: the till adds one gift line per gift row, so a second
	# one would quietly multiply the present instead of replacing it.
	if len(gifts) != 1:
		error(
			_("A Gift takes exactly one Discounted row - the gift itself. To give several, raise Quantity.")
		)
	if not triggers:
		error(_("A Gift needs at least one Trigger row - the goods that qualify for it."))

	if ROLE_BOTH in roles:
		error(
			_(
				"A Gift needs the gift on its own row: the till ignores a Gift with fewer than"
				" two rows, so Trigger & Discount cannot express one. Use a Discounted Good row"
				" plus at least one Trigger Good row."
			)
		)


def _validate_set(type_code, items, error):
	if type_code != "9":
		return

	if any(cint(row.get("set_group")) <= 0 for row in items):
		error(_("Every row of a Product Set needs a Set Slot number (1, 2, 3, ...)."))

	units_by_slot = {}
	for row in items:
		slot = cint(row.get("set_group"))
		if slot <= 0:
			continue
		quantity = row.get("quantity_override")
		units = flt(quantity) if has_value(quantity) else 1
		if units <= 0:
			error(_("Set slot {0} needs a quantity greater than 0.").format(slot))
			continue
		units_by_slot.setdefault(slot, set()).add(format_decimal(units))

	if units_by_slot and len(units_by_slot) < MIN_SET_SLOTS:
		error(
			_(
				"A Product Set needs at least two different Set Slots - rows that share a slot are"
				" alternatives for one part of the set."
			)
		)

	for slot, units in units_by_slot.items():
		if len(units) > 1:
			error(_("Rows in Set Slot {0} must have the same Units per Set.").format(slot))


def barcode_base_prices(barcodes):
	barcodes = [code for code in unique(barcodes or []) if code]
	if not barcodes:
		return {}

	price_list = frappe.db.get_single_value("RASO Sync Settings", "price_list")
	return {
		row["barcode"]: flt(row.get("price"))
		for row in barcode_prices(PriceQuery(price_list=price_list, barcodes=barcodes))
		if row.get("price")
	}


def build_examples(campaign, rows, prices):
	"""Human examples for the form preview: ``[{"product": str, "lines": [str]}]``."""
	adverts = [row for row in rows if row["Type"] == "8"]
	if adverts:
		# One advert however many goods gate it, so it gets one example.
		return [
			{
				"product": campaign.get("promotion_name") or adverts[0]["ProductCode"],
				"printed": _advert_printed(adverts),
				"lines": _advert_lines(adverts),
			}
		]

	set_totals = _set_totals(rows, prices) if any(row["Type"] == "9" for row in rows) else None

	examples = []
	for row in rows:
		lines = _example_lines(row, prices.get(row["ProductCode"]), set_totals)
		if lines:
			examples.append({"product": row["ProductCode"], "lines": lines})
	return examples


def _set_totals(rows, prices):
	"""Regular value and allocated share per set slot, for the type 9 preview."""
	groups = {}
	for row in rows:
		slot = cint(row.get("Group"))
		quantity = flt(row.get("Quantity"))
		if not slot or quantity <= 0:
			continue
		info = groups.setdefault(slot, {"quantity": quantity, "own": 0, "goods": 0})
		info["goods"] += 1
		base = prices.get(row.get("ProductCode"))
		if not info["own"] and base:
			info["own"] = base * quantity

	regular_total = sum(info["own"] for info in groups.values())
	set_price = flt(rows[0]["Price"]) if rows else 0
	saving = regular_total - set_price

	for info in groups.values():
		share = info["own"] / regular_total if regular_total else 0
		info["allocated"] = info["own"] - share * saving

	return {"groups": groups, "regular_total": regular_total, "set_price": set_price}


def _money(value):
	return f"{value:.2f} €".replace(".", ",")


def advert_print_lines(text, width=RECEIPT_WIDTH):
	"""Lines the till prints for advert block as in RR."""
	text = text or ""
	if len(text) > ADVERT_TRANSLATE_MAX_LENGTH and "#" in text:
		text = text.split("#", 1)[0]
	if not text:
		return []

	limit = width - 5
	words = text.split(" ")
	lines = []
	current = words[0]
	for word in words[1:]:
		if len(current) + len(word) + 1 > limit:
			lines.append(current)
			current = word
		else:
			current = f"{current} {word}"
	lines.append(current)
	return lines


def _advert_printed(rows):
	border = "*" * (RECEIPT_WIDTH - 1)
	return [border, *advert_print_lines(rows[0].get("Name")), border]


def _advert_lines(rows):
	row = rows[0]
	quantity = flt(row["Quantity"])
	value = flt(row["Price"])
	if quantity > 0 and value > 0:
		return [
			_("Only when those goods reach {0} unit(s) or {1}").format(
				format_decimal(quantity), _money(value)
			)
		]
	if quantity > 0:
		return [_("Only when those goods reach {0} unit(s)").format(format_decimal(quantity))]
	return []


def _example_lines(row, base_price, set_totals=None):
	type_code = row["Type"]
	if type_code == "8":
		return _advert_lines([row])
	if type_code == "9":
		return _set_lines(row, base_price, set_totals)
	if type_code == "10":
		return _gift_lines(row)
	return _priced_lines(row, base_price)


def _unit_price(row, base_price):
	price = flt(row["Price"])
	if price > 0:
		return price

	percent = flt(row["DiscountAmount"])
	if percent > 0 and base_price:
		return flt(base_price * (1 - percent / 100), 2)
	return None


def _priced_lines(row, base_price):
	unit_price = _unit_price(row, base_price)
	if not unit_price:
		return []
	if not base_price:
		return [_("Promo unit price: {0} (base price not found)").format(_money(unit_price))]

	render = _PRICED_EXAMPLES.get(row["Type"])
	return render(row, unit_price, base_price) if render else []


def _set_lines(row, base_price, set_totals):
	# The slot says which part of the set this row fills; Quantity is this good's
	# units per set, so changing it changes both the regular value and the share.
	price = flt(row["Price"])
	quantity = flt(row["Quantity"])
	slot = cint(row.get("Group"))
	group = set_totals["groups"].get(slot) if set_totals else None
	lines = []
	if slot:
		lines.append(_("Set slot: {0}").format(slot))
	if group and group["goods"] > 1:
		lines.append(
			_("Slot shared by {0} goods - the first one in the basket gets the set price.").format(
				group["goods"]
			)
		)
	lines.append(_("Units per set: {0}").format(format_decimal(quantity)))
	if base_price and quantity > 0:
		lines.append(
			_("This good: {0} × {1} = {2} regular").format(  # noqa: RUF001
				format_decimal(quantity), _money(base_price), _money(base_price * quantity)
			)
		)

	if set_totals and set_totals["regular_total"] and group:
		lines.append(_("Share of the {0} set price: {1}").format(_money(price), _money(group["allocated"])))
		lines.append(_complete_set_line(set_totals))
	else:
		lines.append(_("One set: {0}").format(_money(price)))

	lines.append(_("Extra units above complete sets stay at the regular price."))
	return lines


def _complete_set_line(set_totals):
	regular = _money(set_totals["regular_total"])
	if set_totals["set_price"] < set_totals["regular_total"]:
		return _("One complete set: {0} instead of {1}").format(_money(set_totals["set_price"]), regular)
	return _("One complete set: {0} (regular {1})").format(_money(set_totals["set_price"]), regular)


def _gift_lines(row):
	return [
		_("If a Trigger Good is present and the receipt reaches {0}, then {1} gift unit(s)").format(
			_money(flt(row["Amount"])), format_decimal(flt(row["Quantity"]))
		)
	]


def _every_unit_lines(row, unit_price, base_price):
	return [_("Every unit: {0} (regular {1})").format(_money(unit_price), _money(base_price))]


def _first_n_units_lines(row, unit_price, base_price):
	cap = max(1, int(flt(row["Quantity"])))
	return [
		_("{0} unit(s): {1}").format(cap, _money(cap * unit_price)),
		_("{0} unit(s): {1}").format(cap + 1, _money(cap * unit_price + base_price)),
	]


def _every_nth_unit_lines(row, unit_price, base_price):
	group = max(1, int(flt(row["Quantity"])))
	lines = []
	for units in (1, group, 2 * group, 3 * group):
		discounted = units // group
		total = units * base_price - discounted * (base_price - unit_price)
		lines.append(_("{0} unit(s): {1}").format(units, _money(total)))
	return unique(lines)


def _receipt_threshold_lines(row, unit_price, base_price):
	return [_("Receipt from {0}: 1 unit at {1}").format(_money(flt(row["Amount"])), _money(unit_price))]


def _bundle_lines(row, unit_price, base_price):
	quantity = format_decimal(flt(row["Quantity"]))
	if row["AppliesToProduct"]:
		return [
			_(
				"If {0} trigger unit(s) in total (any Trigger Good) are present,"
				" then 1 unit at {1} (regular {2})"
			).format(quantity, _money(unit_price), _money(base_price))
		]
	return [_("Counts towards the bundle: {0} trigger unit(s) in total (any Trigger Good)").format(quantity)]


_PRICED_EXAMPLES = {
	"1": _every_nth_unit_lines,
	"5": _every_unit_lines,
	"6": _first_n_units_lines,
	"7": _bundle_lines,
	"50": _receipt_threshold_lines,
}
