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
        "Sells a set of goods for one total price. Give each part of the set its own Set Slot; rows sharing a slot are alternatives, and a complete set needs one of every slot."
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
            html += `<li><b>${frappe.utils.escape_html(example.product)}</b>`;
            if ((example.printed || []).length) {
                const printed = example.printed
                    .map((line) => frappe.utils.escape_html(line))
                    .join("\n");
                html += `<pre class="mb-1">${printed}</pre>`;
            }
            const lines = (example.lines || [])
                .map((line) => `<li>${frappe.utils.escape_html(line)}</li>`)
                .join("");
            if (lines) {
                html += `<ul>${lines}</ul>`;
            }
            html += `</li>`;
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
                            "Saving makes this campaign live. The discount type, store, dates, times, quantity and card flag are locked from now on, because the till treats them as the identity of its rows. You can still add items, or change the price or discount percentage; use Enabled to switch a saved row off. To run the same campaign later, duplicate it and change the dates."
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
        render_preview(frm);
    },
    date_from: render_preview,
    date_to: render_preview,
    time_from: render_preview,
    time_to: render_preview,
    weekdays: render_preview,
    quantity: render_preview,
    new_price: render_preview,
    discount_percent: render_preview,
    amount_cap: render_preview,
    receipt_text: render_preview,
});

function on_items_changed(frm) {
    // Used only receipt text type.
    // Row changes do not refresh the parent form's depends_on
    frm.layout?.refresh_dependency?.();
    render_preview(frm);
}

frappe.ui.form.on("RASO Product Discount Item", {
    item_code: render_preview,
    uom: render_preview,
    role: render_preview,
    set_group: render_preview,
    quantity_override: render_preview,
    enabled: render_preview,
    items_add: on_items_changed,
    items_remove: on_items_changed,
    items_delete: on_items_changed,
});
