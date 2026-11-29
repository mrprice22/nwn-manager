"""players/achievements.html — the Hall of Fame.

The season-end Hall of Fame in nwn_homers_lotr_s1 was a trophy case built once,
by hand, after the season closed. This is the live version: awards computed from
data the build already has and recomputed on every refresh, so the board is
current while the season is still being played.

Two kinds of award, because two different questions are being asked:

  CHARACTER awards go to one build -- most kills, deepest pockets, hardest
  hitter. The winner is a character, and the player is named beside it.

  PLAYER awards are about the person, not a single build, so they are the
  AVERAGE across every character that player owns. A player with one
  min-maxed level 60 and nine level 1 rerolls should not beat someone whose
  whole stable is strong; averaging is what makes the award mean "this player
  builds well" rather than "this player has one good character".

  ROADMAP awards credit what a player put into the module rather than into
  a character: ideas they reported that actually shipped, and the merit those
  ideas are worth. They read the roadmap credit sidecar (--roadmap-credits)
  and exist only when the build was given one.

  MILESTONE awards (First to 40 / First to 60) are character awards read from
  the level-up log (players/levels.py, statsdb.levelups): the character that
  first reached the level, by the time stamped on its level-up. Season 3
  onward only -- earlier seasons have no log and simply show no card.

  BOSS awards are character awards read from the boss kill log
  (players/bosskills.py, statsdb.boss_kills): registry-boss kills each
  character took part in. Season 3 onward only; the table is empty until the
  admin approves an award name.

  COMMUNITY awards credit what a player gave other players through the
  Donations Chest, scored by true item value under the abuse rules in
  players/chest.py. They read statsdb (Season 3 onward) and exist only when
  the season has one.

Ties list every winner: one award, but everyone level with the leader holds it.
Admin and DM characters are excluded upstream and cannot appear here; a roadmap
award goes only to a player who has a player page, which excludes them too.

FROZEN STANDINGS. The live board keeps moving, so a season's result at a given
moment is preserved by freezing it (--hof-freeze LABEL --hof-freeze-date D):
the awards are resolved once and written to ``hall-of-fame/<LABEL>.json`` as
plain display data -- award, title, winners' public names, values -- and every
later build renders that file as ``players/hall-of-fame-<LABEL>.html`` from the
JSON alone (--hof-snapshots DIR), so it keeps working after the season's vault
and databases are gone. What the freeze date means differs by award:

  * roadmap awards count only ideas dated strictly BEFORE the freeze date --
    the same rule Season 1's Hall of Fame applied with SEASON1_END, so a freeze
    re-run later still reproduces the standings of that day; community awards
    likewise count only chest withdrawals before it, milestone awards only
    level-ups before it, and boss awards only boss kills before it;
  * character and player awards are read from the characters as they are when
    the freezing build runs (the .bic files hold no history), so the freeze has
    to be run AT the date. The file records both the freeze date and the build
    timestamp, and the page prints both.

A frozen file holds no CD key, account id or character UUID: only the display
names the live page already publishes. See :func:`freeze_achievements`.
"""

from __future__ import annotations

import json
import re
import sys
from datetime import date, datetime
from pathlib import Path

from nwn_wiki.htmlgen.blocks import items_layout, toc_sidebar
from nwn_wiki.htmlgen.chrome import write_page
from nwn_wiki.htmlgen.escape import E
from nwn_wiki.htmlgen.pagectx import PageCtx
from nwn_wiki.players import bosskills, chest, levels
from nwn_wiki.render.leaderboards import dedupe
from nwn_wiki.render.players import player_link

from nwn_wiki import state

# (id, title, blurb, record key, formatter)
CHARACTER_AWARDS: list[tuple] = [
    ("slayer", "Slayer of Middle-earth", "Most creatures killed.",
     "kills_total", lambda v: f"{v:,} kills"),
    ("naturalist", "Naturalist", "Most distinct creature types killed.",
     "unique_creatures", lambda v: f"{v:,} species"),
    ("lone-wolf", "Lone Wolf", "Most kills taken solo, without a party.",
     "kills_solo", lambda v: f"{v:,} solo kills"),
    ("comrade", "Shoulder to Shoulder", "Most kills made as part of a party.",
     "kills_party", lambda v: f"{v:,} party kills"),
    ("magnate", "Magnate", "Most gold carried.",
     "gold", lambda v: f"{v:,} gp"),
    ("veteran", "Veteran", "Most experience earned.",
     "xp", lambda v: f"{v:,} xp"),
    ("ironhide", "Ironhide", "Highest maximum hit points.",
     "max_hp", lambda v: f"{v:,} hp"),
    ("dummy", "Hardest Hitter",
     "Best damage per round measured on the combat dummy.",
     "best_dpr", lambda v: f"{v:,.1f} dmg/round"),
]

