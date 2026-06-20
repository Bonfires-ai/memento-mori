import time
from gateway import activation_store as store


def test_record_replaces_and_active_returns_set():
    store.clear("a")
    store.record("a", ["mm.attack.v1", "mm.trait.strong.v1"])
    assert store.active("a") == {"mm.attack.v1", "mm.trait.strong.v1"}
    store.record("a", ["mm.move.v1"])  # replace
    assert store.active("a") == {"mm.move.v1"}


def test_ttl_expiry():
    store.record("b", ["mm.attack.v1"], ttl_seconds=0)
    time.sleep(0.01)
    assert store.active("b") == set()
