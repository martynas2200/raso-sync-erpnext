from xml.etree.ElementTree import Element, SubElement

import frappe

from raso_sync.data_exports import parse_date_from


def partners(full_sync: int = 1, date_from=None, docnames: list[str] | None = None):
	"""
	Returns XML document of Partners (Clients) - DataType 1

	Parameters:
	- full_sync: 1 for full sync, 0 for incremental
	- date_from: only documents modified at or after this timestamp
	- docnames: export only these documents
	"""
	filters = {"disabled": 0}  # Only enabled customers

	date_from = parse_date_from(date_from) if full_sync == 0 else None
	if date_from:
		# Inclusive: ``modified`` has second precision and RASO echoes back the value it was given.
		filters["modified"] = (">=", date_from.strftime("%Y-%m-%d %H:%M:%S"))

	if docnames:
		filters["name"] = ("in", docnames)

	# Fetch customers
	try:
		customers = frappe.get_all(
			"Customer",
			filters=filters,
			fields=[
				"business_code",
				"customer_name",
				"tax_id",
				"customer_primary_address",
				"disabled",
				"modified",
			],
		)
	except Exception:
		customers = []

	root = Element("PartnersSync")
	root.set("FullSync", str(full_sync))

	for customer in customers:
		# Code here is used as unique identifier, skip if missing
		if not customer.get("customer_name") or customer.get("business_code") is None:
			continue

		partner_elem = SubElement(root, "Partners")

		code_elem = SubElement(partner_elem, "Code")
		code_elem.text = customer.get("business_code", "")

		name_elem = SubElement(partner_elem, "Name")
		name_elem.text = customer.get("customer_name", "")

		vat_elem = SubElement(partner_elem, "VATCode")
		vat_elem.text = customer.get("tax_id", "")

		address_text = ""
		if customer.get("customer_primary_address"):
			try:
				address_doc = frappe.get_doc("Address", customer.get("customer_primary_address"))
				address_parts = []
				if address_doc.address_line1:
					address_parts.append(address_doc.address_line1)
				if address_doc.address_line2:
					address_parts.append(address_doc.address_line2)
				if address_doc.city:
					address_parts.append(address_doc.city)
				if address_doc.country:
					address_parts.append(address_doc.country)
				address_text = ", ".join(address_parts)
			except Exception:
				address_text = ""

		address_elem = SubElement(partner_elem, "Address")
		address_elem.text = address_text

		enabled_elem = SubElement(partner_elem, "Enabled")
		enabled_elem.text = "0" if customer.get("disabled") else "1"

	return root
