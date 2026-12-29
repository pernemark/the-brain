"""The controls of ``scripts/dev/smoke-extraction-network.sh`` (M07-18). ``compose-smoke`` runs the
script; what a run cannot show is that a control was taken out of it, so that is read here."""

from __future__ import annotations

from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "dev" / "smoke-extraction-network.sh"


def test_the_worker_resolves_each_name_that_the_closed_services_must_not() -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    assert "\nnames=(example.com postgres opensearch)\n" in text
    control = 'docker compose exec -T worker bash -c "getent hosts $name" >/dev/null ||'
    closed = '! docker compose exec -T "$service" bash -c "getent hosts $name" >/dev/null'
    assert control in text
    assert closed in text
    assert text.count('for name in "${names[@]}"; do') == 2
