import time
import tracemalloc

from tests.references.test_sql_cost import DOCUMENTS, _run


def test_figures() -> None:
    out = []
    for n, f in DOCUMENTS.items():
        d = f()
        t = time.perf_counter()
        _run(d)
        dt = time.perf_counter() - t
        tracemalloc.start()
        _run(d)
        pk = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        out.append(f"{n} {dt:.2f}s {pk / 2**20:.1f}MiB")
    raise AssertionError("FIGURES " + " | ".join(out))
