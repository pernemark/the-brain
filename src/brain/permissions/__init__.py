"""Who may see content: the only package that decides it (spec D5, ADR 0003 rule 2).

- ``permission_policy``: the rule, pure (``decide``, ``Decision``, ``AssetFacts``, ``Freshness``).
- ``scope_policy``: entitlement and run scope, pure (``Entitlement``, ``EffectiveScope``,
  ``intersect``), and the one subject/scope pair check of every read surface (``answers_for``).
- ``evaluator``: decisions over the catalog (``decide``, ``visible``, ``visible_until``), the facts
  for index terms (``facts_for``) and the entitlement builders
  (``enabled_source_ids``, ``user_entitlement``, ``service_entitlement``).
- ``decision_cache``: short-lived decisions keyed on everything they depend on.
- ``views``: catalog reads and counts for callers, filtered per asset through the evaluator
  (``get_asset``, ``visible_assets``, ``visible_counts``); the only way code that answers callers
  reads the catalog or its counts.
- ``index_terms_policy``: the search index's permission filter terms, pure (``IndexTerms``,
  ``terms_for``, ``QueryFilter``, ``query_filter``, the reference ``matches``).
- ``index_terms``: the terms of assets for the indexer (``terms_for_assets``).
- ``hit_verification``: every search hit verified against the catalog before use
  (``verify_hits``); the index only narrows candidates and never decides.
"""
