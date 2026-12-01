================
Canadian Tracker
================

Canadian Tracker tracks the inventory and prices of your favorite canadian
retailer using the internal API that powers
`CanadianTire.ca <https://www.canadiantire.ca>`_.

Due to the design of the Canadian Tire API and its relatively poor
performance, it does so in two steps implemented as the following commands:
``ct scrape products`` (which also fetches SKUs) and ``ct scrape prices``.

All functionality is available through the ``ct`` command:

- ``ct init``: create an empty database
- ``ct upgrade``: upgrade the schema of a database
- ``ct db``: show the contents of the database
- ``ct scrape``: fetch products, SKUs and prices
- ``ct price-history``: print the price history of a SKU
- ``ct prune-samples``: prune redundant price samples
- ``ct serve``: serve the web interface and REST API
- ``ct api``: send individual requests to the retailer's API, to explore it
  (``--raw`` shows the complete response data)

Use ``--help`` on any of the commands for more information on their role and options.

Getting Started
---------------

Canadian Tracker uses `poetry` to manage its Python dependencies. As such, you
can easily run the project from the development tree:

.. code-block:: console

  # Install all dependencies to a virtual environment
  $ poetry install

``ct --install-completion`` sets up the completion of ``ct`` commands in your
shell, by modifying its configuration (``--show-completion`` prints the script
instead).  Completion works where ``ct`` is in the ``PATH``, such as in the
activated virtual environment, not through ``poetry run``.

Create an empty database:

.. code-block:: console

  $ poetry run ct init

The commands using a database take its path from the ``--db-path`` option or the
``CT_DB_PATH`` environment variable, ``inventory.sqlite`` in the current
directory by default.  Only ``ct init`` creates a database, the other commands
fail if there is none.

``ct upgrade`` upgrades the database if its schema is out of date, as do
``ct scrape`` and ``ct prune-samples``.  An upgrade that fails leaves the
database unchanged.  After an upgrade, the database is vacuumed to give back the
unused space, which temporarily needs more disk space.  The other commands require an up-to-date database.

You are then ready to start scraping the inventory, to get an up-to-date list
of products and their SKUs:

.. code-block:: console:

  $ poetry run ct scrape products

By default, products are listed from all categories of the category tree, which
takes a long time.  ``--category-levels`` restricts this to a comma-separated
list of levels of the tree, 1 being the top level.  Different levels can yield
different products.

Alternatively, list the products of specific categories, whose IDs are shown by
``ct api categories``:

.. code-block:: console

  $ poetry run ct scrape products DC0001337 DC0001812

Each argument is a category selector:

