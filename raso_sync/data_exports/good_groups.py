from xml.etree.ElementTree import Element, SubElement

import frappe

from raso_sync.data_exports import parse_date_from

NAME_MAX_LENGTH = 255


def good_groups(full_sync: int = 1, date_from=None, docnames: list[str] | None = None):
	"""
	Returns XML document of GoodsGroups - DataType 2 (Item Groups)

	Parameters:
	- full_sync: 1 for full sync, 0 for incremental
	- date_from: only documents modified at or after this timestamp
	- docnames: export only these documents
	"""
	where_conditions = []
	params = {}
	settings = frappe.get_single("RASO Sync Settings")

	# Export the whole Item Group subtree below the configured sync root: The root itself is not exported; its direct children start at Level 1.
	level_scope = ""
	root_code = None
	if settings.root_item_group:
		root_group = frappe.db.get_value(
			"Item Group", settings.root_item_group, ["lft", "rgt", "raso_id"], as_dict=True
		)
		if not root_group or not root_group.lft or not root_group.rgt:
			frappe.throw(
				f"Configured Sync Root Item Group '{settings.root_item_group}' was not found "
				"or has no nested-set bounds (lft/rgt)."
			)
		params["root_lft"] = root_group.lft
		params["root_rgt"] = root_group.rgt
		where_conditions.append("ig.lft > %(root_lft)s AND ig.rgt < %(root_rgt)s")
		# Level relative to the sync root: its direct children = 1.
		level_scope = "AND anc.lft > %(root_lft)s AND anc.rgt < %(root_rgt)s"
		root_code = str(root_group.raso_id) if root_group.raso_id else None

	date_from = parse_date_from(date_from) if full_sync == 0 else None
	if date_from:
		where_conditions.append("ig.modified >= %(modified)s")
		params["modified"] = date_from.strftime("%Y-%m-%d %H:%M:%S")

	if docnames:
		where_conditions.append("ig.name IN %(docnames)s")
		params["docnames"] = tuple(docnames)

	where_clause = " AND ".join(where_conditions)

	item_groups = frappe.db.sql(
		f"""
        SELECT
            ig.raso_id AS id,
            ig.name,
            ig.item_group_name,
            ig.is_visible_in_catalog,
            ig.modified,
            ig.creation,
            parent.raso_id AS parent_id,
            GREATEST(
                1,
                (
                    SELECT COUNT(*)
                    FROM `tabItem Group` anc
                    WHERE anc.lft <= ig.lft AND anc.rgt >= ig.rgt
                    {level_scope}
                )
            ) AS level
        FROM `tabItem Group` ig
        LEFT JOIN `tabItem Group` parent ON ig.parent_item_group = parent.name
        {f"WHERE {where_clause}" if where_clause else ""}
        ORDER BY ig.lft
    """,
		params,
		as_dict=1,
	)

	root = Element("GoodsGroupsSync")
	root.set("FullSync", str(full_sync))

	for item_group in item_groups:
		if not item_group.get("id"):
			continue

		group_elem = SubElement(root, "GoodsGroups")

		code_elem = SubElement(group_elem, "Code")
		code_elem.text = item_group.get("id", "")

		parent_id = item_group.get("parent_id")
		if parent_id and str(parent_id) != root_code:
			parent_code_elem = SubElement(group_elem, "ParentCode")
			parent_code_elem.text = str(parent_id)

		level_elem = SubElement(group_elem, "Level")
		level_elem.text = str(item_group.get("level") or 1)

		name_elem = SubElement(group_elem, "Name")
		name_elem.text = (item_group.get("item_group_name") or "")[:NAME_MAX_LENGTH]

		refundable_elem = SubElement(group_elem, "Refundable")
		refundable_elem.text = "1"  # Group flag is hierarchy-wide and needs Enabled. When Enabled is 0, the group is not visible in the catalog, and a packet with Refundable=0 will not block refunds.

		enabled_elem = SubElement(group_elem, "Enabled")
		enabled_elem.text = "1" if item_group.get("is_visible_in_catalog") else "0"

		edit_date_elem = SubElement(group_elem, "EditDate")
		edit_date_elem.text = item_group["modified"].isoformat()

		# RASO overwrites RecDate on every update, so send the real creation time.
		rec_date_elem = SubElement(group_elem, "RecDate")
		rec_date_elem.text = item_group["creation"].isoformat()

	return root
