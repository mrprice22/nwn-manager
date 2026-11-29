"""The season registry: one ``seasons.json`` naming every realm a wiki can link to.

Every season's wiki reads the SAME file (the dev repo's copy, passed by absolute
path with ``--seasons``), so "which seasons exist, which one is live, where is
each one's wiki" has exactly one answer across the site. Two consumers:

* the Season Trends page (render/season_trends.py) -- every season that has had
  players, lined up week by week; it skips ``role: test``;
* the season switcher (header dropdown) -- every entry, test realm included,
  each linked at ``wiki_url`` (+ the current page path when ``deep_link``).

Both go through :func:`load_registry` so neither re-parses or re-validates.

Shape::

    {"seasons": [
      {"num": 1, "label": "Season 1", "role": "archived",
       "wiki_url": "https://season1.homerslotr.com/", "deep_link": false,
       "launch": "2026-05-04", "end": "2026-08-13",
       "activity_cache": "~/.local/state/nwnxee-homer/activity-sessions.json",
       "bestiary_db": "~/.local/share/Neverwinter Nights/database/bestiarydb.sqlite3",
       "summary": "season-trends/season1.json",
       "notes": ["..."]},
      {"label": "Test realm", "role": "test",
       "wiki_url": "https://dev.homerslotr.com/"}
    ]}

Rules (an entry that breaks one is warned about and SKIPPED -- a bad registry
costs that entry, never the nightly build):

* ``role`` is one of :data:`ROLES`.
* ``num`` is a unique positive int on every non-test entry. A ``test`` entry
  has **no** ``num`` (absent or null): the dev realm feeds whichever season is
  next, so a number would be a lie, and keeping it out of the numbered space
  means it can never collide with the season it previews. A num on a test entry
  is warned about and ignored, not fatal.
* ``launch`` (ISO date) is required on every non-test entry; ``end`` is
  optional and must not precede ``launch``.
* ``wiki_url`` is required (http/https) on every entry that carries a ``role``.
* ``deep_link`` defaults to ``role != "archived"``: a frozen wiki keeps no
  promise that today's page paths exist there, so the switcher sends it to root.
* ``label`` defaults to ``Season <num>`` (``Test realm`` for the test entry).
* Paths (``activity_cache``, ``bestiary_db``, ``summary``) expand ``~`` and
  resolve relative ones against the registry file's directory.

Legacy shape: the old ``season-trends.json`` (``--season-trends``, deprecated)
had no ``role`` and no ``wiki_url``. Such an entry is still accepted -- role is
inferred as ``archived`` when it has an ``end``, else ``live`` -- and its
``wiki_url`` may be missing (the switcher simply leaves it out).
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

ROLES = ("live", "archive-running", "archived", "test")
PATH_KEYS = ("activity_cache", "bestiary_db", "summary")


def _warn(msg: str) -> None:
    print(f"[nwn-wiki] warn: seasons: {msg}", file=sys.stderr)


@dataclass(frozen=True)
class Season:
    num: int | None
    label: str
    role: str
    wiki_url: str | None
    launch: date | None
    end: date | None
    deep_link: bool
    paths: dict[str, Path | None]
    notes: tuple[str, ...]
    legacy: bool = False          # came from the old role-less shape
    raw: dict = field(default_factory=dict, compare=False, repr=False)

    @property
    def is_test(self) -> bool:
        return self.role == "test"

    @property
    def in_trends(self) -> bool:
        """Season Trends charts real seasons only -- a test realm's sessions
        are the admin's."""
        return not self.is_test

    def trends_spec(self) -> dict:
        """The dict shape render/season_trends.summarize() consumes."""
        return {
            "num": self.num,
            "label": self.label,
            "launch": self.launch.isoformat() if self.launch else None,
            "end": self.end.isoformat() if self.end else None,
            "notes": list(self.notes),
            "_paths": dict(self.paths),
        }


