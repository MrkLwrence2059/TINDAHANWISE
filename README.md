# TindahanWise

TindahanWise is a lightweight Flask + SQLite sari-sari store management app built for local use. It includes product management, inventory tracking, POS sales, pricing simulation, and analytics in English and Tagalog.

## Setup on Windows 11

1. Open a terminal in the project folder.
2. Create a virtual environment:
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   ```
3. Install dependencies:
   ```powershell
   python -m pip install --upgrade pip
   pip install -r requirements.txt
   ```
4. Run the app:
   ```powershell
   python app.py
   ```
5. Open the app in your browser at:
   ```text
   http://127.0.0.1:5000
   ```

## Publish a disposable demo on Vercel

**Demo only, not real store hosting.** There is no login: visitors can see and change demo records. Data can disappear on cold starts/redeployments and differ between server instances. Do not enter real store or customer data. For real use, add authentication and migrate to a persistent hosted database (or use a host with a persistent disk).

1. Commit and push the source, including the Vercel configuration, to your GitHub repository. Never upload `instance/`, `backups/`, database files, or secrets. `.gitignore` and `.vercelignore` exclude local data and private configuration.
2. Open [Vercel New Project](https://vercel.com/new), import `MrkLwrence2059/TINDAHANWISE`, and select the repository root. Use the **Flask** framework preset. The checked-in `vercel.json` sets the build command; leave output-directory and install-command overrides unset.
3. In the project's **Environment Variables**, add `TINDAHANWISE_SECRET_KEY` for Production and Preview. Generate a random value locally and copy it to the clipboard without putting it in source code:
   ```powershell
   .\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(48))" | Set-Clipboard
   ```
   Paste it into Vercel, then clear the clipboard with `Set-Clipboard -Value ''`. Keep the same secret across deployments to preserve session validity. Never paste it into chat or commit it.
4. Click **Deploy**. On Vercel, the automatically supplied `VERCEL=1` enables demo mode, requires the environment secret, and enables secure cookies. A fresh empty SQLite database is initialized under the runtime's temporary directory. Any `TINDAHANWISE_DB_PATH` override is ignored on Vercel so a bundled store database cannot be used accidentally. Local database behavior is unchanged.
5. Open the deployment URL. Verify the demo warning, styles, both languages, adding a fictitious product, and checkout. If sharing with others, review Vercel's Deployment Protection settings first. Do not disable protection if you need to restrict access.

`vercel_build.py` copies `static/` to generated `public/static/` so Vercel serves CSS, JavaScript, and images at the existing URLs. The generated folder is not committed. No demo seed or local store database is uploaded. The app starts empty; use fictitious records to try it out.

If deployment fails with “Production requires TINDAHANWISE_SECRET_KEY or SECRET_KEY,” configure the secret for that deployment's environment and redeploy. Check **Runtime Logs** for other errors. Local tests do not verify your Vercel account, deployed URL, CDN, or platform settings; complete step 5 after publishing.

See [Vercel's Flask deployment documentation](https://vercel.com/docs/frameworks/backend/flask).

## Troubleshooting checkout

If Benta shows “Sale failed.”, check the Flask terminal for the logged exception. Transaction numbers increment for each sale on the same Manila date. A regression test covers two consecutive checkouts, including saved sale items, stock movements, and stock deductions.

After updating the code, restart the app and retry checkout. Do not delete the database to resolve a transaction-number conflict; existing sales should be preserved.

## Pages and usage

- Dashboard: sales summary, daily totals, low-stock watchlist, and recent transactions. To undo an accidentally recorded sale, select **Delete** in Recent Sales, review its items, and confirm. This permanently removes the sale from reports and restores its quantities to inventory, including archived products without reactivating them. **Cancel** changes nothing.
- Paninda / Products: add, edit, archive, restore, and permanently delete products. Select **Delete** beside an active or archived product, review the warning, then select **Yes, permanently delete**; **Cancel** leaves it unchanged. Deletion removes the product and its stock history, and is allowed only for products without recorded sales. Products with sales must use Archive to preserve reports. A beginner’s guide stays hidden until **Tutorial** is selected. It explains each field in English or Tagalog, with coffee pricing examples, current-stock versus minimum-stock guidance, and steps for adding a product.
- Imbentaryo / Inventory: restock stock, make stock adjustments, and review movement history.
- Benta / Sales: add products to the cart, calculate totals, accept payment, and complete a sale.
- Pricing Simulator: a large-print, bilingual three-step flow. **1. What did you buy?** Enter the batch cost and quantity to see cost per unit live; money accepts `800`, `800.00`, `₱800`, and `1,200`. An optional existing-product selection prefills its unit/current selling price and displays its saved cost. Bought-as sack/box/pack/case is a label, not a stock conversion. **2. Suggested price:** choose 10%, 15%, 20%, 25%, a custom markup on cost, or fixed peso profit. Suggestions round **up** to ₱0.25, ₱0.50, or ₱1 (default); exact suggestion and break-even cost stay visible. **3. Compare and adjust:** compare suggested and manual prices, profit per unit, gross margin, revenue, product cost, and gross profit. Blank expected quantity means the entire batch; larger forecasts assume replenishment at the same unit cost. Kg/liters allow up to three decimal places; pieces/bottles/packs/sachets/other are whole counts. Loss and break-even notices include text, not just color. These are estimates, not guaranteed earnings; gross profit excludes other expenses. Example: ₱800 for 12 Coke pieces gives ₱66.67 cost each; 15% markup gives ₱76.67 exact → ₱77 suggested, ₱10.33 profit each, 13.4% gross margin, ₱924 revenue, ₱800 product cost, and ₱124 gross profit. All arithmetic uses server-side Decimal values without rounding unit cost for projections. JavaScript enables live previews; Calculate provides a normal form fallback. Nothing saves during estimates. **Apply price** separately selects an active product, then shows its name and old → new price for confirmation. Cost updates require the separate checkbox; leaving it unchecked preserves cost. Cancel saves nothing. Stale confirmations are rejected if the product changed. Saving rounds to centavos and changes only the chosen product's price (and explicitly approved cost), never stock, sales, or unit.
- Analytics: review trends, best sellers, and low-stock inventory.

In Paninda, Category is an optional plain text box in Add and Edit Product. Type a category name or leave it blank. There are no preset suggestions or helper descriptions below the field. Existing saved categories remain unchanged.

Use the **US flag** for English or the **Philippines flag** for Filipino. Both language controls have accessible labels and use local flag images.

## Database explanation

The app uses SQLite with these main tables:

- products: product name, category, unit, cost prices, selling prices, stock levels, minimum stock thresholds, and activity state.
- sales: sale records with transaction number, total amount, amount received, change, and created timestamp.
- sale_number_sequences: persistent daily serial counters, initialized from existing sale numbers. Counters survive sale deletion so deleted transaction numbers are not reused, even after deleting all sales.
- sale_items: per-sale snapshots of product name, quantity, unit cost, unit price, and subtotal to preserve historical accuracy.
- stock_movements: product stock history for initial stock, sales, restocks, and manual adjustments.
- purchase_batches: original/actual/loss/sellable/remaining quantities, itemized expenses, supplier/date, provenance, and remaining cost basis. Per-unit cost is derived from the exact batch cost and quantity rather than stored as a prematurely rounded value.
- batch_allocations: exact FIFO quantities and costs consumed by a sale item or adjustment.
- batch_corrections: old/new measurement, loss and remaining quantities with a reason and timestamp.
- checkout_receipts: hashed submission identifiers retained after sale deletion to prevent replay.

Money is stored in centavos as integers to avoid floating-point rounding issues and to match the Filipino peso workflow. Historical sales always read the stored snapshot values instead of current product prices so profit calculations remain accurate even after a product's price changes later.

## Safe database upgrades and backups

**Never delete or reset the store database to upgrade or fix an error.** Stop the app before an upgrade and keep both the old source and a consistent SQLite backup. This upgrade's pre-change snapshot is in `backups\before-batch-upgrade-20261017-204152`.

The default database is `instance\tindahanwise.db`. Set `TINDAHANWISE_DB_PATH` before starting Python to use a different file. Versioned migration is automatic on first use; alternatively run it explicitly:

```powershell
.\.venv\Scripts\python.exe migrations.py --database .\instance\tindahanwise.db
```

Migration version 1 uses a transaction, creates a timestamped SQLite backup beside an existing database before changing it, preserves record IDs and sequence high-water marks, and checks foreign keys before committing. Re-running it does not duplicate records. Unrecognized schemas fail safely rather than guessing how to convert them. Inspect a copy first if other software has customized the schema. New quantity columns store canonical decimal text; application connections read `Decimal`, while FIFO quantities use integer thousandths. SQL quantity comparisons must be numeric, not lexical text comparisons.

Historical sales retain their saved costs. Legacy stock becomes an explicitly labeled opening batch at the saved product cost; unavailable historic purchase provenance is not invented. Legacy sale reversals without allocations create labeled return batches. A documented positive legacy movement without a batch can be reconciled on reversal only when it exactly explains the stock difference; its valuation uses the saved product cost and is labeled as legacy. Unexplained differences stop the transaction.

To restore, stop all app processes, retain the current database for investigation, and restore the matching database backup **with the matching source version** to a separate path. Start using `TINDAHANWISE_DB_PATH` pointing to that restored file and verify records before switching back. Do not copy a live database file with Windows Explorer; use SQLite's backup API (as the migration does), or stop all connections first. Secure backups: they contain store records.

For a separate, optional demo database (never run this against real stock):

```powershell
$env:TINDAHANWISE_DB_PATH = "$PWD\instance\demo.db"
.\.venv\Scripts\python.exe seed_demo.py
.\.venv\Scripts\python.exe app.py
```

The seed is atomic, uses generated IDs and FIFO allocations, and inserts nothing if records already exist. Remove the environment override to return to the real store:

```powershell
Remove-Item Env:TINDAHANWISE_DB_PATH
```

## Fractional stock, purchases, and FIFO

- Kg and liter aliases accept quantities down to `0.001`; other units remain whole counts. Money accepts `1200`, `1,200`, `₱1200`, and `₱1,200`; malformed, negative, non-finite, and oversized values are rejected. Monetary amounts and individual quantities are bounded at 1,000,000,000. Totals use decimal arithmetic and HALF_UP centavo rounding.
- **Receive a purchase batch** records the entire purchase cost, original quantity, actual measurement, loss, delivery/transport/loading/other expenses, supplier, and purchase date. Enter expenses once only; there is no separate expenses ledger or automatic import. Sellable quantity is actual quantity minus loss. Receiving stock does **not** overwrite the product's saved cost.
- **Estimated** receipts add zero available stock. Use **Verify / correct measurement** after weighing the entire purchase; provide the complete measurement, loss, and a reason. Only verified sellable stock becomes available.
- FIFO consumes oldest purchase dates first, then batch IDs. Each partial sale stores its exact cost allocations; restocking and later price changes cannot rewrite historical profit. Cumulative centavo rounding allocates the batch cost exactly when exhausted.
- Corrections change the remaining quantity and remaining cost basis, never earlier sale costs. A correction cannot reduce sellable quantity below what was already removed or leave cost without stock. Enter the whole-batch measurement, not remaining stock. The audit table records previous/new measurements and the reason.
- Negative stock adjustments consume FIFO stock (for damage/loss); positive adjustments create a separately labeled batch at the saved product cost. They do not represent additional sales. Deleting a sale restores its precise batch allocations without reactivating archived products. Purchase details show quantities sold separately from manual removals.
- Checkout locks before re-reading current products, prices, and stock; any failure rolls back the entire transaction. Changed cart prices require **Accept current prices**, then a separate sale confirmation. Server-side replay receipts prevent duplicate checkout even after a sale is deleted. A cart supports up to 40 different products.
- Dashboard and analytics use saved sale-item COGS, not current product cost. Reports show gross profit, not net income after other expenses. Purchase batches and correction history remain stored; movement/correction tables show the latest 100 matching records.

## Bulk pricing examples

Choose unknown/estimated sack weight to compare **25 kg, 50 kg, and custom weight**, or enter measured actual weight. Estimates are labeled and never add inventory. Total batch cost = purchase cost + entered expenses; unit cost = total batch cost / (weight − loss). Do not re-enter an expense already included in the purchase amount.

For ₱2,600 without loss or expenses: 25 kg costs ₱104/kg and 50 kg costs ₱52/kg. At **15% markup on cost**, exact suggested prices are ₱119.60 and ₱59.80. A **25% target margin** on ₱52 gives approximately ₱69.33, before any selected upward price increment. Markup divides profit by cost; margin divides profit by selling price. Fixed peso profit remains available. All projections exclude expenses not included in the batch. Apply Price remains a separate, reviewed operation and never modifies stock or purchase records.

## Runtime and security configuration

- Local start, without activation: `.\.venv\Scripts\python.exe app.py`; open `http://127.0.0.1:5000`. Debug is disabled and the development server binds to localhost.
- `TINDAHANWISE_SECRET_KEY` (or fallback `SECRET_KEY`): a strong random secret of at least 32 characters and 8 distinct characters. Production requires it. Keep it private and persistent; do not put it in source or screenshots. Changing it invalidates existing sessions/carts.
- Without an environment secret in local mode, a random key is generated once in `instance\.secret_key`. Keep this file private using Windows file permissions. Do not commit it or database backups.
- `TINDAHANWISE_ENV=production` requires an environment secret and enables Secure cookies. Use HTTPS with a production WSGI server/reverse proxy; Flask's development server is not a production server. Cookies are HttpOnly and SameSite=Lax in both modes.
- All state-changing forms require session-bound CSRF tokens; live pricing uses the same token via `X-CSRF-Token`. Reload an expired form rather than disabling protection. Language return links are restricted to the same origin.
- This local single-store application has **no login/access-control system**. Do not expose it publicly or to untrusted network users. CSRF protection is not authentication.
- No new runtime dependencies are required; `requirements.txt` remains the installation source.