# Milestone awards: (id, title, blurb, level). The EARLIEST character to reach
# the level wins -- the one character award ranked low-to-high. Read from the
# level-up log (players/levels.py); absent for a season without one.
LEVEL_AWARDS: list[tuple] = [
    ("first-to-40", "First to 40",
     "The first character on the realm to reach level 40.", 40),
    ("first-to-60", "First to 60",
     "The first character on the realm to reach level 60, the legendary cap.",
     60),
]


def _reached_fmt(level: int):
    def fmt(v) -> str:
        try:
            when = datetime.fromtimestamp(int(v)).strftime("%b %-d, %Y %H:%M")
        except (TypeError, ValueError, OverflowError, OSError):
            return f"level {level}"
        return f"level {level} on {when} {state._TZ_LABEL}"
    return fmt


def _earliest(rows: list[dict], key: str) -> list[dict]:
    """Every row tied for the LOWEST value of ``key`` (rows without it are
    out), or [] when nobody has one."""
    vals = [r[key] for r in rows if r.get(key) is not None]
    if not vals:
        return []
    best = min(vals)
    return sorted((r for r in rows if r.get(key) == best),
                  key=lambda r: r["name"].lower())


# Boss awards: (id, title, blurb, formatter). The character that took part in
# the most registry-boss kills wins, every party member credited once per kill
# as the bestiary does. Read from the Season 3 boss kill log
# (players/bosskills.py, statsdb.boss_kills); absent for a season without one.
#
# EMPTY ON PURPOSE: the machinery is wired, but a new award NAME is the admin's
# call (roadmap stat-boss-kill-log, design question). Approving it is one row:
#   ("boss-slayer", "Boss Slayer",
#    "Most registry bosses slain, solo or in a party.",
#    lambda v: f"{v:,} boss kills"),
BOSS_AWARDS: list[tuple] = []


PLAYER_AWARDS: list[tuple] = [
    ("well-rounded", "Well-Rounded",
     "Highest ability scores, averaged across all of this player's characters.",
     "avg_ability_total", lambda v: f"{v:,.1f} avg. total ability score"),
    ("dedicated", "Dedicated",
     "Most hours logged on the server. This is an account figure -- the server "
     "log records who logged in, never which character they chose.",
     "play_hours", lambda v: f"{v:g} hours"),
    ("polymath", "Polymath",
     "Most skill ranks, averaged across all of this player's characters.",
     "avg_skill_total", lambda v: f"{v:,.1f} avg. skill ranks"),
]


# Roadmap awards: (id, title, blurb, idea type or None for merit, unit). The
# names and blurbs are Season 1's (nwn_homers_lotr_s1 bin/halloffame/
# roadmapawards.py), so a season's board reads the same as the last one.
ROADMAP_AWARDS: list[tuple] = [
    ("merit-earned", "Most Merit Earned",
     "Merit points for reported ideas that shipped -- a defect is worth 1, an "
     "enhancement 2, an exploit 3.", None, "merit"),
    ("bug-hunter", "Chief Bug Hunter",
     "Most reported defects that were actually fixed and shipped.",
     "Defect", "shipped defects"),
    ("white-hat", "White Hat",
     "Most reported exploits that were closed. Finding them is one thing; "
     "reporting them is another.", "Exploit", "shipped exploits"),
    ("architect", "Chief Architect",
     "Most suggested enhancements that made it into the module.",
     "Enhancement", "shipped enhancements"),
]

# Community awards: (id, title, blurb, standings key, formatter). Read from the
# Donations Chest ledger (players/chest.py); absent for a season without one.
CHEST_AWARDS: list[tuple] = [
    ("benefactor", "Benefactor",
     "Most given through the Donations Chest: the true value of donations "
     "other players actually took. Taking back your own deposit, passing an "
     "item straight to a friend and re-donating an item that already earned "
     "you credit score nothing.",
     "given", lambda v: f"{v:,} gp given"),
    ("most-generous", "Most Generous",
     "Gave the most to the Donations Chest beyond what they took out of it.",
     "net", lambda v: f"{v:,} gp net"),
]


