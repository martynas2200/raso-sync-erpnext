// "Discount Campaigns" - the promotions that include one item, shown on the Item's
// Pricing tab and on the Item Price form.

frappe.provide("frappe.raso");

const OVERVIEW_METHOD = "raso_sync.api.promotions.get_item_overview";
const DOCTYPES = ["RASO Product Discount", "RASO Group Discount"];

// Where the section goes
const SECTION_ANCHORS = { Item: "prices_html", "Item Price": "reference" };

const STATUS_LABELS = {
    running: __("Running now"),
    outside: __("Not now"),
    scheduled: __("Starts later"),
    ended: __("Ended"),
    off: __("Switched off"),
};
const STATUS_THEMES = {
    running: "green",
    outside: "orange",
    scheduled: "blue",
    ended: "gray",
    off: "gray",
};

// The user's date format without its year ("dd-mm-yyyy" -> "DD-MM").
const SHORT_DATE_FORMAT = frappe.datetime
    .get_user_date_fmt()
    .replace(/[-/.]?y{4}[-/.]?/i, "")
    .replace(/^[-/.]|[-/.]$/, "")
    .toUpperCase();

frappe.raso.discount_campaigns = {
    render(frm) {
        const item_code = frm.doc.item_code;
        if (!item_code || !DOCTYPES.some((doctype) => frappe.model.can_read(doctype))) {
            remove_section(frm);
            return;
        }

        const $section = ensure_section(frm);
        if (!$section) {
            return;
        }

        const overview = frappe.xcall(OVERVIEW_METHOD, { item_code }).catch((error) => {
            console.error(error);
            return { base_price: { prices: [] }, promotions: [] };
        });

        overview.then((data) => {
            if (is_mounted($section)) {
                render_base_price($section.find(".raso-base-price"), data.base_price);
            }
        });

        frappe.require("embedded_list.bundle.js", () => {
            if (is_mounted($section)) {
                build_list($section.find(".raso-campaigns-list"), item_code, overview);
            }
        });
    },
};

function section_pane(frm) {
    const anchor_name = SECTION_ANCHORS[frm.doctype];
    const anchor = anchor_name && frm.fields_dict[anchor_name];
    return anchor ? $(anchor.$wrapper).closest(".form-section").parent() : null;
}

function remove_section(frm) {
    const $pane = section_pane(frm);
    if ($pane) {
        $pane.children(".raso-campaigns-section").remove();
    }
}

function ensure_section(frm) {
    const $pane = section_pane(frm);
    if (!$pane) {
        return null;
    }

    // Every refresh re-renders the layout, so a section left over from the
    // previous render is dropped instead of stacking a second copy.
    $pane.children(".raso-campaigns-section").remove();

    return $(
        `<div class="form-section card-section raso-campaigns-section">
			<div class="section-head">${__("Discount Campaigns")}</div>
			<div class="section-body">
				<div class="form-column col-sm-12">
					<div class="raso-base-price small mb-2"></div>
					<div class="frappe-control raso-campaigns-list"></div>
				</div>
			</div>
		</div>`
    ).appendTo($pane);
}
function is_mounted($section) {
    return Boolean($section && $section[0] && document.contains($section[0]));
}

function render_base_price($wrapper, data) {
    $wrapper.html(base_price_html(data));
}

function base_price_html(data) {
    const prices = (data && data.prices) || [];
    if (!prices.length) {
        return `<span class="text-warning">${__("No base price.")}</span>`;
    }

    const amounts = prices
        .map((row) => {
            const price = format_currency(row.price);
            return row.uom ? `${price} (${frappe.utils.escape_html(row.uom)})` : price;
        })
        .join(" · ");

    return `${__("Base price at the till:")} <b>${amounts}</b>`;
}

function build_list($wrapper, item_code, overview) {
    new frappe.ui.EmbeddedList({
        wrapper: $wrapper,
        description: __(
            "Promotions that include this item. While one runs, its offer replaces the Item Price at the till."
        ),
        show_index: false,
        show_search: false,
        empty_icon: "tag",
        empty_message: __("No promotion includes this item."),
        add_button: {
            label: __("New Campaign"),
            action: () => new_campaign(item_code),
        },
        on_row_click: (row) => frappe.set_route("Form", row.doctype, row.name),
        get_data() {
            return overview.then((data) => data.promotions || []);
        },
        before_render() {
            (this._all_data || []).forEach((row) => {
                row.offer_text = offer_text(row);
                row.validity_text = validity_text(row);
                row.store_text = row.store_code || __("All shops");
                row.status_label = STATUS_LABELS[row.status] || "";
            });
        },
        columns: [
            {
                label: __("Promotion"),
                type: "link",
                text: (row) => row.promotion_name,
                route: (row) => ["Form", row.doctype, row.name],
            },
            {
                label: __("Type"),
                render: (row) => frappe.utils.escape_html(__(row.discount_type)),
            },
            { label: __("Offer"), render: (row) => frappe.utils.escape_html(row.offer_text) },
            { label: __("Valid"), render: (row) => frappe.utils.escape_html(row.validity_text) },
            { label: __("Shop"), render: (row) => frappe.utils.escape_html(row.store_text) },
            {
                label: __("Promotion status"),
                type: "badge",
                fieldname: "status_label",
                color: (row) => STATUS_THEMES[row.status] || "gray",
            },
        ],
    }).refresh();
}

function new_campaign(item_code) {
    // `frappe.route_options` is consumed while the new document is built and only fills fields that already exist on it.
    frappe.raso_prefill_item = item_code;
    frappe.new_doc("RASO Product Discount");
}

function offer_text(row) {
    const parts = [];
    if (row.new_price) {
        parts.push(format_currency(row.new_price));
    }
    if (row.discount_percent) {
        parts.push(`${Number(row.discount_percent)}%`);
    }
    if (!parts.length && row.discount_type === "Gift") {
        parts.push(__("Gift"));
    }
    if (row.card_required) {
        parts.push(__("Card only"));
    }
    if (row.uom) {
        parts.push(row.uom);
    }
    if (row.role) {
        parts.push(__(row.role));
    }
    return parts.join(" · ");
}

function validity_text(row) {
    const dates = [];
    if (row.valid_from) {
        dates.push(short_date(row.valid_from));
    }
    if (row.valid_to && row.valid_to !== row.valid_from) {
        dates.push(short_date(row.valid_to));
    }

    // A weekly rule has no dates: it repeats until someone switches it off.
    let text = dates.length ? dates.join(" - ") : row.weekdays ? __("Repeats weekly") : "";
    if (row.time_from && row.time_to) {
        const window = `${short_time(row.time_from)}-${short_time(row.time_to)}`;
        text = text ? `${text} ${window}` : window;
    }
    return text;
}

function short_date(value) {
    if (!value) {
        return "";
    }

    const date = moment(value, frappe.defaultDateFormat);
    if (date.year() !== moment().year()) {
        return frappe.datetime.str_to_user(value);
    }
    return date.format(SHORT_DATE_FORMAT);
}

function short_time(value) {
    return String(value).slice(0, 5);
}

frappe.ui.form.on("Item", {
    refresh(frm) {
        frappe.raso.discount_campaigns.render(frm);
    },
});

frappe.ui.form.on("Item Price", {
    refresh(frm) {
        if (frm.doc.selling) {
            frappe.raso.discount_campaigns.render(frm);
        } else {
            remove_section(frm);
        }
    },
});