## Checking the live change display

In Benta, add a product priced at ₱35.00 with quantity 1, then enter ₱50.00 in Amount Received. Change should update to ₱15.00 before confirming the sale. After JavaScript updates, use Ctrl+F5 to reload the latest script.

Run the frontend regression checks with Node.js (no package installation needed):

```powershell
node --test tests\test_frontend.cjs
```

These checks exercise change-input and mobile-menu handlers with a simulated document; they do not replace visual browser testing.

## Testing checklist

Run the related backend regression checks using isolated temporary databases (no real store records are modified):

```powershell
.\.venv\Scripts\python.exe -m pytest -q
node --test tests\test_frontend.cjs
```

## Latest upgrade verification

| Check | Result | Coverage |
| --- | --- | --- |
| Python regression suite | 454 passed | Existing workflows plus fractional quantities, FIFO, corrections/reversals, checkout rollback/replay, migration preservation, pricing, CSRF, secrets, and seed atomicity. |
| Node frontend suite | 4 passed | Live change calculation, grouped payment values, mobile-menu hooks, and missing optional elements. |
| Automated Microsoft Edge browser checks | 45 views passed; no JavaScript exceptions | All main pages and deletion/price-confirmation views in English and Tagalog, 1365px and 390px widths, expanded mobile inventory/product forms, no horizontal page overflow, mobile navigation, and CSRF fields. |
| Browser business workflows | Passed on a disposable database | Estimated receipt → measured weight/loss correction → fractional sale; live change; concurrent price change requiring review; archive/restore/delete; exact inventory restoration on sale deletion; live 25/50/custom/actual weight estimates in both languages. |
| Migration on a consistent copy of the real store | Passed | All existing values/IDs preserved, integrity `ok`, no foreign-key errors, generated backup verified, repeat migration changes nothing. Synthetic historical sales are covered by the regression tests. |
| Real database preservation | Confirmed | Original file hash and records match the pre-upgrade snapshot; still schema version 0. No reset, seed, or migration was run against real inventory. Migration runs at the next application initialization. |