def chest_blurb_note() -> str:
    """The scoring rule, for the board's intro, with today's tunables."""
    return (f"Chest scores use each item's true value; anything under "
            f"{chest.VALUE_FLOOR:,} gp scores nothing and no single item counts "
            f"for more than {chest.ITEM_CAP:,} gp.")


# Fallbacks for a sidecar that predates the fields these are read from.
_SHIPPED_STATUSES = {"implemented", "deployed", "awarded"}
_MERIT_POINTS = {"Defect": 1, "Enhancement": 2, "Exploit": 3}


def _idea_date(idea: dict) -> date | None:
    raw = idea.get("date")
    if isinstance(raw, str) and len(raw) >= 10:
        try:
            return date.fromisoformat(raw[:10])
        except ValueError:
            return None
    return None


def _roadmap_rows(until: date | None) -> list[dict]:
    """One row per eligible player: shipped ideas per type, and merit earned.

    ``until`` is an exclusive cutoff: an idea dated on or after it is left out.
    An undated idea counts, as it did in Season 1 (``date.min`` < any cutoff).
    """
    ideas = state._PLAYER_IDEAS or {}
    meta = state._ROADMAP or {}
    if not ideas:
        return []
    shipped = {k for k, v in (meta.get("statuses") or {}).items()
               if (v or {}).get("board") == "shipped"} or _SHIPPED_STATUSES
    points = {t["key"]: t["merit"] for t in meta.get("types") or []
              if t.get("key") and isinstance(t.get("merit"), int)} or _MERIT_POINTS

    rows = []
    for name, rec in ideas.items():
        # Only a player with a page: admin/DM accounts own no published
        # character, so this is what keeps them off the board here too.
        if name not in state._PLAYER_SLUGS:
            continue
        row = {"name": name, "merit": 0, "Defect": 0, "Exploit": 0,
               "Enhancement": 0}
        for idea in rec.get("submitted") or []:
            if idea.get("status") not in shipped:
                continue
            when = _idea_date(idea)
            if until is not None and when is not None and when >= until:
                continue
            kind = idea.get("type") or "Enhancement"
            if kind in row:
                row[kind] += 1
            row["merit"] += points.get(kind, 0)
        rows.append(row)
    return rows


def _winners(rows: list[dict], key: str) -> list[dict]:
    """Every row tied for the highest value, or [] when nobody scores."""
    best = max((r.get(key) or 0 for r in rows), default=0)
    if best <= 0:
        return []
    return sorted((r for r in rows if (r.get(key) or 0) == best),
                  key=lambda r: r["name"].lower())


def compute_achievements(until: date | None = None) -> list[dict]:
    """Resolve every award to its winners, once.

    Kept separate from rendering because the players index needs the per-player
    medal count, and recomputing it there would let the two disagree.

    ``until`` is the freeze date: awards built from dated events (today, the
    roadmap awards) count only what happened strictly before it. The live board
    passes nothing. Character and player awards have no history to cut, so they
    are the same either way -- see the module docstring.
    """
    characters = dedupe(state._CHARACTERS)
    players = state._PLAYERS
    out: list[dict] = []

    for aid, title, blurb, key, fmt in CHARACTER_AWARDS:
        winners = _winners(characters, key)
        if winners:
            out.append({"id": aid, "title": title, "blurb": blurb,
                        "kind": "character", "key": key, "fmt": fmt,
                        "winners": winners})

    # Only a published character can hold one (admin/DM accounts own none,
    # and their rows were dropped by levels.eligible as well). The winner is a
    # copy of the character record with the reach time added under ``key``.
    for aid, title, blurb, level in LEVEL_AWARDS:
        firsts = levels.first_reached(state._LEVEL_EVENTS, level, until)
        if not firsts:
            continue
        key = f"first_{level}_at"
        rows = [dict(r, **{key: firsts[r["uuid"]]}) for r in characters
                if r.get("uuid") and r["uuid"] in firsts]
        winners = _earliest(rows, key)
        if winners:
            out.append({"id": aid, "title": title, "blurb": blurb,
                        "kind": "character", "key": key,
                        "fmt": _reached_fmt(level), "winners": winners})

    # Only a published character can hold one; admin members' own credit was
    # dropped by bosskills.kills_by_character (and they own no page anyway).
    if BOSS_AWARDS and state._BOSS_KILLS:
        tally = bosskills.kills_by_character(state._BOSS_KILLS, until)
        rows = [dict(r, boss_kills=tally[r["uuid"]]) for r in characters
                if r.get("uuid") and r["uuid"] in tally]
        for aid, title, blurb, fmt in BOSS_AWARDS:
            winners = _winners(rows, "boss_kills")
            if winners:
                out.append({"id": aid, "title": title, "blurb": blurb,
                            "kind": "character", "key": "boss_kills",
                            "fmt": fmt, "winners": winners})

    for aid, title, blurb, key, fmt in PLAYER_AWARDS:
        winners = _winners(players, key)
        if winners:
            out.append({"id": aid, "title": title, "blurb": blurb,
                        "kind": "player", "key": key, "fmt": fmt,
                        "winners": winners})

    roadmap_rows = _roadmap_rows(until)
    for aid, title, blurb, kind, unit in ROADMAP_AWARDS:
        key = kind or "merit"
        winners = _winners(roadmap_rows, key)
        if winners:
            out.append({"id": aid, "title": title, "blurb": blurb,
                        "kind": "roadmap", "key": key,
                        "fmt": (lambda u: lambda v: f"{v:,} {u}")(unit),
                        "winners": winners})

    # Only a player with a page can hold one -- the same rule as the roadmap
    # awards; admin/DM accounts were already dropped by chest.resolve.
    chest_rows = [r for r in chest.standings(state._CHEST_FACTS, until).values()
                  if r["name"] in state._PLAYER_SLUGS]
    for aid, title, blurb, key, fmt in CHEST_AWARDS:
        winners = _winners(chest_rows, key)
        if winners:
            out.append({"id": aid, "title": title, "blurb": blurb,
                        "kind": "chest", "key": key, "fmt": fmt,
                        "winners": winners})
    return out


