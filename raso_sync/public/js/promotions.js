// Promotion presentation shared by every desk screen that lists RASO campaigns:
// the Item and Item Price forms, the discount list views and other apps' modals.

frappe.provide("frappe.raso");

frappe.raso.promotions = (() => {
    const STATUS_LABELS = {
        running: () => __("Running now"),
        outside: () => __("Not now"),
        scheduled: () => __("Starts later"),
        ended: () => __("Ended"),
        off: () => __("Switched off"),
    };

    const STATUS_THEMES = {
        running: "green",
        outside: "orange",
        scheduled: "blue",
        ended: "gray",
        off: "gray",
    };

    function label(status) {
        const translate = STATUS_LABELS[status];
        return translate ? translate() : status || "";
    }

    function theme(status) {
        return STATUS_THEMES[status] || "gray";
    }

    function indicator(status) {
        return [label(status), theme(status)];
    }

    function is_running(row) {
        return row.status === "running";
    }

    function offer_text(row) {
        const parts = [];
        if (row.new_price) {
            parts.push(format_currency(row.new_price));
        }
        if (row.discount_percent) {
            parts.push(`-${Number(row.discount_percent)}%`);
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

    function validity_text(row, { short_dates = true } = {}) {
        const format_date = short_dates
            ? short_date
            : (value) => frappe.datetime.str_to_user(value);
        const dates = [];
        if (row.valid_from) {
            dates.push(format_date(row.valid_from));
        }
        if (row.valid_to && row.valid_to !== row.valid_from) {
            dates.push(format_date(row.valid_to));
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
        return date.format(short_date_format());
    }

    function short_date_format() {
        return frappe.datetime
            .get_user_date_fmt()
            .replace(/[-/.]?y{4}[-/.]?/i, "")
            .replace(/^[-/.]|[-/.]$/, "")
            .toUpperCase();
    }

    function short_time(value) {
        return String(value).slice(0, 5);
    }

    function decorate(row, options) {
        return {
            ...row,
            status_label: label(row.status),
            offer_text: offer_text(row),
            validity_text: validity_text(row, options),
            store_text: row.store_code || __("All shops"),
            running: is_running(row),
        };
    }

    function summary(rows) {
        // Only a promotion the till applies right now changes today's price.
        return (rows || []).filter(is_running).map(offer_text).filter(Boolean).join(", ");
    }

    function can_create() {
        return Boolean(frappe.model.can_create("RASO Product Discount"));
    }

    function new_campaign(item_code) {
        // `frappe.route_options` is consumed while the new document is built and only fills fields that already exist on it.
        frappe.raso_prefill_item = item_code;
        frappe.new_doc("RASO Product Discount");
    }

    function open(row) {
        frappe.set_route("Form", row.doctype, row.name);
    }

    return {
        label,
        theme,
        indicator,
        offer_text,
        validity_text,
        decorate,
        summary,
        can_create,
        new_campaign,
        open,
    };
})();
