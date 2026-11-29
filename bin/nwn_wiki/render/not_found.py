"""The 404 page: ``docs/404.html``, written only on a build with a season switcher.

A Cloudflare Workers static-assets binding with ``not_found_handling:
"404-page"`` serves this file -- with status 404 -- for any path the wiki does
not have. That is exactly what a season-switcher click can produce: the page
exists on the season you came from but not on this one (a creature added since,
an area renamed). So the page says which wiki you are on, links home, and lists
the other seasons; site.js re-points those links at the path you actually asked
for, so "try it on Season 2" lands on the same page there, not its front door.

The host serves it at whatever depth the missing path had, so every relative
link would resolve against the wrong directory; a ``<base>`` set to this wiki's
own root path fixes all of them at once.

Not written without a switcher: a fork that passes no ``--seasons`` keeps the
exact file set it always had.
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit

from nwn_wiki.htmlgen.chrome import (NOT_FOUND_PAGE, active_chrome,
                                     current_season, season_list_html,
                                     write_page)
from nwn_wiki.htmlgen.escape import E
from nwn_wiki.htmlgen.pagectx import PageCtx


def render_not_found(out: Path) -> bool:
    """Write ``404.html``; False (and nothing written) without a switcher."""
    chrome = active_chrome()
    cur = current_season(chrome)
    if cur is None:
        return False
    ctx = PageCtx(NOT_FOUND_PAGE)
    label = E(cur["label"])
    others = season_list_html(
        chrome, ctx, heading="Try another season", include_current=False,
        intro="The page may still exist on another season's wiki:")
    body = (
        '<h1>Page not found</h1>\n'
        f'<p>This page does not exist in <strong>{label}</strong>.</p>\n'
        f'<p><a href="{E(ctx.url("index.html"))}">Go to the {label} wiki '
        'home page</a></p>\n'
        f'{others}\n'
    )
    write_page(out, ctx, f"Page not found - {cur['label']}", body,
               chrome=chrome, base_href=urlsplit(cur["url"]).path or "/")
    return True
