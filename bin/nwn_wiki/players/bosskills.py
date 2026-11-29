"""The boss kill log -- who killed which registry boss, with whom, how fast.

The module records RAW events only (``statsdb.boss_kills``, written by
``bst_ondeath.nss`` via ``stats_boss_inc.nss`` in nwn_homers_lotr): one row per
PC-credited kill of a Roll-of-the-Fallen registry boss, with the killing blow's
character, the whole damage-contributor party (the bestiary's own definition,
so these figures agree with the bestiary's Solo/Party counts), a unix ``at``
and ``fight_s`` -- seconds from the hit that opened the fight to the death. A
boss that reset mid-life (enr_inc's out-of-combat reset) restarted its clock,
and the row says how many times in ``resets``. Every judgement is made HERE:

* **Records need a clean fight.** A kill only sets a fastest-kill record when
  it has a fight clock (``fight_s`` is NULL when the boss died to its very
  first hit, before any OnDamaged ran -- unverifiable, so never a record), the
  killing blow was not a DM's, and nobody in the party is an admin account
  (admindb.admins, alt keys folded through ``ACCOUNT_MERGES``). One admin in
  the party taints the whole fight: their gear and tools are not comparable.
* **Counts credit each member.** For per-character tallies every non-admin
  party member is credited once per kill, the way the bestiary credits a party
  kill; only the admin's own credit is dropped, and DM-blow kills not at all.

An absent ``statsdb`` (every season before Season 3), or one without the
``boss_kills`` table, is not an error: the loader returns nothing and no line
or award appears.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime
from pathlib import Path

STATSDB_FILE = "statsdb.sqlite3"   # must match STATS_DB in stats_db.nss


def _json_list(raw) -> list[str]:
    try:
        val = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return [str(v) for v in val] if isinstance(val, list) else []


def load_kills(db_dir: Path | None) -> list[dict]:
    """Every boss kill row, oldest first, or [] when there is no log.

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
                                "AND name='boss_kills'").fetchall():
                return []
            rows = conn.execute(
                "SELECT at, resref, killer_uuid, killer_cdkey, killer_name, "
                "is_dm, party_uuids, party_cdkeys, party_names, fight_s, resets "
                "FROM boss_kills ORDER BY at, id").fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return []
    out = []
    for (at, rr, ku, kk, kn, dm, pu, pk, pn, fs, rs) in rows:
        uuids, keys, names = _json_list(pu), _json_list(pk), _json_list(pn)
        party = [{"uuid": u,
                  "cdkey": keys[i] if i < len(keys) else "",
                  "name": names[i] if i < len(names) else ""}
                 for i, u in enumerate(uuids)]
        out.append({"at": int(at or 0), "resref": rr or "",
                    "killer_uuid": ku or "", "killer_cdkey": kk or "",
                    "killer_name": kn or "", "is_dm": bool(dm),
                    "party": party,
                    "fight_s": int(fs) if fs is not None else None,
                    "resets": int(rs or 0)})
    return out


def resolve(rows: list[dict], admin_cdkeys: set[str] | None = None,
            merges: dict[str, str] | None = None) -> list[dict]:
    """Mark admin party members and whether a kill may set a record.

    Nothing is dropped here -- counts and records exclude different things (see
    the module docstring) -- so each member gains ``admin`` and each row gains
    ``record_ok``.
    """
    admins = admin_cdkeys or set()
    merges = merges or {}
    out = []
    for row in rows:
        party = []
        for m in row["party"]:
            ck = merges.get(m["cdkey"], m["cdkey"])
            party.append(dict(m, cdkey=ck, admin=(not ck or ck in admins)))
        killer_ck = merges.get(row["killer_cdkey"], row["killer_cdkey"])
        tainted = (row["is_dm"] or not party
                   or any(m["admin"] for m in party)
                   or not killer_ck or killer_ck in admins)
        out.append(dict(row, party=party,
                        record_ok=(not tainted and row["fight_s"] is not None
                                   and row["fight_s"] >= 0)))
    return out


def fastest(rows: list[dict], resrefs) -> dict | None:
    """The record-eligible kill with the shortest fight among ``resrefs`` (a
    boss and its variant blueprints), earliest first on a tie; None if none."""
    want = set(resrefs)
    best = None
    for row in rows:
        if not row["record_ok"] or row["resref"] not in want:
            continue
        if best is None or (row["fight_s"], row["at"]) < (best["fight_s"],
                                                          best["at"]):
            best = row
    return best


def kills_by_character(rows: list[dict],
                       until: date | None = None) -> dict[str, int]:
    """Character uuid -> boss kills it took part in (non-admin members only,
    DM-blow kills left out).

    ``until`` is the Hall of Fame freeze date: kills dated on or after it (local
    time) are left out -- the same exclusive cutoff the other dated awards use.
    """
    cutoff = (datetime.combine(until, datetime.min.time()).timestamp()
              if until is not None else None)
    out: dict[str, int] = {}
    for row in rows:
        if row["is_dm"]:
            continue
        if cutoff is not None and row["at"] >= cutoff:
            continue
        for m in row["party"]:
            if m["admin"] or not m["uuid"]:
                continue
            out[m["uuid"]] = out.get(m["uuid"], 0) + 1
    return out


def fmt_duration(seconds: int) -> str:
    """4m 05s / 1h 02m 10s / 45s."""
    s = max(0, int(seconds))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    if h:
        return f"{h}h {m:02d}m {sec:02d}s"
    if m:
        return f"{m}m {sec:02d}s"
    return f"{sec}s"


def describe(row: dict) -> str:
    """Plain-text "solo by X" / "party of 3: X, Y and Z" for a kill."""
    names = [m["name"] or "an unnamed hero" for m in row["party"]]
    if len(names) == 1:
        return f"solo by {names[0]}"
    listed = ", ".join(names[:-1]) + f" and {names[-1]}"
    return f"party of {len(names)}: {listed}"
