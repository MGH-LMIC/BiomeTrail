import sqlite3

import pytest

from app.public.budget import BudgetError, PublicBudget


def test_cost_and_byte_budgets_survive_restarts_without_storing_addresses(tmp_path):
    path = tmp_path / "budget.sqlite"
    budget = PublicBudget.provision(path, now=lambda: 1791750000)
    for _ in range(24):
        assert budget.consume("192.0.2.7", "/api/graph/ego")
    assert not PublicBudget(path, now=lambda: 1791750000).consume("192.0.2.7", "/api/search")
    assert budget.consume("192.0.2.8", "/api/search")
    for _ in range(64):
        assert budget.charge("192.0.2.8", 1024 * 1024)
    assert not budget.charge("192.0.2.8", 1)
    assert b"192.0.2." not in path.read_bytes()
    assert path.stat().st_mode & 0o777 == 0o600


def test_ipv6_rotation_within_same_prefix_does_not_reset_budget(tmp_path):
    budget = PublicBudget.provision(tmp_path / "quota.sqlite", now=lambda: 1791750000)
    for _ in range(24):
        assert budget.consume("2001:db8::1", "/api/graph/ego")
    assert not budget.consume("2001:db8::2", "/api/search")


def test_new_hour_does_not_reset_daily_budget(tmp_path):
    stamp = [1791752400 // 86400 * 86400]
    budget = PublicBudget.provision(tmp_path / "quota.sqlite", now=lambda: stamp[0])
    for hour, requests in enumerate((24, 24, 24, 8)):
        stamp[0] += 3600
        for _ in range(requests):
            assert budget.consume("192.0.2.1", "/api/graph/ego")
    stamp[0] += 3600
    assert not budget.consume("192.0.2.1", "/api/search")


@pytest.mark.parametrize("identity", ["", "forged", "192.0.2.1, 127.0.0.1", " 192.0.2.1", "fe80::1%scope"])
def test_invalid_or_forged_address_fails_closed(tmp_path, identity):
    budget = PublicBudget.provision(tmp_path / "quota.sqlite")
    with pytest.raises(BudgetError):
        budget.consume(identity, "/api/search")


def test_missing_corrupt_state_and_clock_rollback_fail_closed(tmp_path):
    stamp = [1791750000]
    path = tmp_path / "quota.sqlite"
    budget = PublicBudget.provision(path, now=lambda: stamp[0])
    assert budget.consume("192.0.2.1", "/api/search")
    stamp[0] -= 120
    with pytest.raises(BudgetError, match="clock"):
        budget.consume("192.0.2.1", "/api/search")
    stamp[0] += 120
    path.unlink()
    with pytest.raises(BudgetError):
        budget.consume("192.0.2.1", "/api/search")
    path.write_bytes(b"invalid"); path.chmod(0o600)
    with pytest.raises(BudgetError):
        PublicBudget(path)


def test_runtime_cannot_reset_missing_ledger_and_unknown_routes_are_denied(tmp_path):
    path = tmp_path / "missing.sqlite"
    with pytest.raises(BudgetError):
        PublicBudget(path)
    budget = PublicBudget.provision(path)
    with pytest.raises(BudgetError):
        budget.consume("192.0.2.1", "/api/new-unreviewed-export")
    path.unlink()
    with pytest.raises(BudgetError):
        PublicBudget(path)


def test_asset_bytes_share_the_persistent_total_transfer_budget(tmp_path):
    path = tmp_path / "asset-budget.sqlite"
    budget = PublicBudget.provision(path, now=lambda: 1791750000)
    for _ in range(4):
        assert budget.charge("192.0.2.1", 16 * 1024 * 1024)
    assert not PublicBudget(path, now=lambda: 1791750000).charge("192.0.2.1", 1)


def test_global_limits_are_the_announced_public_levels():
    from app.public import budget
    assert budget.LIMITS["global"] == {3600: (60000, 4 * 1024 ** 3), 86400: (400000, 50 * 1024 ** 3)}
    assert budget.LIMITS["client"] == {3600: (120, 64 * 1024 * 1024), 86400: (400, 256 * 1024 * 1024)}


def test_capacity_refuses_only_requests_that_add_visitor_rows(tmp_path, monkeypatch):
    from app.public import budget as module
    monkeypatch.setattr(module, "MAX_COUNTER_ROWS", 4)  # two visitors x (hourly + daily)
    clock = [1791750000]
    budget = PublicBudget.provision(tmp_path / "cap.sqlite", now=lambda: clock[0])
    assert budget.consume("192.0.2.1", "/api/search") and budget.consume("192.0.2.2", "/api/search")
    assert not budget.consume("192.0.2.3", "/api/search")       # adding rows is refused, no exception
    assert budget.consume("192.0.2.1", "/api/search")            # updating existing rows proceeds
    assert budget.charge("192.0.2.2", 1024)
    clock[0] += 3600
    assert not budget.consume("192.0.2.1", "/api/search")       # a new hourly row is also an addition
    clock[0] += 49 * 3600                                         # old rows expire and are purged
    assert budget.consume("192.0.2.3", "/api/search")


def test_ledger_rows_stay_bounded_when_known_visitors_return_every_hour(tmp_path, monkeypatch):
    import sqlite3
    from app.public import budget as module
    monkeypatch.setattr(module, "MAX_COUNTER_ROWS", 50)
    clock = [1791750000]
    path = tmp_path / "flood.sqlite"
    budget = PublicBudget.provision(path, now=lambda: clock[0])
    for hour in range(40):
        for host in range(30):
            budget.consume(f"192.0.2.{host}", "/api/public/catalog")
        rows = sqlite3.connect(path).execute("SELECT count(*) FROM counters WHERE subject != 'global'").fetchone()[0]
        assert rows <= 50, (hour, rows)
        clock[0] += 3600
