// Status badge wording shared

frappe.provide("frappe.raso");

frappe.raso.promotion_status = (() => {
    const THEMES = {
        running: "green",
        outside: "orange",
        scheduled: "blue",
        ended: "gray",
        off: "gray",
    };

    return {
        label(status) {
            switch (status) {
                case "running":
                    return __("Running now");
                case "outside":
                    return __("Not now");
                case "scheduled":
                    return __("Starts later");
                case "ended":
                    return __("Ended");
                case "off":
                    return __("Switched off");
                default:
                    return status || "";
            }
        },
        theme(status) {
            return THEMES[status] || "gray";
        },
        indicator(status) {
            return [this.label(status), this.theme(status)];
        },
    };
})();
