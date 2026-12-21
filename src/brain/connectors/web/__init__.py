"""The web crawler's pure rules: URLs, crawl scope, the crawl frontier and identity (M04-2).

Every module here is a pure ``*_policy.py`` or ``*_calc.py`` (no I/O, no network, no name lookup,
no logging) and imports from ``brain`` only ``brain.core.connector_api`` and its own package.
Nothing here fetches a page, reads robots.txt or registers a connector type; the connector class
and the fetch calls belong to later items.

- ``host_policy``: host and port normal form (IDNA 2003 through the standard library).
- ``percent_policy``: percent escapes and the characters a path or query may hold.
- ``path_policy``: path normal form and RFC 3986 dot-segment removal.
- ``query_policy``: query normal form, dropped parameters and optional sorting.
- ``reference_policy``: splitting a reference and resolving it against a base (RFC 3986 5.2.2).
- ``url_policy``: ``normalise``, the one entry point that turns text into a ``WebUrl``.
- ``scope_policy``: include and exclude rules and the scope decision.
- ``config_policy``: ``Source.config`` parsed into a ``CrawlConfig`` with fixed-text errors.
- ``frontier_calc``: admission, budgets, trap rules and breadth-first order.
- ``dedup_calc``: identical page bodies and the order-independent representative.
- ``identity_policy``: the contract's ids, paths, collections, revisions and change keys.
"""