def achievement_counts(awards: list[dict]) -> dict[str, int]:
    """Player name -> how many awards they hold.

    A character award counts for the player who owns that character, so the
    medal tally on the players index is "awards this person holds", however
    they were won.
    """
    counts: dict[str, int] = {}
    for award in awards:
        for w in award["winners"]:
            name = w["name"] if award["kind"] != "character" else w["player"]
            if name:
                counts[name] = counts.get(name, 0) + 1
    return counts


# --------------------------------------------------------------------------- #
# Rendering (shared by the live board and every frozen one)
# --------------------------------------------------------------------------- #

_KIND_TAG = {"character": "character award", "player": "player award",
             "roadmap": "roadmap award", "chest": "community award"}


def _card(ctx: PageCtx, award: dict, lines: list[str]) -> str:
    n = len(lines)
    tie = (f' <small class="muted">({n}-way tie)</small>' if n > 1 else "")
    tag = _KIND_TAG.get(award["kind"], "award")
    return (f'<div class="card" id="{E(award["id"])}">'
            f"<h2>{E(award['title'])}{tie}</h2>"
            f'<p class="muted">{E(award["blurb"])} '
            f'<span class="tag">{tag}</span></p>'
            f"<ul>{''.join(lines)}</ul></div>")


def _character_href(ctx: PageCtx, slug: str) -> str:
    return ctx.dir_url("characters") + f"{slug}.html"


def _sidebar_rows(ctx: PageCtx, awards: list[dict], current: str) -> list[str]:
    rows = ['<div class="toc-group-heading">Players</div>']
    if state._ONLINE_API:
        rows.append(
            f'<div><a href="{E(ctx.url("characters/online.html"))}">'
            "Who&#x27;s Online</a></div>")
    rows += [
        f'<div><a href="{E(ctx.url("players/index.html"))}">Players</a></div>',
        f'<div><a href="{E(ctx.url("characters/index.html"))}">Characters</a></div>',
        f'<div><a href="{E(ctx.url("characters/leaderboards.html"))}">Leaderboards</a></div>',
    ]
    if current != "live" and state._ACHIEVEMENTS:
        rows.append(f'<div><a href="{E(ctx.url("players/achievements.html"))}">'
                    "Hall of Fame</a></div>")
    rows.append('<div class="toc-group-heading">Awards</div>')
    rows += [f'<div><a href="#{E(a["id"])}">{E(a["title"])}</a></div>'
             for a in awards]
    others = [f for f in state._HOF_SNAPSHOTS if f["label"] != current]
    if others:
        rows.append('<div class="toc-group-heading">Frozen standings</div>')
        rows += [f'<div><a href="{E(ctx.url(frozen_page(f["label"])))}">'
                 f"{E(_long_date(f['freeze_date']))}</a></div>" for f in others]
    return rows


