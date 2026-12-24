"""The web connector: URLs, scope, robots.txt, sitemaps, the crawl pass and ``WebConnector``.

M04-2 built the pure rules, M04-3 the polite fetcher, robots.txt and sitemaps, and M04-4 the crawl
pass and the connector class. Every module is either a pure ``*_policy.py`` or ``*_calc.py`` (no
I/O, no network, no name lookup, no logging) or one of the async modules ``polite_fetch``,
``site_rules``, ``sitemaps``, ``page_read``, ``crawl``, ``known_pages``, ``discovery``, ``room``,
``turns`` and ``connector``. ``known_pages`` (M12-53) and ``discovery`` (M12-77, M12-68) alone log:
each warning has a source id and a number. From ``brain`` they import only
``brain.core.connector_api`` and this package. Only ``PoliteFetcher.get`` calls ``Source.fetcher``
(the SSRF-guarded fetch layer of M04-1). Nothing in this package registers a connector type:
``src/brain/worker/connectors.py`` registers ``connector.CONNECTOR_TYPE`` with ``connector.factory``
(M04-5).

**Who may read a page.** The connector sends no credential, reads no secret and keeps no cookie.
It reports ``public`` for a URL only when that URL is in normal form, in the source's current scope,
allowed by robots.txt, and its latest request on the connector instance got an anonymous 2xx
answer (M04-4 decision 10). A page that the platform can read anonymously, from any host the
fetch layer reaches (including a host the operator allow-lists for the fetch layer), therefore
becomes ``public`` to every caller of the source. Every other case raises ``PermissionUnknown``,
``ItemGone`` or ``ItemDenied``.

Pure rules:

- ``host_policy``: host and port normal form (IDNA 2003 through the standard library).
- ``percent_policy``: percent escapes and the characters a path or query may hold.
- ``path_policy``: path normal form, RFC 3986 dot-segment removal and the reading of a path that
  exclude rules compare.
- ``query_policy``: query normal form, dropped parameters and optional sorting.
- ``reference_policy``: splitting a reference and resolving it against a base (RFC 3986 5.2.2).
- ``url_policy``: ``normalise``, the one entry point that turns text into a ``WebUrl``.
- ``scope_policy``: include and exclude rules and the scope decision.
- ``config_policy``: the crawl settings of ``Source.config``, with fixed-text errors.
- ``site_config_policy``: the politeness and sitemap settings.
- ``connector_config_policy``: every web setting, ``batch_pages`` and the unknown-key check.
- ``frontier_calc``: admission, budgets, trap rules and breadth-first order.
- ``dedup_calc``: identical page bodies.
- ``identity_policy``: the contract's ids, paths, collections, revisions and change keys.
- ``robots_policy``, ``sitemap_policy`` and ``politeness_calc``: robots.txt, sitemap documents
  (XML only through ``defusedxml``) and request spacing.
- ``robots_match_calc``: one address against all patterns of a robots.txt at once.
- ``html_policy``: links, title and robots directives of a page, bounded and linear.
- ``title_policy``: a page title as text the core accepts.
- ``page_policy``: the outcome of a page request.
- ``budget_calc``: the per-pass memory budget, and what the known pages of a source may take.
- ``observation_calc``: the latest observation per URL and the bodies held for ``fetch``.
- ``report_calc``: the pass report.
- ``checkpoint_policy``: the ``changes`` checkpoint.
- ``listing_policy``: changes, listings and fetched items from page outcomes.

Async modules:

- ``polite_fetch``: ``PoliteFetcher``, the package's only way to the network.
- ``turns``: turns for the event loop while the other modules go through addresses.
- ``site_rules``: robots.txt per origin, within the per-pass robots budget.
- ``sitemaps``: ``SitemapReader``.
- ``page_read``: one page request and its outcome.
- ``crawl``: ``Pass``, one crawl pass in frontier order.
- ``room``: ``Room``, whether the source has room for a new page.
- ``known_pages``: ``KnownPages``, the known pages that an incomplete pass did not reach.
- ``discovery``: what ``discover`` lists of one whole pass.
- ``connector``: ``WebConnector`` with ``discover``, ``changes``, ``fetch`` and ``permissions``.
"""
