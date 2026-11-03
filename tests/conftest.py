"""Export-local fixture policy: no scientific assessment data or provider access."""
import pytest

@pytest.fixture(autouse=True)
def synthetic_precision_only(monkeypatch):
    from scripts import build_public_graph
    monkeypatch.setattr(build_public_graph, "public_precision_index", lambda source=None: {})
