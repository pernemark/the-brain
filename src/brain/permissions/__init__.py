"""Who may see content: the only package that decides it (spec D5, ADR 0003 rule 2).

- ``permission_policy``: the rule, pure (``decide``, ``Decision``, ``AssetFacts``, ``Freshness``).
- ``scope_policy``: entitlement and run scope, pure (``Entitlement``, ``EffectiveScope``,
  ``intersect``).
- ``evaluator``: decisions over the catalog (``decide``, ``visible``) and the entitlement builders
  (``enabled_source_ids``, ``user_entitlement``, ``service_entitlement``).
- ``decision_cache``: short-lived decisions keyed on everything they depend on.
- ``views``: catalog reads and counts for callers, filtered per asset through the evaluator
  (``get_asset``, ``visible_assets``, ``visible_counts``); the only way code that answers callers
  reads the catalog or its counts.
"""
