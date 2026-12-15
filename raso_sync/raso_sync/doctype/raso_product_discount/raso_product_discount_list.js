frappe.listview_settings["RASO Product Discount"] = {
    onload(listview) {
        listview.method = "raso_sync.api.promotions.product_discount_list";
    },
    get_indicator(doc) {
        if (!doc.raso_status) {
            return;
        }
        return frappe.raso.promotion_status.indicator(doc.raso_status);
    },
};
