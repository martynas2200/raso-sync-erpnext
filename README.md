<p align="center">
  <img src="./raso_sync/public/raso_icon.svg" alt="Raso Sync Logo" width="200" style="width:200px; height:auto;" />
</p>

Raso Sync is a Frappe app that keeps ERPNext master data and RASO POS sales data in sync automatically.
Set it up once and leave it as background jobs, a persisted send queue, and configurable scheduling keep data flowing in both directions.

> **Disclaimer:** This open-source project is not affiliated with, endorsed by, or sponsored by UAB "RASO" (Žirmūnų g. 67A, 09112 Vilnius, Lithuania). The name "RASO" is used only to describe compatibility with "RASO Retail" POS software.

> **Why this exists:** The project was born out of a real need for a RASO Retail ↔ ERPNext integration. We weren't particularly fond of the commercial ERP pricing model, where crossing the magical 1 GB database threshold could cost additional couple of hundreds of euros per month, and even syncing your own data came with additional charges. So we built an open-source alternative. No per-sync fees, no database-size surprises, which allows your data flow freely, and utilise Raso Retail capabilities fully.

## Features

- Scheduler-driven automation
- Background jobs for fetch, send, and full-sync flows
- Manual run support
- Settings page for POS integration behaviour and sync intervals
- Dashboard workspace with sales and Z report metrics
- Reconciliation report comparing Z reports against imported Sales Invoices
- Status page indicating last import/export times with links to do diagnostics
- Logging
- Employee to Sales Person mapping
- Sending new employee data for access and login credentials
- Payment Method mapping
- Default item handling for unmatched items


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

- Scheduler must be enabled in Frappe setup to run background jobs.
- Consider enabling `Allow Negative Stock` if auto submit of Sales Invoices is desired.
- Logging verbosity is controlled per site by `raso_sync_log_level` in `site_config.json` — one of `DEBUG`, `INFO` (default), `WARNING`, `ERROR`, `CRITICAL`.
- The two ERPNext-side requirements are applied by the app as `Property Setter` records tagged with the `Raso Sync` module, created on install and re-checked on every migrate (an existing setter is never overwritten):
  - **`Sales Invoice Item` → `rate` → `precision` = 4** — rates imported from RASO carry more decimals than ERPNext's currency default of 2, so the extra digits would be rounded away.
  - **`Item Barcode` → `uom` → `reqd` = 1** — prices are matched on the barcode's UOM, so a barcode without one never gets a price sent.
- Fill out the Raso Sync Settings, upon save, the app updates scheduled jobs.