@dataclass(frozen=True)
class Registry:
    path: Path | None
    seasons: tuple[Season, ...]   # numbered seasons by num, then test entries

    def trend_seasons(self) -> list[Season]:
        return [s for s in self.seasons if s.in_trends]

    def by_num(self, num: int) -> Season | None:
        return next((s for s in self.seasons if s.num == num), None)

    def __bool__(self) -> bool:
        return bool(self.seasons)


EMPTY = Registry(None, ())


def _date(raw, what: str, label: str) -> tuple[bool, date | None]:
    if raw in (None, ""):
        return True, None
    try:
        return True, date.fromisoformat(str(raw))
    except ValueError:
        _warn(f"{label}: {what} {raw!r} is not an ISO date -- entry skipped")
        return False, None


def _path(base: Path, raw) -> Path | None:
    if not raw:
        return None
    p = Path(str(raw)).expanduser()
    return p if p.is_absolute() else (base / p)


def _parse_entry(i: int, e, base: Path) -> Season | None:
    if not isinstance(e, dict):
        _warn(f"entry {i} is not an object -- skipped")
        return None
    label = f"entry {i}"
    legacy = "role" not in e
    role = e.get("role")
    if legacy:
        role = "archived" if e.get("end") else "live"
    elif role not in ROLES:
        _warn(f"{label}: role {role!r} is not one of {', '.join(ROLES)} -- skipped")
        return None

    num = e.get("num")
    if role == "test":
        if num is not None:
            _warn(f"{label}: a test entry carries no num (got {num!r}) -- ignored")
        num = None
    elif isinstance(num, bool) or not isinstance(num, int) or num < 1:
        _warn(f"{label}: num {num!r} must be a positive integer -- skipped")
        return None
    label = str(e.get("label") or (f"Season {num}" if num else "Test realm"))

    ok, launch = _date(e.get("launch"), "launch", label)
    if not ok:
        return None
    ok, end = _date(e.get("end"), "end", label)
    if not ok:
        return None
    if role != "test" and launch is None:
        _warn(f"{label}: launch date is required -- skipped")
        return None
    if launch and end and end < launch:
        _warn(f"{label}: end {end} is before launch {launch} -- skipped")
        return None

    url = e.get("wiki_url")
    if url is not None and not (isinstance(url, str)
                                and url.startswith(("https://", "http://"))):
        _warn(f"{label}: wiki_url {url!r} is not an http(s) URL -- skipped")
        return None
    if url is None and not legacy:
        _warn(f"{label}: wiki_url is required -- skipped")
        return None
    if url and not url.endswith("/"):
        url += "/"

    deep = e.get("deep_link")
    if deep is None:
        deep = role != "archived"
    elif not isinstance(deep, bool):
        _warn(f"{label}: deep_link {deep!r} is not true/false -- skipped")
        return None

    notes = e.get("notes") or []
    if isinstance(notes, str):
        notes = [notes]
    return Season(
        num=num, label=label, role=role, wiki_url=url, launch=launch, end=end,
        deep_link=deep, paths={k: _path(base, e.get(k)) for k in PATH_KEYS},
        notes=tuple(str(n) for n in notes), legacy=legacy, raw=dict(e))


def load_registry(path: Path | str) -> Registry:
    """Parse + validate a registry file. Never raises on content: an unreadable
    or malformed file warns and yields an empty registry, a bad entry warns and
    is skipped."""
    path = Path(path).expanduser()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as ex:
        _warn(f"cannot read {path}: {ex}")
        return EMPTY
    entries = data.get("seasons") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        _warn(f"{path}: no \"seasons\" list")
        return EMPTY
    base = path.resolve().parent
    out: list[Season] = []
    seen: set[int] = set()
    for i, e in enumerate(entries):
        s = _parse_entry(i, e, base)
        if s is None:
            continue
        if s.num is not None:
            if s.num in seen:
                _warn(f"{s.label}: duplicate num {s.num} -- skipped")
                continue
            seen.add(s.num)
        out.append(s)
    out.sort(key=lambda s: (s.num is None, s.num or 0))
    return Registry(path, tuple(out))
