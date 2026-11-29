"""The Donations Chest ledger -- who gave the community chest what, and who took.

The module records RAW events only (``statsdb.chest_events``, written by
``don_chest_dist.nss`` in nwn_homers_lotr): one row per player deposit or
withdrawal, with the account, the item's ``GetObjectUUID``, its true value per
unit (the Forge of Wonders' override-immune pricing) and stack size. Every
judgement about what earns credit is made HERE, at read time, so the numbers
below can be retuned with a wiki rebuild instead of a module repack.

The rules exist because a naive "items deposited" count is trivially farmed --
drop a stack of junk, pick it up, drop it again. A deposit earns its donor
credit only when **a different account withdraws it**, and then only once:

* **Self-withdrawal cancels.** Taking back your own deposit earns nothing and
  costs nothing.
* **Once per item per donor.** The item's UUID is the key: re-depositing an item
  you were already credited for earns nothing more, however many times it
  changes hands.
* **Churn window.** A withdrawal less than ``CHURN_WINDOW_S`` after the deposit
  is ignored on both sides -- that is two friends passing an item through the
  chest, not a donation.
* **True value, floored and capped.** The score is the item's value
  (``unit_value * stack``), never an item count: anything under ``VALUE_FLOOR``
  scores zero, and no single item scores more than ``ITEM_CAP``.
* **Admins and DMs are excluded** (admindb.admins, plus the event's own DM
  flag). Their events still update the chest's state -- an admin withdrawing a
  donation removes it -- but credit nobody and count for nobody.
* **Cheat stock is excluded.** The dev/test realm's best-in-slot restock
  (``don_cheat_inc``) stamps every item it creates; those rows are dropped
  outright, deposit or withdrawal.

What a player TOOK is counted alongside: every scoring withdrawal of an item
that was not their own deposit, whether a player donated it or it was the
chest's own per-reset stock. Given minus taken is the "net" the Most Generous
award ranks.

An absent ``statsdb`` (every season before Season 3) is not an error: the
loader returns nothing and no award or column appears.
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime
from pathlib import Path

# --------------------------------------------------------------------------- #
# Tunables -- the admin's call (roadmap wiki-chest-stats). gp / seconds.
# --------------------------------------------------------------------------- #
VALUE_FLOOR = 10_000        # an item (whole stack) worth less scores nothing
ITEM_CAP = 1_000_000        # no single item scores more than this
CHURN_WINDOW_S = 10 * 60    # a withdrawal sooner than this after the deposit is ignored

STATSDB_FILE = "statsdb.sqlite3"   # must match STATS_DB in stats_db.nss


def load_events(db_dir: Path) -> list[dict]:
    """Every chest event, oldest first, or [] when there is no statsdb.

    Silent when the file or the table is missing: that is every season that
    predates the collector, not a fault.
    """
    path = Path(db_dir) / STATSDB_FILE
    if not path.exists():
        return []
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        conn.text_factory = lambda b: b.decode("utf-8", "replace")
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                            "AND name='chest_events'").fetchall():
            return []
        rows = conn.execute(
            "SELECT id, at, cdkey, is_dm, action, item_uuid, stack, unit_value, "
            "stock FROM chest_events ORDER BY at, id").fetchall()
    except sqlite3.Error:
        return []
    return [{"id": i, "at": int(at or 0), "cdkey": ck or "", "is_dm": bool(dm),
             "action": a or "", "item_uuid": iu or "", "stack": int(s or 0),
             "unit_value": int(v if v is not None else -1), "stock": st or ""}
            for i, at, ck, dm, a, iu, s, v, st in rows]


def score(value: int) -> int:
    """An item's worth on the board: 0 under the floor, never above the cap."""
    if value < VALUE_FLOOR:
        return 0
    return min(value, ITEM_CAP)


def _value(ev: dict) -> int:
    if ev["unit_value"] < 0:
        return 0
    return ev["unit_value"] * max(ev["stack"], 1)


