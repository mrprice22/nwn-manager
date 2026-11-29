"""The level-up log -- when each character first reached each level.

The module records RAW events only (``statsdb.levelups``, written by
``mod_level.nss`` / ``stats_lvl_inc.nss`` in nwn_homers_lotr): one row per
completed level-up, levels 41-60 included, with the account, the character's
``GetObjectUUID``, the new total level and a unix timestamp. Every judgement is
made HERE, at read time:

* **First time only.** A character that loses a level to death XP loss and
  levels again logs that level a second time. Only the earliest row per
  character and level counts, so a relevel can never move a date.
* **Reached, not logged.** "Reached 40" is the first row at level 40 *or
  above*, so a level whose own row is missing (the collector started
  mid-season, a crash ate a write) still counts the character as there.
* **Admins and DMs are excluded** -- admindb.admins (alt keys folded through
  ``ACCOUNT_MERGES`` first) plus the row's own DM flag.

An absent ``statsdb`` (every season before Season 3), or one without the
``levelups`` table, is not an error: the loader returns nothing and no award
appears.
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime
from pathlib import Path

STATSDB_FILE = "statsdb.sqlite3"   # must match STATS_DB in stats_db.nss


def load_events(db_dir: Path | None) -> list[dict]:
    """Every level-up row, oldest first, or [] when there is no log.

    Silent when the file or the table is missing: that is every season that
    predates the collector, not a fault.
    """
    if not db_dir:
        return []
    path = Path(db_dir).expanduser() / STATSDB_FILE
    if not path.exists():
        return []
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        conn.text_factory = lambda b: b.decode("utf-8", "replace")
        try:
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                                "AND name='levelups'").fetchall():
                return []
            rows = conn.execute(
                "SELECT at, cdkey, uuid, is_dm, level FROM levelups "
                "ORDER BY at, id").fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return []
    return [{"at": int(at or 0), "cdkey": ck or "", "uuid": u or "",
             "is_dm": bool(dm), "level": int(lv or 0)}
            for at, ck, u, dm, lv in rows]


def eligible(events: list[dict], admin_cdkeys: set[str] | None = None,
             merges: dict[str, str] | None = None) -> list[dict]:
    """The rows that may count for anyone: no admin, no DM, no blank key."""
    admins = admin_cdkeys or set()
    merges = merges or {}
    out = []
    for ev in events:
        ck = merges.get(ev["cdkey"], ev["cdkey"])
        if ev["is_dm"] or not ck or ck in admins or not ev["uuid"]:
            continue
        out.append(ev)
    return out


def first_reached(events: list[dict], level: int,
                  until: date | None = None) -> dict[str, int]:
    """Character uuid -> unix time it FIRST stood at ``level`` or above.

    ``until`` is the Hall of Fame freeze date: rows dated on or after it (local
    time) are left out -- the same exclusive cutoff the other dated awards use.
    """
    cutoff = (datetime.combine(until, datetime.min.time()).timestamp()
              if until is not None else None)
    out: dict[str, int] = {}
    for ev in events:
        if ev["level"] < level:
            continue
        if cutoff is not None and ev["at"] >= cutoff:
            continue
        cur = out.get(ev["uuid"])
        if cur is None or ev["at"] < cur:
            out[ev["uuid"]] = ev["at"]
    return out
