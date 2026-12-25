<p align="center">
  <img src="./raso_sync/public/raso_icon.svg" alt="Raso Sync Logo" width="80px" style="width:80px; height:auto;" />
</p>

English | [Lietuvių](docs/README_lt.md)

Raso Sync is a Frappe app that keeps ERPNext master data and RASO POS sales data in sync automatically.
Set it up once and leave it as background jobs, a persisted send queue, and configurable scheduling keep data flowing in both directions.

![RASO dashboard with sales and Z report metrics](./docs/screenshots/dashboard_en.png)
*RASO dashboard with sales and Z report metrics*

> **Disclaimer:** This open-source project is not affiliated with, endorsed by, or sponsored by UAB "RASO" (Žirmūnų g. 67A, 09112 Vilnius, Lithuania). The name "RASO" is used only to describe compatibility with "RASO Retail" POS software.

> **Why this exists:** The project was born out of a need for a RASO Retail and ERPNext integration. Commercial ERP pricing is often tiered by database size, where crossing the 1 GB threshold can cost a couple of hundred euros more per month, and syncing your own data can carry additional charges. Thus, we built an open-source alternative that runs on your own servers. No per-sync fees and no database-size limits, which lets you use Raso Retail capabilities fully.

## Features

- Scheduler-driven automation
- Background jobs for fetch, send, and full-sync flows
- Manual run support
- Settings page for POS integration behaviour and sync intervals
- Dashboard workspace with sales and Z report metrics
- Reconciliation report comparing Z reports against imported Sales Invoices
- Status page indicating last import/export times with links to do diagnostics
- Discount Campaigns section on Item and Item Price forms
- Employee to Sales Person mapping
- Ability to send new employee data with login credentials for POS access
- Payment Method mapping
- Logging

![Discount Campaigns section on the Item Pricing tab](./docs/screenshots/item_discount_campaigns_en.png)
*Discount Campaigns section: base price at the till and the promotions that include the item*


## Types of Data Synced

- One-way sync from ERPNext to RASO:
  - Customer
  - Item Group
  - Item
  - Item Price
  - Product discounts (from `RASO Product Discount` doctype)
  - Group discounts and sale prohibitions (from `RASO Group Discount` doctype)
- Import of POS Sales, Invoices and Returns to ERPNext doctypes
- Import of Z Reports

## Installation

