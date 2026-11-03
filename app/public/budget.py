"""Persistent request and delivered-byte budgets for anonymous graph exploration.

Only nginx's overwritten X-Real-IP reaches this networkless Unix-socket service.
The quota database contains salted address digests and counters, never graph data.
Independent nginx connection/rate limits remain necessary.
"""
import hashlib
import hmac
import ipaddress
import os
from pathlib import Path
import sqlite3
import stat
import time


class BudgetError(Exception):
    """Budget state cannot be verified; deny data until recovered."""


COSTS = {"/api/graph/ego": 5, "/api/evidence": 2, "/api/search": 1, "/api/entity/card": 1,
         "/api/public/catalog": 0, "/api/graph/full": 0, "/api/graph/landmarks": 0, "/api/stats": 0,
         "/api/model-systems": 0, "/api/evidence-levels": 0, "/api/ask/options": 0, "/api/dashboard/literature": 0, "/api/dashboard/graph_profile": 0, "/api/traversals": 0, "/api/graph": 2,
         "/api/ask/binders": 2, "/api/ask/path": 2, "/api/ask/produces": 2, "/api/ask/enzyme": 2,
         "/api/ask/conflicts": 2, "/api/ask/conflict-outcomes": 2,
         # A free question spends the visitor's own model key. Post-charge: the app checks the
         # allowance on entry and debits these 10 units only for an answer (HTTP 200), so at most
         # 12 answers an hour and 40 a day; key/provider rejections are capped separately in the
         # app (ASK_FAILURES_PER_HOUR). The quota read is free.
         "/api/ask/nl": 10, "/api/quota": 0}
LIMITS = {
    "client": {3600: (120, 64 * 1024 * 1024), 86400: (400, 256 * 1024 * 1024)},
    # Raised 2026-10-12 for public announcement: the map is now edge-cached, so origin bytes are
    # mostly bounded JSON. Was 5,000/8,000 units and 512 MiB/1 GiB, which ~450 map loads exhausted.
    "global": {3600: (60000, 4 * 1024 ** 3), 86400: (400000, 50 * 1024 ** 3)},
}
# burst spent the public client allowance in one go, so the stage container alone gets
# this table; the controller never passes the profile to the public container.
STAGE_LIMITS = {
    "client": {3600: (6000, 1024 ** 3), 86400: (40000, 8 * 1024 ** 3)},
    "global": {3600: (60000, 4 * 1024 ** 3), 86400: (400000, 50 * 1024 ** 3)},
}
PROFILES = {"public": LIMITS, "stage": STAGE_LIMITS}
# Hard bound on visitor counter rows (an identity holds up to ~25 hourly + 2 daily rows while they
# age out). A request that would ADD visitor rows beyond it is refused (429) for that requester
# only; requests updating existing rows and the bounded global rows proceed, so a flood of
# addresses cannot fail the service closed. ~180 B/row keeps the file well under MAX_LEDGER_BYTES,
# and SQLite reuses freed pages, so the file never grows past its high-water mark.
MAX_COUNTER_ROWS = 200000
MAX_LEDGER_BYTES = 64 * 1024 * 1024
PURGE_INTERVAL = 60  # seconds; the expiry DELETE scans the table, so it does not run per request


def address_group(identity):
    try:
        if not isinstance(identity, str) or identity != identity.strip() or "%" in identity:
            raise ValueError()
        address = ipaddress.ip_address(identity)
        return str(ipaddress.ip_network(f"{address}/64", strict=False)) if address.version == 6 else str(address)
    except ValueError:
        raise BudgetError("unverified_client_address") from None