===========  ===============================================
Selector     Categories selected
===========  ===============================================
``ID``       that category only
``ID/*``     its immediate subcategories
``ID/**``    its subcategories at any depth
``ID/*/*``   the subcategories of its subcategories
``*``        the top level categories
``*/*``      the second level categories
``**``       all categories
===========  ===============================================

``/*`` and ``/**`` don't include the category they apply to, and a selector
matching no category is an error.  Quote the selectors containing ``*``, to
protect them from the shell.  For example, to list the products of a category and
of all those under it:

.. code-block:: console

  $ poetry run ct scrape products DC0000001 'DC0000001/**'

A category selected several times is only listed once.

The first page of each selected category is requested before listing the
products, to count the pages and show the progress of the scrape.

``--older-than`` skips the categories completely listed recently, none by
default.  For example, ``--older-than 1`` resumes a scrape which didn't finish
today.  Listings vary from one time to the next, so listing a category again can
find more products.

The retailer's API sometimes returns a page lacking products.  Such a page is
requested again a few times, and reported at the end of the run if still
incomplete.  The last page of a category is not checked.

``scrape products`` records the SKU and current price of the products having a
single SKU, as the listing gives them.  For the others, it fetches their SKUs
right after meeting them, once per run for a product listed in several
categories, and unless they were checked in the last 7 days, see
``--skus-older-than``.  ``--no-skus`` only lists the products.  A product which
can't be fetched after a few tries is skipped, and reported at the end.  The scrape
stops if the retailer keeps refusing the requests (HTTP 403), or if the responses
about many products in a row can't be understood.  The limits described below
cover these requests too.

``scrape skus`` does the same for products which listing doesn't reach, such as
those not yet listed with their SKUs.  It skips the products checked in the last 7
days, see ``--older-than``.  To only fetch the SKUs of some products, whether
recently checked or not, give their codes:

.. code-block:: console

  $ poetry run ct scrape skus 1234567P 7654321P

Then you can scrape the prices of the products in the inventory:

.. code-block:: console:

  $ poetry run ct scrape prices

SKUs already having a price from today are skipped, as well as those for which
the retailer gave none today, see ``--older-than``.

The SKUs whose price can't be obtained are reported at the end.  The scrape stops
if the retailer keeps refusing the requests, or if its responses can't be
understood.

To only fetch the prices of some SKUs, whether recently checked or not, give
their codes, or the codes of their products:

.. code-block:: console

  $ poetry run ct scrape prices 1234567 7654321 1234567P

The three scrapes process first what was never attempted, then what was
attempted the longest ago: categories by their last listing, products by the last
check of their SKUs, and SKUs by their latest price or price check.  Failures
count as attempts, so that what keeps failing doesn't stay at the front, but
``--older-than`` only skips successes.  A scrape stopped early therefore leaves
the most recently attempted for the next one.

``--max-requests`` and ``--max-duration`` (in minutes) limit a scrape, which
then ends successfully with its summary once either is reached:

.. code-block:: console

  $ poetry run ct scrape prices --older-than 0 --max-requests 1200
  $ poetry run ct scrape skus --max-duration 90

With a limit, ``scrape products`` counts the pages of each category right before
listing it, and so shows its progress in categories.

A listing of a category which stops partway, because of a limit, an interruption
or a failure, is resumed from there by the next ``scrape products`` selecting
that category, which does it before the others.  After 7 days, it instead starts
over.  Listings vary from one time to the next, so a resumed one can miss some
products, or find them twice.

Inspecting the Database
-----------------------

``ct db`` shows the tables of the database, without modifying it:

.. code-block:: console

  $ poetry run ct db tables
  $ poetry run ct db products
  $ poetry run ct db samples --tail --limit 20

``--where`` filters the rows and ``--order-by`` sorts them, both taking SQL, as
understood by SQLite.  ``--help`` lists the columns of each table:

.. code-block:: console

  $ poetry run ct db products --where "name LIKE '%drill%'" --order-by name
  $ poetry run ct db samples --where "price_cents < 500" --order-by "sample_time DESC"
  $ poetry run ct db skus --where \
      "product_index IN (SELECT \"index\" FROM products_static WHERE code = '1234567P')"

The values are shown as stored.  100 rows are shown by default, see
``--limit``, ``--offset`` and ``--tail``.  On a terminal, long values are
truncated, unless ``--full`` is given.

Interrupted Scrapes
-------------------

The scrapes commit their changes every few seconds, and when they end, fail or
are interrupted.

Request Rate
------------

To spare the retailer's website, the requests of a command are spaced out: they
start 2 seconds apart on average, the delay varying at random between 1 and 3
seconds.  Change the average with the ``--request-interval`` option or the
``CT_REQUEST_INTERVAL`` environment variable, 0 removing the limit:

.. code-block:: console

  $ poetry run ct --request-interval 5 scrape prices

When a response has the status 429 (too many requests) or 5xx (server error),
the next request waits longer, even without a rate limit: 10 seconds, then twice
as long after each such response in a row, up to 10 minutes.  A ``Retry-After``
header asking for longer is obeyed, up to an hour.  With the ``chromium``
backend, it is only seen if the retailer lets the page read it.

Only one scrape can run on a database at a time, for slow runs and the next ones
not to send requests together: another one fails right away.  The lock is held on
a file named after the database, with ``.lock`` appended, which is left behind.

Run Logs
--------

Each scrape records a detailed log of its run, in a directory next to the
database, named after it with ``.logs`` appended, one file per run: the options,
each request and its outcome, each product, SKU and price sample, the problems,
the summary, and how the run ended.  Logs older than 30 days are deleted by the
next scrape.  Use ``ct --no-run-log``, or set ``CT_RUN_LOG=0``, to not record
them.  For example, to find what happened to a SKU:

.. code-block:: console

  $ grep -r 1234567 inventory.sqlite.logs

Fetch Backends
--------------

Requests to the retailer are sent using one of two backends, selected with the
``--fetch-backend`` option or the ``CT_FETCH_BACKEND`` environment variable:

- ``curl`` (default): curl, through ``curl_cffi``
- ``chromium``: a Chromium browser, driven through the Chrome DevTools Protocol.
  Requests are sent from a page of the retailer's site.

The ``chromium`` backend connects to a browser that you start yourself, using
the profile in the ``chromium-profile`` directory of the current working
directory (see ``--chromium-profile``), with remote debugging enabled:

.. code-block:: console

  $ chromium --user-data-dir=chromium-profile --remote-debugging-port=0

While it runs, other programs on the same machine can control this browser.

Then select the backend:

.. code-block:: console

  $ poetry run ct --fetch-backend chromium api categories

``ct`` opens a tab in the browser, and closes it when done.

Web Interface
-------------

There are two web frontends available:

Legacy jQuery Frontend
~~~~~~~~~~~~~~~~~~~~~~

The legacy web interface is an npm project with its root in ``src/canadiantracker/web``.
Build it with:

.. code-block:: console

  $ cd src/canadiantracker/web
  $ npm install
  $ npm run build-dev # or build-prod

The Javascript and CSS output files will be placed in
``src/canadiantracker/web/dist`` and will be picked up by the web application.

Modern Svelte Frontend
~~~~~~~~~~~~~~~~~~~~~~

A modern Svelte 5 frontend is available with live search, price sparklines,
and responsive design. It is located in ``src/canadiantracker/web-svelte``.

Build it with:

.. code-block:: console

  $ cd src/canadiantracker/web-svelte
  $ npm install
  $ npm run build    # Production build

For development with hot reload:

.. code-block:: console

  $ npm run dev

Serving the Web Interface
-------------------------

To serve the web interface locally, on port 5000 by default:

.. code-block:: console

  $ poetry run ct serve

Set ``CTSERVER_USE_SVELTE=1`` to serve the Svelte frontend.

uvicorn can also be used directly:

.. code-block:: console

  # Legacy frontend (default)
  $ CTSERVER_SERVE_DB_PATH=inventory.sqlite poetry run uvicorn canadiantracker.http:app --host 0.0.0.0 --port 1337

  # Modern Svelte frontend
  $ CTSERVER_USE_SVELTE=1 CTSERVER_SERVE_DB_PATH=inventory.sqlite poetry run uvicorn canadiantracker.http:app --host 0.0.0.0 --port 1337

For production with multiple workers:

.. code-block:: console

  $ CTSERVER_USE_SVELTE=1 CTSERVER_SERVE_DB_PATH=inventory.sqlite poetry run uvicorn canadiantracker.http:app --host 0.0.0.0 --port 1337 --workers 4
