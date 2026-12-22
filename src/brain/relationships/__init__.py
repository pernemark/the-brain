"""Relationships between assets, with evidence, review status and computed conflicts (M09-2), and
the permission-filtered walk over them (M09-10).

The store keeps catalog data only: ids, a predicate, an object key, anchors and methods. It holds
no content text and takes no access decision. ``traversal.related`` shows an edge, an endpoint or
an evidence row only after ``brain.permissions.hit_verification.verify_hits`` kept every asset it
depends on; ``graph_calc`` combines those per-asset decisions. Import from the modules:
``claims``, ``store``, ``store_reads``, ``conflict_calc``, ``vocabulary_policy``, ``traversal``,
``graph_calc`` and ``related_types``.
"""
