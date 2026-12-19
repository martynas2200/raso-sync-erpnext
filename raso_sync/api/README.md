# XML API Endpoints for Custom Client Integration

This section is optional. Syncing is normally done via direct database access to RASO's SQL Server database using stored procedures in a background worker task.

However, for advanced setups, or uploading the missing data manually, the app provides XML API endpoints;


## Export Endpoint

**URL**: `/api/method/raso_sync.api.exporter.get`
**Method**: GET/POST
**Role**: caller must have `Raso Sync User` or `System Manager`.
**Parameters**:
- `DataType` (required): 1, 2, 3, 4, 5, or 6
- `FullSync` (optional): 1 for full sync, 0 for incremental
- `dateFrom` (required when FullSync=0): ISO datetime; only records whose `modified` is at or after it are exported.

| DataType | Description    | Frappe DocType         |
|----------|----------------|------------------------|
| 1        | Partners       | `Customer`             |
| 2        | GoodsGroups    | `Item Group`           |
| 3        | Goods          | `Item`                 |
| 4        | GoodsPrices    | `Item Price`           |
| 5        | Discounts      | `RASO Product Discount`|
| 6        | GDiscounts     | `RASO Group Discount`  |


## Import Endpoint

**URL**: `/api/method/raso_sync.api.importer.import_data`
**Method**: POST
**Role**: caller must have `Raso Sync User` or `System Manager`.
**Content-Type**: `application/xml` or `text/xml`
**Request Body**: XML payload (raw body)

**Type Detection**: the root element of the payload decides what it is; there is no `DataType` parameter to pass
- `SalesSync` → processed by sales importer (sales/returns are inferred later per record; a root carrying partner attributes is a client invoice)
- `SalesZReportsDataSync` → processed by Z-report importer
- Any other root element → rejected as unsupported

**Validation / Request Errors**:
- Rejects request if the media type is not `application/xml` or `text/xml` (HTTP 415)
- Rejects request if body is empty (HTTP 400)
- Rejects request if XML is malformed (HTTP 400)
- Rejects request if the root element is not one of the two supported payloads (HTTP 400)
- Returns HTTP 422 if the payload was processed but every record failed; HTTP 200 otherwise

**Response**: JSON Object
```json
{
  "status": "success|partial_success|error",
  "message": "...",
  "results": [
    {
      "receipt_no": "12345",
      "status": "success|accepted|skipped|error",
      "message": "..."
    }
  ]
}
```

- Status semantics:
  - Top-level `status`:
    - `success`: no per-record errors
    - `partial_success`: mix of successful and failed records
    - `error`: all processed records failed, or request-level validation failed before processing
  - Per-record `status`:
    - `success`: invoice created and submitted
    - `accepted`: invoice created but submission failed
    - `skipped`: receipt already imported (duplicate)
    - `error`: record processing failed
- Item matching order for Sales import:
  - If `VCODE` starts with a letter and matches an existing ERPNext Item, use it as `item_code`
  - Otherwise try Item Barcode lookup by `CODE` with leading zeros stripped
  - Then try Item Barcode lookup by raw `CODE`
  - If still not found, use `default_item` from RASO Sync Settings (or fail if not configured)
- Errors saved in error log, and if it is possible, might be also added as comments to the Sales Invoice.