Python dependencies are installed by bench itself. A custom image (see [Frappe Docker documentation](https://github.com/frappe/frappe_docker)) is only required when pip cannot find a wheel for the target platform.

### RASO Retail server requirements

- The server must use data provider `KVITAS` (config `63`) with imports enabled (config `61 = 1`).
- Consider setting the value of config 180 to 13 unless the barcodes entered in ERPNext omit the control digits.
- Disable the composite group code setting (config `28 = 0`).
- Set config `73` to the desired export frequency in seconds. Otherwise exports run only once a day, so new sales documents take up to a day to reach the fetch task.
- If goods and price changes should reach the POS quickly, edit `settings.xml` and lower `GetDataPeriod` (default 60 minutes, recommended 5-10 minutes). Otherwise a change can take up to an hour to propagate to the POS after ERPNext sends it, because the import record just waits in the RASO import table to be picked up by the next scheduled import.
- The MSSQL server must be reachable from the Frappe host. Inbound firewall rules usually restrict which hosts can connect, so when the Frappe host changes, update the rule to allow the new source. On Windows, allow rules are additive, so the previous rules do not need to be removed, it can be done in the Windows Firewall with Advanced Security (`wf.msc`).


### Bench Commands for dev environment development

```
bench get-app https://github.com/martynas2200/raso-sync-erpnext
bench config set-common-config --key enable_scheduler --value true
bench --site <site-name> install-app raso_sync
```

## Constraints

### Items and prices

- Items are not sent to RASO if they do not have a barcode and the UOM for that barcode set.
- Item names are cut off after 80 characters so they fit in two lines on the receipt.
- `ExtraQty` (usually deposit packages) is `deposit_package_count` multiplied by the barcode UOM's conversion factor when the barcode is sold in a non-stock UOM.
- A barcode sold in a non-stock UOM is priced from its own active `Item Price` if one exists, otherwise from a derived `stock-UOM price × conversion factor` row rounded to 2 decimals. Package attributes (`PackageContentBarcode`/`PackageContentQty`) are never sent, because RASO over-counts when the same item is scanned in mixed UOMs (the bug needs to be reported); the goods `Name` instead carries a `UOM {factor}x` prefix, within the 80-character cut.

### Price selection and validity

- When picking the price, if multiple valid prices exist for the same item and price list, the one with the most recent `valid_from` date is selected; if there are ties, the most recently modified price is used (ordered by `ip.valid_from DESC, ip.modified DESC`).
- Item prices are always sent without `DateFrom`/`DateTo` (DataType 4). ERPNext resolves which price is effective on the current date and RASO receives that single price, so the POS never has to interpret validity windows. Dated rows belong to DataType 7, where the dates are part of the row identity; a packet mixing both date classes is discarded by RASO.
- A price change takes effect at the next send. Editing an `Item Price` queues it immediately, but a price that changes purely because a `valid_from`/`valid_upto` window opened or closed fires no document event, so the nightly full sync is what propagates it. Keep `full_sync_time` enabled when using validity windows, otherwise an expiring `valid_upto` never reaches RASO and the discount price stays on the till.

### Item groups

- Only the subtree below the configured `Sync Root Item Group` is exported (at any depth), and the root group itself is never sent. Its direct children are sent as `Level` 1 without `ParentCode`, so they become top-level groups in RASO.
- Keep the item group tree shallow, **never more than 10 levels below the sync root** as the POS stops resolving ancestry after 10 hops upward. Three levels or fewer for anything that relies on level filters or composite codes (should be disabled). Deeper groups still take part in group-based discount membership, but drop out of those features.

### Group Discounts

- `RASO Group Discount` with `Discount Type = Sale Prohibition` blocks the item group, including every group below it, while any enabled window matches. This is the usual alcohol time-restriction pat, whereas `Discount Type = Group Discount` applies the percentage to every matching line.
- `Schedule Mode = Weekly` repeats on the selected days. Fill both times for a daily window, or leave them empty for the whole day.
- `Schedule Mode = Period` is one continuous window between two dates - it does not mean "every day between those dates".

## Background Jobs & Task Logs

### One-Way Sync Tasks

- **Fetch**: Receives exported data from RASO (reads `ie.usp_SyncDataExport` table)
- **Send**: Sends to RASO (writes to `ie.usp_SyncDataImport` table)

### Scheduler

- Fetch Task `raso_sync.tasks.fetch.execute_fetch_task`
  - The interval is configured in Raso Sync Settings by `fetch_sales_interval_minutes` option.
- Send Queue Check `raso_sync.tasks.send.process_queued_marks`
  - The interval is configured in Raso Sync Settings by `send_check_interval_minutes` option.
  - The task reads `RASO Sync Queue Doc` rows and possibly enqueues `raso_sync.tasks.send.execute_send_task` for relevant documents.
  - This replaces the earlier approach that used cache marks + a 15-minute recent-modified window. No oversending, and the DB-backed queue is more trustworthy and resilient because pending changes survive process restarts, scheduler delays, worker failures, etc.
- Full Sync Task `raso_sync.tasks.full_sync.execute_full_sync_task`
  - Runs once daily at the configured time (`full_sync_time` setting), mostly for item price records so day-to-day changes to `valid_from`/`valid_to` reach RASO.
  - RASO config `65` ("ar naudoti pilną prekių sinchronizaciją") controls what `FullSync=1` does:
    - `65 = 1`: upsert and disable.
    - `65 = 0` (default): insert only rows missing from RASO and disable rows absent from the packet — existing rows are never refreshed.
    - Despite the "goods only" wording, the flag gates the goods import, both price imports and the discount imports. `GoodsGroups` is the exception: its import procedure never reads config `65`, so `FullSync=1` always upserts and disables there.
  - The app cannot read or mirror config `65`, so it always sends both passes where updates matter. This is correct for `65 = 0` and merely redundant for `65 = 1`.
  - What the nightly run sends, in order. Goods and prices go out in two passes: `FullSync=0` updates existing rows and re-enables rows that came back, while `FullSync=1` inserts rows missing from RASO and disables rows absent from the packet. Till rows are matched by barcode, so an existing row is updated rather than re-inserted:

    | Data | Passes |
    | --- | --- |
    | `Customer` | one, `FullSync=1` |
    | `Item Group` (`GoodsGroups`) | one, `FullSync=1` — import ignores config `65` |
    | `Item` (`Goods`) | two: `FullSync=0`, then `FullSync=1` |
    | `Item Price` (`GoodsPrices`) | two: `FullSync=0`, then `FullSync=1` |
    | `RASO Group Discount` | one, always `FullSync="0"` — complete rule set, disabled rules included |
    | `RASO Product Discount` | one, always `FullSync="0"` |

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
    Note over ERP: document saved → queue mark
    ERP->>DB: execute_send_task inserts ie.usp_SyncDataImport<br/>(runs every send_check_interval_minutes)
    DXS->>DB: GetDataTimer reads and imports the packet<br/>(every GetDataPeriod minutes)
    DXS->>POS: imports applied, data syncs to tills
    end

    rect rgba(60, 179, 113, 0.15)
    Note over POS,ERP: POS → ERPNext
    POS->>DB: sales stored in RASO DB
    DXS->>DB: ExportPeriodTimer writes ie.usp_SyncDataExport<br/>(every config 73 seconds, otherwise daily)
    ERP->>DB: execute_fetch_task reads and imports the export<br/>(every fetch_sales_interval_minutes)
    end
```

- **ERPNext → POS**: saving a document only queues a mark. `process_queued_marks` runs every `send_check_interval_minutes` and inserts import XML data; the DataExchangeService then picks it up on its next `GetDataPeriod` import cycle (`settings.xml`) and syncs it to the tills.
- **POS → ERPNext**: the DataExchangeService writes export data on the config `73` cadence (or once a day at the `ExportTime` / config `62`); fetch task picks it up on its next run.

---

## Optional XML API Endpoints

For advanced setups, the app provides optional XML API endpoints.
See [raso_sync/api/README.md](raso_sync/api/README.md) for details.