def _long_date(iso: str) -> str:
    try:
        return date.fromisoformat(iso).strftime("%B %-d, %Y")
    except (TypeError, ValueError):
        return str(iso)


def render_achievements(out) -> None:
    awards = state._ACHIEVEMENTS
    if not awards:
        return
    ctx = PageCtx("players/achievements.html")

    cards = []
    for award in awards:
        lines = []
        for w in award["winners"]:
            if award["kind"] != "character":
                who = player_link(ctx, w["name"])
                by = ""
            else:
                who = (f'<a href="{E(_character_href(ctx, w["slug"]))}">'
                       f'{E(w["name"])}</a>')
                by = (f' <span class="muted">— {player_link(ctx, w["player"])}</span>'
                      if w["player"] else "")
            lines.append(
                f"<li>{who}{by} <b>{E(award['fmt'](w[award['key']]))}</b></li>")
        cards.append(_card(ctx, award, lines))

    n_char = sum(1 for a in awards if a["kind"] == "character")
    n_player = sum(1 for a in awards if a["kind"] == "player")
    n_roadmap = sum(1 for a in awards if a["kind"] == "roadmap")
    roadmap_note = (f" {n_roadmap} credit the ideas a player reported that "
                    "shipped." if n_roadmap else "")
    n_chest = sum(1 for a in awards if a["kind"] == "chest")
    if n_chest:
        roadmap_note += (f" {n_chest} credit what a player gave others through "
                         f"the Donations Chest. {chest_blurb_note()}")
    frozen = ""
    if state._HOF_SNAPSHOTS:
        items = "".join(
            f'<li><a href="{E(ctx.url(frozen_page(f["label"])))}">Final standings '
            f"as of {E(_long_date(f['freeze_date']))}</a></li>"
            for f in state._HOF_SNAPSHOTS)
        frozen = ('<div class="card" id="frozen-standings"><h2>Frozen standings</h2>'
                  '<p class="muted">The board as it stood on a given day, kept '
                  "unchanged while this one moves on.</p>"
                  f"<ul>{items}</ul></div>")
    body = [
        "<h1>Hall of Fame</h1>",
        f"<p>{len(awards)} awards, recomputed every time the wiki is rebuilt. "
        f"{n_char} go to a single character; {n_player} are "
        f"averaged across everything a player has built.{roadmap_note} Admin "
        "and DM characters are not eligible.</p>",
        frozen,
        *cards,
    ]
    write_page(out, ctx, "Hall of Fame",
               items_layout(toc_sidebar(_sidebar_rows(ctx, awards, "live")),
                            "\n".join(b for b in body if b)))


# --------------------------------------------------------------------------- #
# Frozen standings
# --------------------------------------------------------------------------- #

FROZEN_VERSION = 1

# A label becomes a filename (hall-of-fame/<label>.json) and a page name
# (players/hall-of-fame-<label>.html), so it is held to a plain slug.
LABEL_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def frozen_page(label: str) -> str:
    """Output-root-relative path of one frozen board."""
    return f"players/hall-of-fame-{label}.html"


def _plain(v):
    """A value as JSON can hold it -- awards are ints and floats today."""
    if isinstance(v, (int, float, str)) or v is None:
        return v
    return str(v)


def freeze_achievements(awards: list[dict], label: str, freeze_date: date,
                        built_at: datetime) -> dict:
    """The JSON record of one frozen board.

    Built field by field from an allowlist rather than by copying the award
    dicts: a character winner IS a full character record, which carries the
    internal ``_cdkey`` join key and the character's ``uuid``. Neither may ever
    reach this file -- it is committed and published -- so only the public
    display fields are named here: the award, the winner's name, the owning
    player's display name, the value and its formatted text.
    """
    out_awards = []
    for a in awards:
        winners = []
        for w in a["winners"]:
            entry = {"name": w["name"]}
            if a["kind"] == "character":
                entry["player"] = w.get("player") or ""
            entry["value"] = _plain(w.get(a["key"]))
            entry["display"] = a["fmt"](w.get(a["key"]))
            winners.append(entry)
        out_awards.append({"id": a["id"], "title": a["title"],
                           "blurb": a["blurb"], "kind": a["kind"],
                           "winners": winners})
    return {
        "version": FROZEN_VERSION,
        "label": label,
        "freeze_date": freeze_date.isoformat(),
        "built_at": built_at.isoformat(timespec="seconds"),
        "awards": out_awards,
    }


