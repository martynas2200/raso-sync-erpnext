frappe.provide("frappe.dashboards.chart_sources");

frappe.dashboards.chart_sources["RASO Receipts by Hour"] = {
    method: "raso_sync.raso_sync.dashboard_chart_source.raso_receipts_by_hour.raso_receipts_by_hour.get",
    filters: [
        {
            fieldname: "period",
            label: __("Period"),
            fieldtype: "Select",
            options: ["Last Week", "Last Month", "Last Quarter", "Last Year", "Select Date Range"],
            default: "Last Month",
        },
        {
            fieldname: "weekday",
            label: __("Weekday"),
            fieldtype: "Select",
            options: [
                "All",
                "Monday",
                "Tuesday",
                "Wednesday",
                "Thursday",
                "Friday",
                "Saturday",
                "Sunday",
            ],
            default: "All",
        },
        {
            fieldname: "date_range",
            label: __("Date Range"),
            fieldtype: "DateRange",
        },
    ],
};
