"""SUsersSync packet (importDataType 9) for provisioning RASO POS users."""

import base64
from xml.etree.ElementTree import Element, SubElement

import frappe

from raso_sync.data_exports import add_date


def susers(*, code, name, surname, password, group_code="D1"):
	"""Returns XML document of SUsers (POS Users) - DataType 9 for a single user."""
	root = Element("SUsersSync", {"FullSync": "0"})
	user = SubElement(root, "SUsers")
	SubElement(user, "Code").text = str(code)
	SubElement(user, "Name").text = name
	SubElement(user, "Surname").text = surname
	if group_code:
		SubElement(user, "GroupCode").text = group_code
	SubElement(user, "Psw").text = base64.b64encode(password.encode("utf-8")).decode("ascii")
	SubElement(user, "Enabled").text = "1"

	stamp = frappe.utils.now_datetime()
	add_date(user, stamp)
	add_date(user, stamp, "EditDate")

	return root
