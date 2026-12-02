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
- `apim.canadiantire.ca` refused the former PriceAvailability endpoint (v1,
  2026-11-28) and productFamily (2026-12-01) to `curl` with HTTP 403.  All
  requests now go to `www.canadiantire.ca/api/v1/`, where `curl` worked
  (2026-12-01, a few dozen requests).
- There, productFamily returns HTTP 410 for an unknown product code.
- The v2 PriceAvailability (2026-12-01):
  - It answers about the first 100 SKUs of a request, and ignores the others
    without an error.
  - It leaves unknown SKUs out of its response.  It returns HTTP 404 ("Atleast one
    of SKU/Product must be included") for requests about "B" SKUs only or an
    empty code, though not for an unknown 7-digit code.
  - A code which isn't 7 digits, such as `abc` or a formatted code, empties the
    response of a request: valid SKUs are dropped without an error.
  - It returns HTTP 400 if the first SKU of the request is `0381130` or
    `0381101`, valid ones (price $5.99, minimum order quantity 24, null stock).
    They are answered about anywhere else in the request.  A request not
    starting with them never got a 400.
  - `isOnSale` tells that a SKU is on sale, `priceValidUntil` was always null.
