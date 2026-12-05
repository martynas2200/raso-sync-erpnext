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