class PublicBudget:
    def __init__(self, path, *, now=time.time, initialize=False, profile="public"):
        if profile not in PROFILES:
            raise BudgetError("budget_profile_invalid")
        self.path, self.now, self.limits = Path(path), now, PROFILES[profile]
        if not self.path.is_absolute() or self.path.parent.is_symlink() or not self.path.parent.is_dir():
            raise BudgetError("budget_path_invalid")
        created = False
        if initialize:
            try:
                descriptor = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                os.close(descriptor)
                created = True
            except FileExistsError:
                pass
            except OSError:
                raise BudgetError("budget_unavailable") from None
        try:
            self._check_file()
            with sqlite3.connect(self.path, timeout=0.25) as connection:
                connection.execute("PRAGMA trusted_schema=OFF")
                if created:
                    connection.executescript("""
                        CREATE TABLE metadata (key TEXT PRIMARY KEY, value BLOB NOT NULL);
                        CREATE TABLE counters (subject TEXT, period INTEGER, window INTEGER,
                            units INTEGER NOT NULL, bytes INTEGER NOT NULL,
                            PRIMARY KEY(subject,period,window));
                    """)
                    connection.execute("INSERT INTO metadata VALUES('salt',?)", (os.urandom(32),))
                    connection.execute("INSERT INTO metadata VALUES('last_clock',?)", (int(self.now()),))
                salt = connection.execute("SELECT value FROM metadata WHERE key='salt'").fetchone()
                if salt is None or not isinstance(salt[0], bytes) or len(salt[0]) != 32:
                    raise BudgetError("budget_state_invalid")
                self.salt = salt[0]
                if connection.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise BudgetError("budget_state_invalid")
        except (OSError, sqlite3.Error):
            raise BudgetError("budget_state_invalid") from None

    @classmethod
    def provision(cls, path, *, now=time.time):
        """Explicit operator bootstrap; runtime construction never recreates a lost ledger."""
        return cls(path, now=now, initialize=True)

    def _check_file(self):
        info = self.path.lstat()
        if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_uid != os.getuid() or info.st_size > MAX_LEDGER_BYTES):
            raise BudgetError("budget_file_invalid")

    def _apply(self, identity, units, byte_count):
        address = address_group(identity)
        subject = hmac.new(self.salt, address.encode(), hashlib.sha256).hexdigest()
        stamp = int(self.now())
        connection = None
        try:
            self._check_file()
            connection = sqlite3.connect(self.path.resolve().as_uri() + "?mode=rw", uri=True, timeout=0.25)
            connection.execute("PRAGMA trusted_schema=OFF")
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT value FROM metadata WHERE key='last_clock'").fetchone()
            if row is None or type(row[0]) is not int or stamp < row[0] - 60:
                raise BudgetError("budget_clock_invalid")
            connection.execute("UPDATE metadata SET value=? WHERE key='last_clock'", (max(stamp, row[0]),))
            purged = connection.execute("SELECT value FROM metadata WHERE key='last_purge'").fetchone()
            if purged is None or type(purged[0]) is not int or not 0 <= stamp - purged[0] < PURGE_INTERVAL:
                connection.execute("DELETE FROM counters WHERE window + period < ?", (stamp - 86400,))
                connection.execute("INSERT OR REPLACE INTO metadata VALUES('last_purge',?)", (stamp,))
            pending, new_rows = [], 0
            for name, scope in ((subject, "client"), ("global", "global")):
                for period, (max_units, max_bytes) in self.limits[scope].items():
                    window = stamp // period * period
                    found = connection.execute("SELECT units,bytes FROM counters WHERE subject=? AND period=? AND window=?",
                                               (name, period, window)).fetchone()
                    new_rows += found is None and name != "global"
                    current = found or (0, 0)
                    if any(type(value) is not int or value < 0 for value in current):
                        raise BudgetError("budget_counter_invalid")
                    if current[0] + units > max_units or current[1] + byte_count > max_bytes:
                        connection.rollback()
                        return False
                    pending.append((name, period, window, current[0] + units, current[1] + byte_count))
            if new_rows and connection.execute("SELECT count(*) FROM counters WHERE subject != 'global'").fetchone()[0] + new_rows > MAX_COUNTER_ROWS:
                connection.rollback()
                return False
            connection.executemany("INSERT OR REPLACE INTO counters VALUES(?,?,?,?,?)", pending)
            connection.commit()
            return True
        except (OSError, sqlite3.Error):
            raise BudgetError("budget_unavailable") from None
        finally:
            if connection is not None:
                connection.close()

    def consume(self, identity, route):
        if route not in COSTS:
            raise BudgetError("budget_route_invalid")
        return self._apply(identity, COSTS[route], 0)

    def has_allowance(self, identity, route):
        """Read-only: would `consume(identity, route)` fit now? Nothing is debited."""
        if route not in COSTS:
            raise BudgetError("budget_route_invalid")
        units = COSTS[route]
        address = address_group(identity)
        subject = hmac.new(self.salt, address.encode(), hashlib.sha256).hexdigest()
        stamp = int(self.now())
        try:
            self._check_file()
            connection = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.25)
            try:
                for name, scope in ((subject, "client"), ("global", "global")):
                    for period, (max_units, _max_bytes) in self.limits[scope].items():
                        row = connection.execute("SELECT units FROM counters WHERE subject=? AND period=? AND window=?",
                                                 (name, period, stamp // period * period)).fetchone()
                        used = row[0] if row and type(row[0]) is int else 0
                        if used + units > max_units:
                            return False
                return True
            finally:
                connection.close()
        except (OSError, sqlite3.Error):
            raise BudgetError("budget_unavailable") from None

    def remaining(self, identity):
        """Units left for this visitor in the current hour and day windows (read only)."""
        address = address_group(identity)
        subject = hmac.new(self.salt, address.encode(), hashlib.sha256).hexdigest()
        stamp = int(self.now())
        try:
            self._check_file()
            connection = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.25)
            try:
                result = {}
                for period, name in ((3600, "hour"), (86400, "day")):
                    window = stamp // period * period
                    row = connection.execute("SELECT units FROM counters WHERE subject=? AND period=? AND window=?",
                                             (subject, period, window)).fetchone()
                    limit = self.limits["client"][period][0]
                    used = row[0] if row and type(row[0]) is int else 0
                    result[name] = {"limit": limit, "remaining": max(0, limit - used), "resets_at": window + period}
                return result
            finally:
                connection.close()
        except (OSError, sqlite3.Error):
            raise BudgetError("budget_unavailable") from None

    def charge(self, identity, response_bytes):
        # Includes the approved gzip geometry buffer (up to 16 MiB) and assets; other JSON is capped at 1 MiB.
        if type(response_bytes) is not int or not 0 <= response_bytes <= 16 * 1024 * 1024:
            raise BudgetError("budget_response_invalid")
        return self._apply(identity, 0, response_bytes)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Provision a persistent public quota ledger once.")
    parser.add_argument("--initialize", type=Path, required=True)
    args = parser.parse_args()
    PublicBudget.provision(args.initialize)
    print("Public quota ledger initialized and verified.")
