"""``mark_sent`` bookkeeping - which campaigns may claim a send, without a site."""

import importlib
import sys
from types import SimpleNamespace

import pytest

MODULE_PATH = "raso_sync.raso_sync.doctype.raso_product_discount.raso_product_discount"
UTILS_PATH = "raso_sync.utils.product_discounts"


@pytest.fixture
def controller(fake_frappe):
	for name in (MODULE_PATH, UTILS_PATH, "raso_sync.data_exports", "raso_sync.utils.raso_ids"):
		sys.modules.pop(name, None)
	return importlib.import_module(MODULE_PATH)


@pytest.fixture
def written(controller, fake_frappe):
	"""Capture every ``set_value`` the controller performs, keyed by campaign."""
	values_by_name = {}
	fake_frappe.db = SimpleNamespace(
		set_value=lambda doctype, name, values, **kwargs: values_by_name.update({name: values})
	)
	return values_by_name


def test_only_campaigns_that_produced_rows_are_marked(controller, written, monkeypatch):
	# "RPD-2" is what the exporter skips (its build raises), "RPD-3" has nothing to send.
	snapshots = {"RPD-1": "111|1", "RPD-2": "", "RPD-3": ""}
	monkeypatch.setattr(controller, "_target_names", lambda docnames: ["RPD-1", "RPD-2", "RPD-3"])
	monkeypatch.setattr(controller, "_sent_rows_snapshot", lambda name: snapshots[name])

	assert controller.mark_sent(["RPD-1", "RPD-2", "RPD-3"]) == 1
	assert set(written) == {"RPD-1"}
	assert written["RPD-1"]["sent_barcodes"] == "111|1"
	assert "last_sent_on" in written["RPD-1"]


def test_an_export_all_packet_does_not_mark_the_skipped_campaign(controller, written, monkeypatch):
	# No docnames means "export everything", which is how a full sync reaches mark_sent.
	snapshots = {"RPD-1": "111|1", "RPD-2": ""}
	monkeypatch.setattr(controller, "_target_names", lambda docnames: ["RPD-1", "RPD-2"])
	monkeypatch.setattr(controller, "_sent_rows_snapshot", lambda name: snapshots[name])

	assert controller.mark_sent() == 1
	assert set(written) == {"RPD-1"}


def test_a_failed_snapshot_keeps_the_previous_baseline(controller, written, monkeypatch):
	monkeypatch.setattr(controller, "_target_names", lambda docnames: ["RPD-1"])
	monkeypatch.setattr(controller, "_sent_rows_snapshot", lambda name: None)

	assert controller.mark_sent() == 0
	assert written == {}


def advert_doc(module, is_new=True, before=None, **values):
	"""A Receipt Text campaign document without a site."""
	doc = module.RASOProductDiscount()
	fields = {
		"name": None,
		"campaign_id": "20261204120000001",
		"discount_type": "Receipt Text",
		"promotion_name": "Akcija",
		"receipt_text": "Akcija",
		"store_code": "",
		"weekdays": "1234567",
		"date_from": None,
		"date_to": None,
		"time_from": None,
		"time_to": None,
		"quantity": 0,
		"amount_cap": 9999,
		"new_price": 0,
		"discount_percent": 0,
		"card_required": 0,
		"card_type": None,
		"card_group": "",
		"pos_type": "All",
		"acode": "",
		"items": [],
	}
	fields.update(values)
	for key, value in fields.items():
		setattr(doc, key, value)
	doc.get = lambda key, default=None: getattr(doc, key, default)
	doc.is_new = lambda: is_new
	doc.get_doc_before_save = lambda: before
	return doc


def test_ungated_receipt_text_stores_zero_quantity_and_amount(controller):
	doc = advert_doc(controller, quantity=5, amount_cap=9999)

	doc._normalize_advert_gate()

	assert doc.quantity == 0
	assert doc.amount_cap == 0


def test_ungated_receipt_text_only_resets_the_9999_amount(controller):
	doc = advert_doc(controller, quantity=5, amount_cap=50)

	doc._normalize_advert_gate()

	assert doc.quantity == 0
	assert doc.amount_cap == 50


def test_gated_receipt_text_keeps_the_one_unit_floor(controller):
	doc = advert_doc(controller, quantity=0, amount_cap=9999, items=[{"item_code": "COFFEE"}])

	doc._normalize_advert_gate()

	assert doc.quantity == 1
	assert doc.amount_cap == 9999


def test_validate_zeroes_an_ungated_receipt_text(controller, fake_frappe):
	def throw(message, exc=None):
		raise fake_frappe.ValidationError(message)

	fake_frappe.throw = throw
	fake_frappe.db = SimpleNamespace(sql=lambda *args, **kwargs: [], set_value=lambda *args, **kwargs: None)
	doc = advert_doc(
		controller,
		date_from="2099-01-01",
		date_to="2099-01-02",
		quantity=5,
		amount_cap=9999,
	)

	doc.validate()

	assert doc.quantity == 0
	assert doc.amount_cap == 0