Browser checks used a temporary local server and database; both were cleaned up. Browser tooling was installed only in the assistant's session workspace, not added to runtime dependencies. Public hosting, authentication, production HTTPS, multi-user load, and browsers other than Edge were not validated. This remains a local-only application.

## Upgrade changed-file report

Compared with the source backup taken immediately before this upgrade; the earlier Mango redesign is retained. No existing regression test files were changed, and runtime dependencies are unchanged.

| File | Change |
| --- | --- |
| [app.py](app.py) | Integrates exact quantities, batch inventory, authoritative checkout, revised pricing, and secure request handling. |
| [database.py](database.py) | Decimal quantity conversion, versioned initialization cache, foreign keys, and Flask connection cleanup. |
| [schema.sql](schema.sql) | Fractional quantity storage and saved sale-item cost/unit snapshots. |
| [quantities.py](quantities.py) — new | Shared strict quantity/money parsing and exact monetary rounding. |
| [ledger.py](ledger.py) — new | FIFO batches, allocation costs, corrections, stock reconciliation, and reversals. |
| [ledger.sql](ledger.sql) — new | Purchase batches, allocations, correction audit, and checkout replay receipt tables. |
| [migrations.py](migrations.py) — new | Transactional version-1 migration with consistent backup, data checks, and safe reruns. |
| [store.py](store.py) — new | Validated transactional inventory, product, cart, and checkout services. |
| [security.py](security.py) — new | Persistent/environment secrets, CSRF protection, cookie configuration, and safe return URLs. |
| [seed_demo.py](seed_demo.py) | Atomic, idempotent demo data with generated IDs and FIFO allocations. |
| [translations.py](translations.py) | Bilingual weight, expense, markup/margin, and pricing messages; inventory dictionary integration. |
| [inventory_translations.py](inventory_translations.py) — new | English/Tagalog purchase, correction, cart, and validation labels. |
| [static/js/app.js](static/js/app.js) | Live weight/expense pricing, conditional input states, reviewed-price readiness, and formatted payment handling. |
| [static/style.css](static/style.css) | Mango-compatible weight scenarios, batch history, and responsive inventory controls. |
| [templates/base.html](templates/base.html) | Makes CSRF protection available to live requests. |
| [templates/products.html](templates/products.html) | Fractional product quantities, flexible money fields, and CSRF fields. |
| [templates/inventory.html](templates/inventory.html) | Batch receipts, expenses, estimated/measured correction forms, and detailed cost/history displays. |
| [templates/sales.html](templates/sales.html) | Fractional cart controls, current-price review, CSRF, and independent Clear Cart form. |
| [templates/pricing_simulator.html](templates/pricing_simulator.html) | Estimated/actual weights, loss, expenses, scenario comparisons, and target margin. |
| [templates/delete_product.html](templates/delete_product.html) | CSRF-protected product deletion confirmation. |
| [templates/delete_sale.html](templates/delete_sale.html) | CSRF-protected sale deletion confirmation. |
| [tests/conftest.py](tests/conftest.py) — new | Keeps legacy business tests isolated from CSRF; new integration/security tests explicitly exercise protection. |
| [tests/test_bulk_weights.py](tests/test_bulk_weights.py) — new | Weight scenarios, expenses/loss, markup/margin, invalid input, and bilingual pricing tests. |
| [tests/test_fifo_inventory.py](tests/test_fifo_inventory.py) — new | Fractional FIFO consumption, authoritative checkout, corrections, reversals, and rollback tests. |
| [tests/test_migrations.py](tests/test_migrations.py) — new | Preservation of legacy records, IDs/sequences/schema objects, backups, reruns, and failure rollback. |
| [tests/test_security.py](tests/test_security.py) — new | Secret configuration, cookies, CSRF, safe redirects, and production behavior tests. |
| [tests/test_upgrade_integration.py](tests/test_upgrade_integration.py) — new | End-to-end bilingual protected workflows, seed safety, cost display, and legacy reconciliation tests. |
| [pytest.ini](pytest.ini) — new | Restricts discovery to tests and excludes backups/local data. |
| [.gitignore](.gitignore) | Excludes private configuration, secrets, databases, sidecar files, and backups. |
| [README.md](README.md) | Updated startup, safe migration/recovery, FIFO/pricing rules, security settings, and verification report. |

## Notes for development

- The app is intentionally simple and easy to understand.
- No ORM is used; SQL is kept explicit and readable.
- The database is initialized automatically when the app starts.
- Real store use remains local-only; Vercel hosting is supported only as a disposable demo, not as a multi-user production system.