def resolve(events: list[dict], admin_cdkeys: set[str] | None = None,
            merges: dict[str, str] | None = None) -> list[dict]:
    """Replay the events into scoring facts.

    Returns ``[{"at", "cdkey", "kind": "given"|"taken", "value"}]`` -- one
    ``given`` for a credited donor and one ``taken`` for the account that took
    something, each already floored and capped. ``merges`` folds alt CD keys
    onto their main account first (identity.ACCOUNT_MERGES), so an alt taking
    its main's deposit is a self-withdrawal.
    """
    admins = admin_cdkeys or set()
    merges = merges or {}
    pending: dict[str, dict] = {}            # item_uuid -> the deposit in the chest
    credited: set[tuple[str, str]] = set()   # (donor, item_uuid) already paid
    facts: list[dict] = []

    for ev in events:
        if ev["stock"] == "cheat" or not ev["item_uuid"]:
            continue
        ck = merges.get(ev["cdkey"], ev["cdkey"])
        excluded = ev["is_dm"] or ck in admins or not ck
        uuid = ev["item_uuid"]

        if ev["action"] == "add":
            # The latest deposit wins: an earlier one whose withdrawal was never
            # seen (the chest empties at every reboot) is simply superseded.
            pending[uuid] = {"donor": None if excluded else ck, "at": ev["at"],
                             "value": _value(ev)}
            continue

        dep = pending.pop(uuid, None)
        if excluded:
            continue                       # an admin's take credits nobody
        if dep is not None and dep["donor"] == ck:
            continue                       # took back their own deposit
        value = _value(ev)
        if dep is not None:
            value = min(value, dep["value"])   # never worth more than was given
        points = score(value)
        if points <= 0:
            continue
        if dep is not None and dep["donor"] is not None:
            donor = dep["donor"]
            if ev["at"] - dep["at"] < CHURN_WINDOW_S:
                continue                   # passed through, not donated
            if (donor, uuid) in credited:
                continue                   # this item already paid this donor
            credited.add((donor, uuid))
            facts.append({"at": ev["at"], "cdkey": donor, "kind": "given",
                          "value": points})
        facts.append({"at": ev["at"], "cdkey": ck, "kind": "taken",
                      "value": points})
    return facts


def load_facts(db_dir: Path | None, roster, admin_cdkeys: set[str] | None = None,
               merges: dict[str, str] | None = None) -> list[dict]:
    """Resolved facts with the account's display name attached (``name``).

    A fact whose CD key the roster cannot name is dropped: a CD key is account
    credentials and never a display name.
    """
    if not db_dir:
        return []
    events = load_events(Path(db_dir).expanduser())
    if not events:
        return []
    out = []
    for f in resolve(events, admin_cdkeys, merges):
        name = roster.account(f["cdkey"]) if roster is not None else ""
        if not name or name == f["cdkey"]:
            continue
        out.append({"at": f["at"], "name": name, "kind": f["kind"],
                    "value": f["value"]})
    return out


def standings(facts: list[dict], until: date | None = None) -> dict[str, dict]:
    """Player name -> {"given", "taken", "net", "items_given"}.

    ``until`` is the Hall of Fame freeze date: facts dated on or after it (local
    time) are left out, the same exclusive cutoff the roadmap awards use.
    """
    cutoff = (datetime.combine(until, datetime.min.time()).timestamp()
              if until is not None else None)
    out: dict[str, dict] = {}
    for f in facts:
        if cutoff is not None and f["at"] >= cutoff:
            continue
        row = out.setdefault(f["name"], {"name": f["name"], "given": 0,
                                         "taken": 0, "items_given": 0})
        row[f["kind"]] += f["value"]
        if f["kind"] == "given":
            row["items_given"] += 1
    for row in out.values():
        row["net"] = row["given"] - row["taken"]
    return out
