"""Relationships between assets, with evidence, review status and computed conflicts (M09-2).

The store keeps catalog data only: ids, a predicate, an object key, anchors and methods. It holds
no content text and takes no access decision; who may see an edge is decided in
``brain.permissions`` by the traversal (M09-10). Import from the modules: ``claims``, ``store``,
``store_reads``, ``conflict_calc`` and ``vocabulary_policy``.
"""
