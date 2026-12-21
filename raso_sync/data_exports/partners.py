from xml.etree.ElementTree import Element, SubElement

import frappe

from raso_sync.data_exports import parse_date_from

BUSINESS_CODE_MIN_LENGTH = 9


def partners(full_sync: int = 1, date_from=None, docnames: list[str] | None = None):
	"""Returns XML document of Partners (Clients) - DataType 1"""
	filters = {
		"disabled": 0,
		"customer_name": ("is", "set"),
		"business_code": ("is", "set"),
	}

	date_from = parse_date_from(date_from) if full_sync == 0 else None
	if date_from:
		filters["modified"] = (">=", date_from.strftime("%Y-%m-%d %H:%M:%S"))

	if docnames:
		filters["name"] = ("in", docnames)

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
	root = Element("PartnersSync")
	root.set("FullSync", str(full_sync))

	for customer in customers:
		code = customer.get("business_code")  # used as unique identifier
		if code is None or len(code) < BUSINESS_CODE_MIN_LENGTH:
			continue

		partner_elem = SubElement(root, "Partners")

		SubElement(partner_elem, "Code").text = code
		SubElement(partner_elem, "Name").text = customer.get("customer_name", "")
		SubElement(partner_elem, "VATCode").text = customer.get("tax_id", "")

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

		SubElement(partner_elem, "Address").text = address_text
		SubElement(partner_elem, "Enabled").text = "0" if customer.get("disabled") else "1"

	return root
