// RASO Product Discount - live preview, first-save confirmation.

// Quantity means something different for every type.
const QUANTITY_HINTS = {
    "New Price": __("Minimum quantity on the receipt that opens the discount."),
    "First N Units": __("How many units per receipt get the promo price."),
    "Every Nth Unit": __("Group size - the N in 'every Nth unit'."),
    "Receipt Threshold": __("Maximum units the spend unlocks; blank sends 1, 0 means no cap."),
    Bundle: __("Units of the goods that make one bundle."),
    Gift: __("Gifts given at each Amount step."),
    "Receipt Text": __(
        "Minimum units of the selected goods before the text prints. Remove the items to print on every receipt."
    ),
};

const AMOUNT_CAP_HINT = __(
    "Caps how much of these goods one receipt can discount. Below 100 it counts units, 100 and above it counts money (base price times units). Set 9999 for no limit."
);

// Amount is a unit cap for most types, but a money step for Threshold and Gift.
const AMOUNT_HINTS = {
    "New Price": AMOUNT_CAP_HINT,
    "First N Units": AMOUNT_CAP_HINT,
    "Every Nth Unit": AMOUNT_CAP_HINT,
    Bundle: AMOUNT_CAP_HINT,
    "Receipt Threshold": __(
        "Basket sum that opens the promo: 50 gives one promo unit for every 50 EUR in the basket. Must be greater than 0."
    ),
    Gift: __(
        "Receipt sum step that gives a gift: one gift unit for every step the basket reaches. Below 100 the same number also stops the gift when the receipt holds more units of the gift good. Must be greater than 0."
    ),
    "Receipt Text": __(
        "Minimum value of the selected goods before the text prints. 0 = no minimum."
    ),
};

const TYPE_HINTS = {
    "New Price": __("Gives the goods a promo price - enter it in New Price or Discount Percent."),
    "First N Units": __(
        "Only the first units on the receipt get the promo price; the rest sell at the normal price."
    ),
    "Every Nth Unit": __(
        "Gives every Nth unit the promo price; the rest sell at the normal price."
    ),
    "Receipt Threshold": __("Discounts the goods once the receipt total reaches the Amount."),
    Bundle: __(
        "Sells goods as one bundle: the Trigger Good unlocks the Discounted Good at the promo price."
    ),
    "Product Set": __(
        "Sells a set of goods for one total price. Add one row per component: each row gets its own Set Slot, and a complete set needs one of every component."
    ),
    Gift: __(
        "Gives the goods as a gift when a Trigger Good is in the basket and the receipt reaches the Amount."
    ),
    "Receipt Text": __(
        "Prints text on the receipt. Add items to print it only when those goods are in the basket; without items it prints on every receipt in the window."
    ),
};

// The hints answer "what does this type mean", so they are always set together.
function set_hints(frm) {
    const type = frm.doc.discount_type;
    const generic = __("Meaning depends on the Discount Type.");

    frm.set_df_property(
        "discount_type",
        "description",
        TYPE_HINTS[type] ||
            __(
                "What the campaign gives the customer - it decides how Quantity and Amount are read."
            )
    );
    frm.set_df_property("quantity", "description", QUANTITY_HINTS[type] || generic);
    frm.set_df_property("amount_cap", "description", AMOUNT_HINTS[type] || generic);
}

function assign_set_slots(frm) {
    if (frm.doc.discount_type !== "Product Set") {
        return;
    }

    const items = frm.doc.items || [];
    const seen = new Set();
    let next = 1;

    // Walk in grid order
    items.forEach((row) => {
        const slot = Number(row.set_group) || 0;
        if (slot > 0 && !seen.has(slot)) {
            seen.add(slot);
            next = Math.max(next, slot + 1);
            return;
        }

        while (seen.has(next)) {
            next += 1;
        }
        frappe.model.set_value(row.doctype, row.name, "set_group", next);
        seen.add(next);
        next += 1;
    });
}

function close_set_slot_gaps(frm) {
    if (frm.doc.discount_type !== "Product Set" || !frm.is_new()) {
        return;
    }

    (frm.doc.items || []).forEach((row, index) => {
        if (Number(row.set_group) !== index + 1) {
            frappe.model.set_value(row.doctype, row.name, "set_group", index + 1);
        }
    });
}

function render_html(data) {
    if (data.error) {
        return `<div class="text-danger small">${frappe.utils.escape_html(data.error)}</div>`;
    }

    let html = "";
    (data.issues || []).forEach((issue) => {
        const css = issue.severity === "error" ? "text-danger" : "text-warning";
        html += `<div class="${css} small">${frappe.utils.escape_html(issue.message)}</div>`;
    });

    const examples = data.examples || [];
    if (examples.length) {
        html += `<ul class="small mb-0">`;
        examples.slice(0, 8).forEach((example) => {
            const lines = (example.lines || [])
                .map((line) => `<li>${frappe.utils.escape_html(line)}</li>`)
                .join("");
            html += `<li><b>${frappe.utils.escape_html(
                example.product
            )}</b><ul>${lines}</ul></li>`;
        });
        html += "</ul>";
    }

    return html;
}

