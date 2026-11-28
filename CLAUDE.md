# CanadianTracker

## Checks

- `poetry run pytest` is fine to run after any change.
- Run black, flake8, isort and basedpyright only before committing, not after
  each change.  basedpyright reports no errors: keep it that way.

## Pitfalls

- The listing request loop of `ProductInventory` retries forever on any
  exception other than `FetcherUnavailableError`.  A test fake with a wrong
  signature (the parameter must be named `page_number`) hangs the tests instead
  of failing them.  Patch `triangle.time.sleep` in tests.
- `ProductRepository` only commits its session when asked to or in `__del__`.
  The CLI commits when the command finishes, and the scrapes periodically.
- Interrupting a flush rolls back the whole transaction.  Write to the database
  within `utils.database_write()`, each block leaving it consistent.
- A schema change needs a migration in
  `src/canadiantracker/migrations/versions/` and an update of
  `ProductRepository.ALEMBIC_REVISION`.
- The `chromium` fetch backend must not start the browser: the user does.
- The `*.sqlite` and `*.log` files at the root are the user's scrape data.  Don't
  modify them.  Test against a scratch database, limiting live scrapes with the
  `--dev-max-*` options.

## Observed behaviour of the retailer's API (2026-11-27)

These are observations, not documented guarantees.

- Listings are unstable: pages can come back empty or short, and entries shift
  between pages.  One pass over the Home category listed 63 of its 18257 entries
  twice, and so saw as many products fewer.
- Scraping a category and scraping its subcategories yielded different sets of
  products.  Unstable listings explain at least part of the difference.  The
  intent is to scrape both and collect as many products as possible.
- The listing of an unknown category ID returns unrelated products.
- The category level passed to the listing request has no effect.
- `curl` got HTTP 403 on productFamily requests.  With a fresh Chromium profile,
  they worked.
- The former PriceAvailability endpoint (v1, on `apim.canadiantire.ca`) refused
  all requests with HTTP 403 (2026-11-28).  The v2 one used by the product pages,
  on `www.canadiantire.ca`, worked with `curl` and Chromium.
- The v2 PriceAvailability leaves unknown SKUs out of its response, but returns
  HTTP 404 if that leaves none.  It seemed not to know the "B" SKUs.  `isOnSale`
  tells that a SKU is on sale, `priceValidUntil` was always null.