Python dependencies are installed by bench itself during the build or app install. It is recommended to use [Frappe Docker](https://github.com/frappe/frappe_docker) images. Simply edit the `apps.json` file, and add `{ "url": "https://github.com/martynas2200/raso-sync-erpnext", "branch": "version-16" }`.

- Scheduler must be enabled.
- Consider enabling `Allow Negative Stock` if auto submit of Sales Invoices is desired.
- Fill out the Raso Sync Settings, upon save, the app updates scheduled jobs.
- The two ERPNext-side requirements are applied by the app as `Property Setter` records tagged with the `Raso Sync` module, created on install and re-checked on every migrate (an existing setter is never overwritten):
  - **`Sales Invoice Item` → `rate` → `precision` = 4** — rates imported from RASO carry more decimals than ERPNext's currency default of 2, so the extra digits would be rounded away.
  - **`Item Barcode` → `uom` → `reqd` = 1** — prices are matched on the barcode's UOM, so a barcode without one never gets a price sent.

### RASO Retail server requirements

- The server must use data provider `KVITAS` (config `63`) with imports enabled (config `61 = 1`).
- Consider setting the value of config 180 to 13 unless the barcodes entered in ERPNext omit the control digits.
- Disable the composite group code setting (config `28 = 0`).
- Set config `73` to the desired export frequency in seconds. Otherwise exports run only once a day, so new sales documents take up to a day to reach the fetch task.
- If goods and price changes should reach the POS quickly, edit server's `settings.xml` and lower `GetDataPeriod` (default 60 minutes, recommended 5-10 minutes). Otherwise a change can take up to an hour to propagate to the POS after ERPNext sends it, because the import record just waits in the RASO import table to be picked up by the next scheduled import.
- The MSSQL server must be reachable from the Frappe host. Inbound firewall rules usually restrict which hosts can connect, so when the Frappe host changes, update the rule to allow the new source. On Windows, allow rules are additive, so the previous rules do not need to be removed, it can be done in the Windows Firewall with Advanced Security (`wf.msc`).
- Recommend setting config `64 = 0` (one export document per shop) as it simplifies payment code mapping.


### Bench Commands for dev environment development

```
bench get-app https://github.com/martynas2200/raso-sync-erpnext
bench config set-common-config --key enable_scheduler --value true
bench --site <site-name> install-app raso_sync
```

Logging verbosity is controlled per site by `raso_sync_log_level` in `site_config.json`, set to one of `DEBUG`, `INFO` (default), `WARNING`, `ERROR`, `CRITICAL`.

## Constraints

### Items and prices

- Items are not sent to RASO if they do not have a barcode and the UOM for that barcode set.
- Item names are cut off after 80 characters so they fit in two lines on the receipt.
- `ExtraQty` (usually number of deposit packages) is `deposit_package_count` multiplied by the barcode UOM's conversion factor.
- A barcode sold in a non-stock UOM is priced from its own active `Item Price` if one exists, otherwise from a derived `stock-UOM price × conversion factor` row rounded to 2 decimals.
- Small note: As we mix different UOMs in the same sale of the same item, package attributes (`PackageContentBarcode`/`PackageContentQty`) are never sent, because RASO over-counts when the same item is scanned in mixed UOMs (it is a bug that needs to be reported); the goods `Name` instead carries a `UOM {factor}x` prefix, which later on is reconciled during Import.

### Price selection and validity

- When picking the price, if multiple valid prices exist for the same item and price list, the one with the most recent `valid_from` date is selected; if there are ties, the most recently modified price is used (ordered by `ip.valid_from DESC, ip.modified DESC`).
- Item prices are always sent without `DateFrom`/`DateTo` (DataType 4). ERPNext resolves which price is effective on the current date and RASO receives that single price, so the POS never has to interpret validity windows. Dated rows belong to DataType 7, where the dates are part of the row identity; a packet mixing both date classes is discarded by RASO.
- A price change takes effect at the next send. Editing an `Item Price` queues it immediately, but a price that changes purely because a `valid_from`/`valid_upto` window opened or closed fires no document event, so the nightly full sync is what propagates it. Keep `full_sync_time` enabled when using validity windows, otherwise an expiring `valid_upto` never reaches RASO and the discount price stays on the till.

### Item groups

- Only the subtree below the configured `Sync Root Item Group` is exported (at any depth); the root group itself is never sent. Its direct children become top-level groups in RASO.
- Keep the item group tree shallow, **never more than 10 levels below the sync root** as the POS stops resolving ancestry after 10 hops upward. Three levels or fewer for anything that relies on level filters or composite codes (should be disabled). Deeper groups still take part in group-based discount membership, but drop out of those features.

### Group Discounts

- `RASO Group Discount` with `Discount Type = Sale Prohibition` blocks the item group, including every group below it, while any enabled window matches. This is the usual alcohol time-restriction pattern, whereas `Discount Type = Group Discount` applies the percentage to every matching line.
- `Schedule Mode = Weekly` repeats on the selected days. Fill both times for a daily window, or leave them empty for the whole day.
- `Schedule Mode = Period` is one continuous window between two dates - it does not mean "every day between those dates".

## Background Jobs

### One-Way Sync Tasks

- **Fetch**: Receives exported data from RASO (reads `ie.usp_SyncDataExport` table)
- **Send**: Sends to RASO (writes to `ie.usp_SyncDataImport` table)

### Scheduler

- Fetch Task `raso_sync.tasks.fetch.execute_fetch_task`
  - The interval is configured in Raso Sync Settings by `fetch_sales_interval_minutes` option.
- Send Queue Check `raso_sync.tasks.send.process_queued_marks`
  - The interval is configured in Raso Sync Settings by `send_check_interval_minutes` option.
  - It processes the persisted send queue and sends changes when due. The queue is stored in the database, so pending changes survive restarts, scheduler delays and worker failures.
- Full Sync Task `raso_sync.tasks.full_sync.execute_full_sync_task`
  - Runs once daily at the configured time (`full_sync_time` setting), mostly for item price records so day-to-day changes to `valid_from`/`valid_to` reach RASO.
  - RASO config `65` ("ar naudoti pilną prekių sinchronizaciją") controls whether the full sync refreshes existing rows:
    - `65 = 1`: existing rows are updated, missing rows added, absent rows disabled.
    - `65 = 0` (default): only missing rows are added and absent rows disabled; existing rows are never refreshed.
    - The flag applies to goods, both price imports and both discount imports; `GoodsGroups` always refreshes.
  - Goods and prices are always sent in two passes — first to update existing rows, then to add missing rows and disable absent ones. The result is correct with either value of config `65` (the second pass is merely redundant when `65 = 1`). Rows are matched by barcode, so existing rows are updated rather than duplicated.

    | Data | Passes |
    | --- | --- |
    | `Customer` | one full sync |
    | `Item Group` | one full sync; ignores config `65` |
    | `Item` | two: update, then add/disable |
    | `Item Price` | two: update, then add/disable |
    | `RASO Group Discount` | one with disabled rules included |
    | `RASO Product Discount` | one with disabled rules included |

- Maintenance Task `raso_sync.tasks.maintenance.execute_maintenance_task`
  - Runs daily to check for previous import errors and retry processing them.

### Sync flow and timers

ERPNext never talks to the POS tills directly as it writes packets to the RASO database, and RASO's `MS3DataExService` polls the database on its own timers and keeps the tills in sync.

```mermaid
sequenceDiagram
    autonumber
    participant ERP as ERPNext (Frappe)
    participant DB as RASO MSSQL
    participant DXS as DataExchangeService (MS3DataExService)
    participant POS as POS tills

    rect rgba(100, 149, 237, 0.15)
    Note over ERP,POS: ERPNext → POS
    Note over ERP: document saved → queued
    ERP->>DB: import packet written<br/>(every send_check_interval_minutes)
    DXS->>DB: GetDataTimer reads and imports the packet<br/>(every GetDataPeriod minutes)
    DXS->>POS: imports applied, data syncs to tills
    end

    rect rgba(60, 179, 113, 0.15)
    Note over POS,ERP: POS → ERPNext
    POS->>DB: sales stored in RASO DB
    DXS->>DB: export written<br/>(every config 73 seconds, otherwise daily)
    ERP->>DB: fetch task reads and imports the export<br/>(every fetch_sales_interval_minutes)
    end
```

- **ERPNext → POS**: saving a document queues the change. The send check runs every `send_check_interval_minutes` and writes the import packet; RASO's data exchange service then picks it up on its next `GetDataPeriod` import cycle (`settings.xml`) and syncs it to the tills.
- **POS → ERPNext**: RASO exports sales on the config `73` cadence (or once a day at the `ExportTime` / config `62`); the fetch task picks them up on its next run.


## Payment Codes

RASO identifies a payment method by a numeric code:

| Default Code | Meaning |
| --- | --- |
| `0` | Cash |
| `1` | Cash in another/foreign currency |
| `2` | Bank card |
| `3` | Coupon |
| `4` | Bottle/can deposit |
| `5` | Third-party coupon |
| `6` | Loyalty (RRLoyDK) money account |
| `7` | Social money |
| `8` | E-shop |
| `9` | Bolt |
| `10` | Employee card |
| `11` | Credit (deferred payment) |
| `12` | Leasing |
| `13` | Wolt |
| `14` | Gift card |



How it works in ERPNext:

- **Map your codes:** in `RASO Sync Settings → Payment Mappings`, link each RASO code your tills send to an ERPNext `Mode of Payment`. A configured row always takes precedence.
- **Fallback if unmapped:** `0` → `Cash`, `2` → `Credit Card`, any other code → `Other`. The fallback only resolves if that `Mode of Payment` exists. You may choose to create a generic `Other` payment method in ERPNext for this purpose, or map used codes explicitly.
- In case of unresolved code, it is written to the Error Log and the payment is skipped on the invoice.
- Rounding codes `1001` (round up) and `1002` (round down) are synthetic. Since they are not actual payment methods, they are never added as invoice payments, and only enable the rounded total so ERPNext absorbs the rounding difference.

> **Custom codes in RASO:** RASO can override the exported code for a payment method before it reaches ERPNext, so the codes you receive may differ from the defaults. With config `64 = 1` (one document per shop + POS), POS-level values apply (they come from the POS's `Settings_private.xml` fields `AdditionalCodePaymentByCash` … `AdditionalCodePaymentBySocMoney`), falling back to the shop-level config when blank. With config `64 = 0`, only the shop-level mapping in **Monitor → shop configuration** applies: `3250–3260` for PayMethods 0–10, `3261` overriding PayMethod 6, `3262` for PayMethod 13, and `3265`/`3266` for the rounding codes (`3263`/`3264` are not used by KVITAS). Check the Error Log for the actual codes before adding mappings.

---

## Optional XML API Endpoints

For advanced setups, the app provides optional XML API endpoints.
See [raso_sync/api/README.md](raso_sync/api/README.md) for details.

---

## Contributing

Found a bug, have an idea, or just a question? Report it in [GitHub Issues](https://github.com/martynas2200/raso-sync-erpnext/issues). Feel free to contribute.