// Not ideal, but guides the user a bit more.
function render_preview(frm) {
    const field = frm.fields_dict.preview_html;
    if (!field) {
        return;
    }
    if (!frm.doc.discount_type) {
        field.$wrapper.empty();
        return;
    }

    frappe.call({
        method: "raso_sync.api.product_discounts.get_preview",
        args: { data: JSON.stringify(frm.doc) },
        callback(response) {
            field.$wrapper.html(render_html(response.message || {}));
        },
    });
}

// A campaign started from the Item or Item Price form arrives with the item already on it, because the item is what the user was looking at.
function apply_prefilled_item(frm) {
    const item_code = frappe.raso_prefill_item;
    if (!item_code || !frm.is_new()) {
        return;
    }

    frappe.raso_prefill_item = null;
    if ((frm.doc.items || []).some((row) => row.item_code === item_code)) {
        return;
    }

    frm.add_child("items", { item_code });
    frm.refresh_field("items");
    frappe.show_alert({
        message: __("Added {0}. Choose the type and the dates.", [item_code]),
        indicator: "blue",
        duration: 20,
    });
}

const SKIP_SAVE_CONFIRM_KEY = "raso_sync.product_discount.skip_save_confirm";

// The first save makes the campaign live, so the consequence is spelled out here.
function confirm_first_save() {
    if (localStorage.getItem(SKIP_SAVE_CONFIRM_KEY) === "1") {
        return Promise.resolve(true);
    }

    return new Promise((resolve) => {
        const dialog = new frappe.ui.Dialog({
            title: __("Confirmation"),
            fields: [
                {
                    fieldname: "warning",
                    fieldtype: "HTML",
                    options: `<p>${frappe.utils.escape_html(
                        __(
                            "Saving makes this campaign live. The store, dates, times, quantity and card flag are locked from now on, because the till treats them as the identity of its rows. To run the same campaign later, duplicate it and change the dates."
                        )
                    )}</p>`,
                },
                {
                    fieldname: "skip_confirmation",
                    fieldtype: "Check",
                    label: __("Don't ask again on this browser"),
                    default: 0,
                },
            ],
            primary_action_label: __("Save"),
            primary_action(values) {
                if (values.skip_confirmation) {
                    localStorage.setItem(SKIP_SAVE_CONFIRM_KEY, "1");
                }
                resolve(true);
                dialog.hide();
            },
            secondary_action_label: __("Cancel"),
            secondary_action() {
                dialog.hide();
            },
            onhide() {
                resolve(false);
            },
        });
        dialog.show();
    });
}

frappe.ui.form.on("RASO Product Discount", {
    async validate(frm) {
        if (!frm.is_new()) {
            return;
        }

        frappe.validated = await confirm_first_save();
    },
    refresh(frm) {
        apply_prefilled_item(frm);
        set_hints(frm);
        render_preview(frm);

        // Only UOMs the item actually has barcodes in - anything else sends no rows.
        frm.set_query("uom", "items", (doc, cdt, cdn) => ({
            query: "raso_sync.api.product_discounts.uoms_with_barcodes",
            filters: { item_code: (locals[cdt] && locals[cdt][cdn].item_code) || "" },
        }));
    },
    discount_type: (frm) => {
        set_hints(frm);
        assign_set_slots(frm);
        render_preview(frm);
    },
    date_from: (frm) => render_preview(frm),
    date_to: (frm) => render_preview(frm),
    time_from: (frm) => render_preview(frm),
    time_to: (frm) => render_preview(frm),
    weekdays: (frm) => render_preview(frm),
    quantity: (frm) => render_preview(frm),
    new_price: (frm) => render_preview(frm),
    discount_percent: (frm) => render_preview(frm),
    amount_cap: (frm) => render_preview(frm),
    receipt_text: (frm) => render_preview(frm),
});

frappe.ui.form.on("RASO Product Discount Item", {
    item_code: (frm) => render_preview(frm),
    uom: (frm) => render_preview(frm),
    role: (frm) => render_preview(frm),
    set_group: (frm) => render_preview(frm),
    quantity_override: (frm) => render_preview(frm),
    enabled: (frm) => render_preview(frm),
    items_add: (frm) => {
        assign_set_slots(frm);
        render_preview(frm);
    },
    items_remove: (frm) => {
        close_set_slot_gaps(frm);
        render_preview(frm);
    },
});