def write_frozen(doc: dict, directory: Path, overwrite: bool = False) -> Path:
    """Write one frozen board; refuse to replace an existing one unless told.

    A freeze is a historic record: re-running a build with the same label a
    month later must not quietly rewrite the season's final standings.
    """
    path = Path(directory) / f"{doc['label']}.json"
    if path.exists() and not overwrite:
        raise FileExistsError(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n",
                    encoding="utf-8")
    return path


def load_frozen(directory: Path) -> list[dict]:
    """Every readable frozen board in ``directory``, newest freeze first.

    A file that does not parse, or whose label is not its own filename, is
    warned about and skipped: one bad file costs its page, never the build.
    """
    d = Path(directory)
    if not d.is_dir():
        return []
    docs = []
    for f in sorted(d.glob("*.json")):
        try:
            doc = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"[nwn-wiki] warn: hall of fame: cannot read {f}: {exc}",
                  file=sys.stderr)
            continue
        label = doc.get("label") if isinstance(doc, dict) else None
        ok = (isinstance(label, str) and LABEL_RE.match(label)
              and label == f.stem and isinstance(doc.get("awards"), list))
        try:
            date.fromisoformat(str(doc.get("freeze_date")))
        except (AttributeError, ValueError):
            ok = False
        if not ok:
            print(f"[nwn-wiki] warn: hall of fame: {f} is not a frozen board "
                  "(label must match the filename, freeze_date must be ISO); "
                  "skipped", file=sys.stderr)
            continue
        docs.append(doc)
    docs.sort(key=lambda x: (x["freeze_date"], x["label"]), reverse=True)
    return docs


def _frozen_char_link(ctx: PageCtx, name: str, player: str) -> str:
    """Link a frozen character winner to its page while that page exists.

    The JSON carries no slug (a slug can hold a uuid fragment), so it is looked
    up by name + player in this build's records -- and only an unambiguous match
    links. Once a season's characters are gone the name is shown plain.
    """
    hits = [r for r in state._CHARACTERS
            if r.get("name") == name and (r.get("player") or "") == player]
    if len({r.get("slug") for r in hits}) == 1 and hits[0].get("slug"):
        return f'<a href="{E(_character_href(ctx, hits[0]["slug"]))}">{E(name)}</a>'
    return E(name)


def render_frozen_achievements(out) -> None:
    """players/hall-of-fame-<label>.html for every frozen board, from JSON only."""
    for doc in state._HOF_SNAPSHOTS:
        ctx = PageCtx(frozen_page(doc["label"]))
        awards = [a for a in doc.get("awards") or []
                  if isinstance(a, dict) and a.get("winners")]
        cards = []
        for a in awards:
            lines = []
            for w in a["winners"]:
                if a.get("kind") == "character":
                    who = _frozen_char_link(ctx, w.get("name") or "",
                                            w.get("player") or "")
                    by = (f' <span class="muted">— '
                          f'{player_link(ctx, w["player"])}</span>'
                          if w.get("player") else "")
                else:
                    who, by = player_link(ctx, w.get("name") or ""), ""
                lines.append(f"<li>{who}{by} <b>{E(w.get('display') or '')}</b></li>")
            cards.append(_card(ctx, {"id": a.get("id") or "",
                                     "title": a.get("title") or "",
                                     "blurb": a.get("blurb") or "",
                                     "kind": a.get("kind") or ""}, lines))

        when = _long_date(doc["freeze_date"])
        built = str(doc.get("built_at") or "")
        built_txt = _long_date(built[:10]) if built else "an unrecorded date"
        has_roadmap = any(a.get("kind") == "roadmap" for a in awards)
        roadmap_note = (" Roadmap awards count only ideas dated before "
                        f"{E(when)}." if has_roadmap else "")
        live = (f' The <a href="{E(ctx.url("players/achievements.html"))}">'
                "live Hall of Fame</a> is recomputed every time the wiki is "
                "rebuilt." if state._ACHIEVEMENTS else "")
        body = [
            f"<h1>Hall of Fame — final standings as of {E(when)}</h1>",
            f"<p>These standings were frozen on {E(built_txt)} and do not "
            "change. Character and player awards are the characters as they "
            f"stood when the freeze was taken.{roadmap_note}{live}</p>",
            *cards,
        ]
        write_page(out, ctx, f"Hall of Fame — {when}",
                   items_layout(toc_sidebar(_sidebar_rows(ctx, awards,
                                                          doc["label"])),
                                "\n".join(body)))
