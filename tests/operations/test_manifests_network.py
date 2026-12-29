"""The network rules of the manifests (M12-11 criterion 6): the pairs that are allowed are the
table here and no other, both ends of a pair inside the namespace allow it, and every pod is under
the rule that denies all."""

from __future__ import annotations

from typing import Any

import pytest

from tests.operations.manifest_support import OVERLAYS, installed, pod_labels, pods

PUBLIC = "public addresses"
DNS = {"kubernetes": ("dns:kube-system", 53), "openshift": ("dns:openshift-dns", 5353)}
DATABASE, STORE = ("192.0.2.10/32", 5432), ("192.0.2.20/32", 443)
SEARCH, EMBEDDINGS = ("192.0.2.30/32", 9200), ("192.0.2.40/32", 443)
SOURCES = (PUBLIC, 443)
# What "public" leaves out: everything else reaches the internal network, the cloud or the node.
NOT_PUBLIC = {
    "0.0.0.0/0": [
        "0.0.0.0/8",
        "10.0.0.0/8",
        "100.64.0.0/10",
        "127.0.0.0/8",
        "169.254.0.0/16",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "198.18.0.0/15",
        "224.0.0.0/3",
    ],
    "::/0": ["::1/128", "fc00::/7", "fe80::/10", "ff00::/8"],
}

# What each pod may open, outside the namespace. The operator pod's DNS rule is in its own file.
OUTGOING: dict[str, set[tuple[str, int]]] = {
    "api": {DATABASE, STORE, SEARCH, EMBEDDINGS},
    "mcp": {DATABASE, STORE, SEARCH, EMBEDDINGS},
    "worker": {DATABASE, STORE, SEARCH, EMBEDDINGS, SOURCES},
    "console": {DATABASE, SOURCES},
    "metrics": {DATABASE},
    "migrate": {DATABASE},
    "prepare-store": {STORE},
    "purge": {DATABASE, STORE, SEARCH},
    "request-runner": {DATABASE, STORE, SEARCH},
    "content-check": {DATABASE, STORE},
    "operator": {DATABASE, STORE, SEARCH, EMBEDDINGS, SOURCES},
    "tika": set(),
    "office-extractor": set(),
    "zoekt": set(),
}
# Inside the namespace: from, to, port.
BETWEEN = {
    ("api", "zoekt", 6070),
    ("mcp", "zoekt", 6070),
    ("worker", "zoekt", 6070),
    ("purge", "zoekt", 6070),  # the purge asks Zoekt what it still serves
    ("request-runner", "zoekt", 6070),  # as the purge
    ("worker", "tika", 9998),
    ("worker", "office-extractor", 8000),
}
INTO = {
    ("namespace:ingress", "api", 8000),
    ("namespace:ingress", "mcp", 8000),
    ("namespace:ingress", "console", 8081),
    ("namespace:ingress", "console", 8082),
    ("namespace:monitoring", "metrics", 8081),
}


def _selects(selector: dict[str, Any], labels: dict[str, str]) -> bool:
    assert set(selector) <= {"matchLabels", "matchExpressions"}
    for key, value in selector.get("matchLabels", {}).items():
        if labels.get(key) != value:
            return False
    for each in selector.get("matchExpressions", []):
        assert each["operator"] == "In"
        if labels.get(each["key"]) not in each["values"]:
            return False
    return True


def _peers(peer: dict[str, Any], labels: dict[str, dict[str, str]]) -> list[str]:
    if "ipBlock" in peer:
        assert set(peer) == {"ipBlock"}
        cidr = peer["ipBlock"]["cidr"]
        if cidr in NOT_PUBLIC:
            assert peer["ipBlock"]["except"] == NOT_PUBLIC[cidr]
            return [PUBLIC]
        return [cidr]
    if "namespaceSelector" in peer:
        assert set(peer) == {"namespaceSelector"}
        ((key, value),) = peer["namespaceSelector"]["matchLabels"].items()
        if key == "kubernetes.io/metadata.name":
            return [f"dns:{value}"]
        assert value == "true"
        return [f"namespace:{key.removeprefix('brain.example/')}"]
    assert set(peer) == {"podSelector"}
    found = [name for name, each in labels.items() if _selects(peer["podSelector"], each)]
    assert found, peer
    return found


def allowed(objects: list[dict[str, Any]], direction: str) -> set[tuple[str, str, int]]:
    """(pod, peer, port) of every rule of ``direction``, ``Ingress`` or ``Egress``."""
    labels = {name: pod_labels(obj) for name, obj in pods(objects).items()}
    found = set()
    key, ends = ("egress", "to") if direction == "Egress" else ("ingress", "from")
    for policy in (o for o in objects if o["kind"] == "NetworkPolicy"):
        spec = policy["spec"]
        assert direction in spec["policyTypes"] or key not in spec
        for rule in spec.get(key, []):
            assert set(rule) == {ends, "ports"}, rule
            assert rule[ends], rule
            assert rule["ports"], rule
            for name, each in labels.items():
                if not _selects(spec["podSelector"], each):
                    continue
                for peer in rule[ends]:
                    for other in _peers(peer, labels):
                        for port in rule["ports"]:
                            assert set(port) == {"protocol", "port"}
                            udp_dns = port["protocol"] == "UDP"
                            assert port["protocol"] == "TCP" or (
                                other.startswith("dns:") and udp_dns
                            )
                            found.add((name, other, port["port"]))
    return found


@pytest.mark.parametrize("name", OVERLAYS)
def test_the_pairs_are_those_of_the_table(name: str) -> None:
    objects = installed(name)
    names = set(pods(objects))
    assert names == set(OUTGOING)
    dns = dict.fromkeys(names - {"tika", "office-extractor", "zoekt"}, DNS[name])
    dns["operator"] = DNS["kubernetes"]  # its own file, which an OpenShift operator changes
    outgoing = {(pod, peer, port) for pod, each in OUTGOING.items() for peer, port in each}
    outgoing |= {(pod, peer, port) for pod, (peer, port) in dns.items()}
    assert allowed(objects, "Egress") == outgoing | BETWEEN
    incoming = {(to, source, port) for source, to, port in BETWEEN | INTO}
    assert allowed(objects, "Ingress") == incoming


@pytest.mark.parametrize("name", OVERLAYS)
def test_every_pod_is_under_the_rule_that_denies_all(name: str) -> None:
    objects = installed(name)
    (deny,) = [
        o["spec"]
        for o in objects
        if o["kind"] == "NetworkPolicy" and o["spec"]["podSelector"] == {}
    ]
    assert sorted(deny["policyTypes"]) == ["Egress", "Ingress"]
    assert not {"ingress", "egress"} & set(deny)
