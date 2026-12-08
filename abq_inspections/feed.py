"""Atom feed of the most recent closures and unsatisfactory inspections.

Feed readers (and RSS-to-email services) can subscribe to this instead of
checking the map. Entry ids are tag: URIs built from stable values, so an
entry keeps its id across rebuilds and readers don't show it twice.
"""
from __future__ import annotations

from datetime import datetime, timezone
from xml.sax.saxutils import escape

FEED_RESULTS = {"closure", "unsatisfactory"}
MAX_ENTRIES = 60
TAG_AUTHORITY = "abq-inspections,2026"
TITLE = "ABQ Restaurant Inspections: closures and unsatisfactory results"


def _abs(base_url: str, path: str) -> str:
    """`path` is relative to the site root ("" = the app, "#place=x" = a
    place in it). Without a base URL, fall back to links relative to
    feed.xml, which sits at the site root."""
    if base_url:
        return base_url.rstrip("/") + "/" + path
    return "./" + path if not path or path.startswith("#") else path


def build_atom_feed(places: list[dict], *, base_url: str = "", now: datetime | None = None) -> str:
    items = []
    for p in places:
        for h in p["history"]:
            if h["result"] in FEED_RESULTS:
                items.append((h["date"], p, h))
    items.sort(key=lambda t: (t[0], t[1]["name"]), reverse=True)
    items = items[:MAX_ENTRIES]

    updated = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    out = [
        '<?xml version="1.0" encoding="utf-8"?>',
        '<feed xmlns="http://www.w3.org/2005/Atom">',
        f"  <title>{escape(TITLE)}</title>",
        "  <subtitle>Unofficial; from the City of Albuquerque's weekly food inspection report.</subtitle>",
        f"  <id>tag:{TAG_AUTHORITY}:feed</id>",
        f"  <updated>{updated}</updated>",
        f'  <link rel="alternate" type="text/html" href="{escape(_abs(base_url, ""))}"/>',
        f'  <link rel="self" type="application/atom+xml" href="{escape(_abs(base_url, "feed.xml"))}"/>',
        "  <author><name>ABQ Restaurant Inspections (independent project)</name></author>",
    ]
    for date, p, h in items:
        link = _abs(base_url, f"#place={p['id']}")
        summary_lines = [f"{h['result_label']} on {date} ({h['inspection_type']})", p["address"]]
        if h["violations"]:
            summary_lines.append(f"{len(h['violations'])} violation(s):")
            summary_lines += [f"- {v['item']}" for v in h["violations"][:8]]
            if len(h["violations"]) > 8:
                summary_lines.append(f"... and {len(h['violations']) - 8} more")
        entry_id = f"tag:{TAG_AUTHORITY}:{p['id']}/{h['inspection_id']}/{date}"
        out += [
            "  <entry>",
            f"    <title>{escape(h['result_label'])}: {escape(p['name'])}</title>",
            f"    <id>{escape(entry_id)}</id>",
            f'    <link rel="alternate" type="text/html" href="{escape(link)}"/>',
            f"    <updated>{date}T12:00:00Z</updated>",
            f'    <summary type="text">{escape(chr(10).join(summary_lines))}</summary>',
            "  </entry>",
        ]
    out.append("</feed>")
    return "\n".join(out) + "\n"
