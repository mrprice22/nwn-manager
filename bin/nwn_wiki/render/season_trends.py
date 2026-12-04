"""Season-over-season trends: one page comparing every season on one axis.

Every other page on the wiki is deliberately scoped to ONE season -- the build's
``--log-dir`` / ``--db-dir`` decide whose numbers it shows, and the project's
refresh script refuses to guess them. This page is the one exception, and it is
opt-in: the build is handed the season registry (``--seasons``, see
:mod:`nwn_wiki.seasons`) and lines the seasons up by **week since launch** so
"how was week 6 of season 2 against week 6 of season 1" is a glance rather than
two browser tabs. Only real seasons are charted -- a ``role: test`` entry (the
dev realm) is skipped, its sessions being the admin's.

The registry entry fields this page reads::

    {"num": 1, "label": "Season 1", "launch": "2026-05-04", "end": "2026-08-13",
     "activity_cache": "~/.local/state/nwnxee-homer/activity-sessions.json",
     "bestiary_db": "~/.local/share/Neverwinter Nights/database/bestiarydb.sqlite3",
     "summary": "season-trends/season1.json",
     "notes": ["Session capture was patchy before May 17."]}

``summary`` is a frozen, fully aggregated copy of that season's numbers --
weekly counts and totals only, no account names and no CD keys -- written on
every build that can still read the sources and read INSTEAD of them when they
are gone. It is the same contract as ``--players-snapshot``: an archived
season's run dir is not backed up, and once it is cleaned this file is the
season's whole history. Relative paths resolve against the registry's directory.

The old ``season-trends.json`` (``--season-trends``, deprecated) is the same
list without ``role``/``wiki_url`` and still loads -- the registry infers them.

What is deliberately NOT here: character level by week. Before Season 3
nothing recorded a character's level over time (the vault is a point-in-time
snapshot). Season 3's statsdb.levelups (players/levels.py) does, so a
"levelling pace" line is now possible for Season 3 onward -- it needs a
``stats_db`` path in the season registry and an admin filter here, and is left
for roadmap wiki-season-trends-more.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

from nwn_wiki.htmlgen.charts import SERIES_COLORS, svg_multiline_chart
from nwn_wiki.htmlgen.chrome import write_page
from nwn_wiki.htmlgen.escape import E
from nwn_wiki.htmlgen.pagectx import PageCtx
from nwn_wiki.seasons import Registry, load_registry

PAGE = "season-trends.html"
SUMMARY_VERSION = 1

# Retention is measured on the accounts that played in a season's launch week.
# Two weeks is the honest minimum before the curve says anything.
MIN_WEEKS_FOR_RETENTION = 2
# ...and on at least this many of them. Season 1's launch week has five
# (capture was patchy then), where one player returning swings the line 20
# points -- a curve that size is noise drawn as a trend, so it is left off.
MIN_RETENTION_COHORT = 10


def load_config(path: Path | Registry) -> list[dict]:
    """The registry's trend-eligible seasons as summarize() specs (resolved
    ``_paths`` included), by season number. Test entries are left out."""
    reg = path if isinstance(path, Registry) else load_registry(path)
    return [s.trends_spec() for s in reg.trend_seasons()]


# =============================================================================
# Aggregation
# =============================================================================

def _load_sessions(cache: Path) -> list[dict]:
    """Player sessions from an activity cache (the build's own file format)."""
    data = json.loads(cache.read_text(encoding="utf-8"))
    out = []
    for s in data.get("sessions", []):
        if s.get("role", "Player") != "Player" or not s.get("join"):
            continue
        try:
            join = datetime.fromisoformat(s["join"])
            leave = datetime.fromisoformat(s["leave"]) if s.get("leave") else None
        except ValueError:
            continue
        out.append({"player": s["player"], "join": join, "leave": leave,
                    "minutes": s.get("duration_min"),
                    "synthetic": bool(s.get("synthetic"))})
    return out


def _bestiary(db: Path) -> tuple[list[str], int | None]:
    """(server-first timestamps, total kills) -- read-only, never locks."""
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    except sqlite3.Error:
        return [], None
    try:
        try:
            firsts = [r[0] for r in con.execute(
                "SELECT first_at FROM server_first WHERE first_at IS NOT NULL")]
        except sqlite3.Error:
            firsts = []
        try:
            (kills,) = con.execute(
                "SELECT SUM(solo_kills + party_kills) FROM kills").fetchone()
        except sqlite3.Error:
            kills = None
        return firsts, (int(kills) if kills is not None else None)
    finally:
        con.close()


def summarize(spec: dict, today: date | None = None) -> dict:
    """Aggregate one season's sources into the frozen summary shape."""
    today = today or date.today()
    launch = date.fromisoformat(spec["launch"])
    end = date.fromisoformat(spec["end"]) if spec.get("end") else None
    stop = end or today
    # Only COMPLETE weeks are charted: a live season's half-finished week would
    # plot as a sudden drop that is really just "it is Tuesday".
    n_weeks = (stop - launch).days // 7
    week_of = lambda d: (d - launch).days // 7

    all_sessions = [s for s in _load_sessions(spec["_paths"]["activity_cache"])
                    if s["join"].date() >= launch]
    sessions = [s for s in all_sessions
                if s["join"].date() < launch + timedelta(weeks=n_weeks)]

    # Everything the charts leave out, so the totals can still answer "how much
    # was played, all told": the live season's unfinished week, the last partial
    # week of an ended season, and -- for an archived season whose server keeps
    # running -- every session after its end date (Season 2 stayed open beside
    # Season 3). Hours and sessions only: accounts cannot be summed across
    # seasons without names, and this file is deliberately name-free.
    def _sum(ss):
        return {"hours": round(sum(x["minutes"] or 0.0 for x in ss) / 60.0, 1),
                "sessions": len(ss),
                "accounts": len({x["player"] for x in ss})}
    recorded = _sum(all_sessions)
    recorded["through"] = max((x["join"].date() for x in all_sessions),
                              default=launch).isoformat()
    after_end = _sum([x for x in all_sessions if end and x["join"].date() >= end])

    active = [set() for _ in range(n_weeks)]
    hours = [0.0] * n_weeks
    count = [0] * n_weeks
    first_week: dict[str, int] = {}
    total_min: dict[str, float] = {}
    for s in sessions:
        w = week_of(s["join"].date())
        active[w].add(s["player"])
        count[w] += 1
        if s["minutes"] is not None:
            hours[w] += s["minutes"] / 60.0
            total_min[s["player"]] = total_min.get(s["player"], 0.0) + s["minutes"]
        first_week[s["player"]] = min(first_week.get(s["player"], w), w)
    new = [0] * n_weeks
    for w in first_week.values():
        new[w] += 1

    # Peak concurrency: the activity page's sweep, bucketed by week. Synthetic
    # (recovered) sessions share a fabricated join time and are left out, as
    # they are there.
    events = []
    for s in sessions:
        if s["synthetic"]:
            continue
        events.append((s["join"], 1))
        events.append((s["leave"] or s["join"], -1))
    events.sort(key=lambda e: (e[0], e[1]))
    peak = [0] * n_weeks
    cur = 0
    for t, d in events:
        cur += d
        w = week_of(t.date())
        if 0 <= w < n_weeks and cur > peak[w]:
            peak[w] = cur

    cohort = active[0] if n_weeks else set()
    retention = ([round(100.0 * len(cohort & a) / len(cohort), 1) for a in active]
                 if len(cohort) >= MIN_RETENTION_COHORT
                 and n_weeks >= MIN_WEEKS_FOR_RETENTION else [])

    firsts_raw, kills = ([], None)
    if spec["_paths"]["bestiary_db"] and spec["_paths"]["bestiary_db"].is_file():
        firsts_raw, kills = _bestiary(spec["_paths"]["bestiary_db"])
    first_days = sorted(
        d for d in (_date_or_none(x) for x in firsts_raw)
        if d is not None and launch <= d < launch + timedelta(weeks=n_weeks))
    firsts_cum: list[int | None] = []
    if first_days:
        tracked_from = week_of(first_days[0])
        running = 0
        per_week = [0] * n_weeks
        for d in first_days:
            per_week[week_of(d)] += 1
        for w in range(n_weeks):
            running += per_week[w]
            firsts_cum.append(running if w >= tracked_from else None)

    mins = sorted(total_min.values())
    median_h = round(mins[len(mins) // 2] / 60.0, 1) if mins else 0.0
    return {
        "version": SUMMARY_VERSION,
        "num": spec["num"],
        "label": spec.get("label") or f"Season {spec['num']}",
        "launch": launch.isoformat(),
        "end": end.isoformat() if end else None,
        "generated": today.isoformat(),
        "weeks": n_weeks,
        "active": [len(a) for a in active],
        "new": new,
        "hours": [round(h, 1) for h in hours],
        "sessions": count,
        "peak": peak,
        "retention": retention,
        "cohort": len(cohort),
        "firsts_cum": firsts_cum,
        "totals": {
            "accounts": len(first_week),
            "sessions": len(sessions),
            "hours": round(sum(hours), 1),
            "peak": max(peak, default=0),
            "median_hours_per_account": median_h,
            "kills": kills,
            "server_firsts": len(first_days),
        },
        # Additive (summary version unchanged): a frozen summary written before
        # these keys existed simply renders them as a dash.
        "recorded": recorded,
        "after_end": after_end if end else None,
        "notes": list(spec.get("notes") or []),
    }


def _date_or_none(raw: str) -> date | None:
    try:
        return datetime.fromisoformat(str(raw).replace(" ", "T")).date()
    except ValueError:
        return None


def resolve(spec: dict) -> dict | None:
    """Fresh summary when the sources are readable (and re-freeze it), else the
    frozen copy, else None. A season is never silently dropped: the caller
    prints which path was taken."""
    paths = spec["_paths"]
    cache, frozen = paths["activity_cache"], paths["summary"]
    if cache and cache.is_file():
        summary = summarize(spec)
        if frozen:
            frozen.parent.mkdir(parents=True, exist_ok=True)
            tmp = frozen.with_suffix(frozen.suffix + ".tmp")
            tmp.write_text(json.dumps(summary, indent=1) + "\n", encoding="utf-8")
            tmp.replace(frozen)
        return summary
    if frozen and frozen.is_file():
        summary = json.loads(frozen.read_text(encoding="utf-8"))
        # Notes are authored in the config, so the config's copy wins.
        if spec.get("notes"):
            summary["notes"] = list(spec["notes"])
        return summary
    return None


def build_summaries(config: Path | Registry) -> list[dict]:
    out = []
    for spec in load_config(config):
        s = resolve(spec)
        if s is None:
            print(f"[nwn-wiki] season trends: no data for season {spec['num']} "
                  "(no activity cache, no frozen summary) -- left off the page",
                  file=sys.stderr)
            continue
        out.append(s)
    return out


# =============================================================================
# Page
# =============================================================================

def _color(num: int) -> str:
    """A season's colour follows the season, never its position on the page."""
    return SERIES_COLORS[(num - 1) % len(SERIES_COLORS)]


def _series(summaries: list[dict], key: str, n: int) -> list[dict]:
    rows = []
    for s in summaries:
        vals = list(s.get(key) or [])
        if not vals:
            continue
        vals = (vals + [None] * n)[:n]
        rows.append({"name": s["label"], "color": _color(s["num"]), "values": vals})
    return rows


def _fmt_int(v: float) -> str:
    return f"{int(round(v)):,}"


def _week_table(summaries: list[dict], key: str, n: int, fmt=str) -> str:
    head = "".join(f"<th>{E(s['label'])}</th>" for s in summaries)
    rows = []
    for w in range(n):
        cells = []
        for s in summaries:
            vals = s.get(key) or []
            v = vals[w] if w < len(vals) else None
            cells.append(f"<td>{'' if v is None else E(fmt(v))}</td>")
        rows.append(f"<tr><td>Week {w+1}</td>{''.join(cells)}</tr>")
    return (f'<table class="data"><thead><tr><th>Week</th>{head}</tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table>')


def render_season_trends_page(summaries: list[dict], out: Path) -> bool:
    """Write season-trends.html. Returns False (and writes nothing) when fewer
    than two seasons have data -- a comparison of one is not a page."""
    if len(summaries) < 2:
        return False
    n = max(s["weeks"] for s in summaries)
    labels = [str(w + 1) for w in range(n)]

    charts = [
        ("active", "Active players per week", "players", _fmt_int,
         "Distinct accounts that logged in at least once that week."),
        ("hours", "Play-hours per week", "hours", _fmt_int,
         "Combined time online across every account."),
        ("new", "New players per week", "players", _fmt_int,
         "Accounts seen for the first time this season."),
        ("peak", "Peak concurrent players per week", "players", _fmt_int,
         "Most accounts online at the same moment that week."),
        ("retention", "Launch-week players still playing", "% of launch week",
         lambda v: f"{v:.0f}%",
         "Of the accounts that played in week 1, the share that played again "
         "in each later week. Week 1 is 100% by definition."),
        ("firsts_cum", "Server firsts so far", "bosses",
         _fmt_int,
         "Cumulative count of bosses killed for the first time on the realm. "
         "A line starts the week tracking began."),
    ]
    parts = [
        "<h1>Season Trends</h1>",
        '<p class="muted">Every season on one axis, lined up by <strong>week '
        "since launch</strong> (week 1 = launch day + 6). Only finished weeks are "
        "drawn, so the live season's line stops at its last complete week. Hover "
        "a point for its value.</p>",
    ]

    # Totals first: the headline numbers before the shapes. The last column is
    # every season together -- summed where a sum means something (hours,
    # sessions, kills, firsts), a dash where it does not (accounts would count a
    # returning player once per season; the summaries carry no names to dedupe).
    rec = lambda s: s.get("recorded") or {}
    def all_cell(fn):
        vals = [fn(s) for s in summaries]
        return "&mdash;" if any(v is None for v in vals) else E(_fmt_int(sum(vals)))
    trow = lambda name, f, total=None: (
        f"<tr><th>{name}</th>"
        + "".join(f"<td>{f(s)}</td>" for s in summaries)
        + f"<td><strong>{total if total is not None else '&mdash;'}</strong></td></tr>")
    tot = lambda k, fmt=_fmt_int: (lambda s: (
        "&mdash;" if s["totals"].get(k) is None else E(fmt(s["totals"][k]))))
    per_week = lambda s: (E(f"{s['totals']['hours'] / s['weeks']:,.0f}")
                          if s["weeks"] else "&mdash;")
    all_hours = sum(rec(s).get("hours") or 0.0 for s in summaries)
    all_sessions = sum(rec(s).get("sessions") or 0 for s in summaries)
    rec_cell = lambda k: (lambda s: "&mdash;" if rec(s).get(k) is None
                          else E(_fmt_int(rec(s)[k])))
    after_cell = lambda s: (E(_fmt_int(s["after_end"]["hours"]))
                            if s.get("after_end") else "&mdash;")
    parts += [
        f'<p><strong>All seasons, all time: {_fmt_int(all_hours)} play-hours '
        f"over {_fmt_int(all_sessions)} sessions.</strong> That counts every "
        "recorded session, including the current unfinished week and play on a "
        "season after it ended, which the weekly charts leave out.</p>",
        "<h2>At a glance</h2>",
        '<div style="overflow-x:auto;"><table class="data"><thead><tr><th></th>'
        + "".join(
            f'<th><span style="color:{_color(s["num"])}">&#9632;</span> '
            f"{E(s['label'])}</th>" for s in summaries)
        + "<th>All seasons</th></tr></thead><tbody>",
        trow("Launched", lambda s: E(date.fromisoformat(s["launch"]).strftime("%b %-d, %Y"))),
        trow("Ended", lambda s: (E(date.fromisoformat(s["end"]).strftime("%b %-d, %Y"))
                                  if s.get("end") else "still running")),
        trow("Weeks counted", lambda s: E(str(s["weeks"]))),
        trow("Players (accounts)", tot("accounts")),
        trow("Sessions (charted weeks)", tot("sessions"),
             all_cell(lambda s: s["totals"].get("sessions"))),
        trow("Play-hours (charted weeks)", tot("hours"),
             all_cell(lambda s: s["totals"].get("hours"))),
        trow("Play-hours per week", per_week),
        trow("Played after the season ended (hours)", after_cell,
             all_cell(lambda s: (s.get("after_end") or {}).get("hours", 0.0)
                      if s.get("recorded") else None)),
        trow("Play-hours, all recorded", rec_cell("hours"),
             all_cell(lambda s: rec(s).get("hours"))),
        trow("Sessions, all recorded", rec_cell("sessions"),
             all_cell(lambda s: rec(s).get("sessions"))),
        trow("Median hours per player", tot("median_hours_per_account",
                                            lambda v: f"{v:.1f}")),
        trow("Peak concurrent", tot("peak")),
        trow("Creatures slain", tot("kills"),
             all_cell(lambda s: s["totals"].get("kills"))),
        trow("Server firsts", tot("server_firsts"),
             all_cell(lambda s: s["totals"].get("server_firsts"))),
        "</tbody></table></div>",
    ]

    for key, title, ylabel, fmt, blurb in charts:
        series = _series(summaries, key, n)
        if len(series) < 1:
            continue
        if key == "retention":
            sizes = ", ".join(f"{s['label']} {s['cohort']}" for s in summaries)
            left_off = [s["label"] for s in summaries if not s.get("retention")]
            blurb += f" Launch-week players: {sizes}."
            if left_off:
                blurb += (f" Not drawn for {', '.join(left_off)}: fewer than "
                          f"{MIN_RETENTION_COHORT} launch-week players is too "
                          "few to read a curve from.")
        cap = 100.0 if key == "retention" else None
        svg = svg_multiline_chart(labels, series, title, ylabel=ylabel,
                                  width=max(700, n * 26 + 160), value_fmt=fmt,
                                  y_max=cap)
        parts += [
            f"<h2>{E(title)}</h2>",
            f'<p class="muted">{E(blurb)} X axis: week of the season.</p>',
            f'<div style="overflow-x:auto;">{svg}</div>',
            "<details><summary>Show as a table</summary>"
            f'<div style="overflow-x:auto;">{_week_table([s for s in summaries if s.get(key)], key, n, fmt)}</div>'
            "</details>",
        ]

    notes = [(s["label"], note) for s in summaries for note in s.get("notes", [])]
    parts.append("<h2>About these numbers</h2><ul>")
    parts.append(
        "<li>Built from the server's login/logout log, the same source as "
        "<a href=\"activity.html\">Player Activity</a>; a player is an account, "
        "however many characters it plays.</li>"
        "<li>Server firsts and creatures slain come from the bestiary, which "
        "counts every season since that season's tracking began.</li>"
        "<li>Character level over time is not shown: nothing records it, only "
        "each character's level today.</li>")
    parts += [f"<li><strong>{E(lbl)}:</strong> {E(note)}</li>" for lbl, note in notes]
    parts.append("</ul>")

    now_str = datetime.now().strftime("%b %-d, %Y %H:%M")
    write_page(out, PageCtx(PAGE), "Season Trends", "\n".join(parts),
               page_updated_at=now_str)
    print(f"[nwn-wiki] rendered season trends ({len(summaries)} seasons, {n} weeks)")
    return True
