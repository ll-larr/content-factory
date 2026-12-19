"""Render the release's onboarding Markdown as a self-contained Russian HTML guide."""

from __future__ import annotations

import argparse
from html import escape
from pathlib import Path
import re
from urllib.parse import urlsplit


INLINE = re.compile(r"(?P<code>\x60[^\x60]+\x60)|\*\*(?P<strong>.+?)\*\*|\[(?P<label>[^\]]+)\]\((?P<url>[^\s()]+)\)")
LIST_ITEM = re.compile(r"(?:(\d+)\.|[-*])\s+(.+)")
HEADING = re.compile(r"(#{1,6})\s+(.+)")

STYLE = """
:root {
  color-scheme: light dark;
  --body: #f6f4fb;
  --surface: #fff;
  --text: #222032;
  --subtle: #625d71;
  --line: #e0ddec;
  --accent: #573bc6;
  --accent-bg: #f0ecff;
}

@media (prefers-color-scheme: dark) {
  :root {
    --body: #18171c;
    --surface: #222027;
    --text: #f5f1fb;
    --subtle: #c8c2d2;
    --line: #44404d;
    --accent: #c9bcff;
    --accent-bg: #32284e;
  }
}

* { box-sizing: border-box; }
html { font-family: "Segoe UI", system-ui, sans-serif; line-height: 1.65; }
body { margin: 0; background: var(--body); color: var(--text); }
main { max-width: 80rem; margin-inline: auto; padding: clamp(1rem, 4vw, 4rem); }
h1, h2, h3 { line-height: 1.25; letter-spacing: -0.02em; }
h1 { margin: 0; font-size: clamp(2rem, 4.6vw, 3.25rem); }
h2 { margin: 2.75rem 0 1rem; font-size: clamp(1.35rem, 3vw, 1.85rem); }
p, ol, ul { margin: 0 0 1.15rem; }
.content :is(ol, ul) { padding-inline-start: 1.5rem; }
.content li + li { margin-block-start: 0.6rem; }
a { color: var(--accent); text-underline-offset: 0.19em; }
a:focus-visible { outline: 2px solid var(--accent); outline-offset: 4px; }
code {
  padding: 0.12em 0.35em;
  border-radius: 0.22rem;
  background: var(--accent-bg);
  color: var(--text);
  overflow-wrap: anywhere;
}

.layout {
  display: grid;
  grid-template-columns: minmax(11rem, 15rem) minmax(0, 1fr);
  gap: clamp(1rem, 3vw, 3rem);
  align-items: start;
  margin-block-start: 1.7rem;
}

nav, .content {
  min-width: 0;
  border: 1px solid var(--line);
  border-radius: 1rem;
  background: var(--surface);
}

nav { padding: 1rem; }
nav ul { margin: 0; padding: 0; list-style: none; }
nav a { display: block; padding: 0.33rem 0.45rem; border-radius: 0.35rem; }
nav a:hover { background: var(--accent-bg); }
nav strong { display: block; margin: 0.15rem 0.45rem 0.5rem; }
.content { padding: clamp(1.15rem, 4vw, 3rem); }
.content > p:first-child { color: var(--subtle); font-size: 1.12rem; }
.content > :last-child { margin-bottom: 0; }

@media (min-width: 60rem) {
  nav { position: sticky; top: 1rem; }
}
@media (max-width: 48rem) {
  .layout { grid-template-columns: minmax(0, 1fr); }
}
@media print {
  :root { color-scheme: light; --body: #fff; --surface: #fff; --text: #000; --subtle: #000; --accent: #000; --accent-bg: #fff; }
  main, .content { max-width: none; padding: 0; }
  .layout { display: block; margin-block-start: 1rem; }
  .content { border: 0; }
  nav { display: none; }
  h2, h3 { break-after: avoid; }
  p, li { orphans: 3; widows: 3; }
}
"""


def inline(text: str) -> str:
    html = []
    previous = 0
    for token in INLINE.finditer(text):
        html.append(escape(text[previous:token.start()]))
        if code := token["code"]:
            html.append(f"<code>{escape(code[1:-1])}</code>")
        elif strong := token["strong"]:
            html.append(f"<strong>{escape(strong)}</strong>")
        else:
            url = token["url"]
            try:
                destination = urlsplit(url)
                safe_url = destination.scheme == "https" and destination.hostname and destination.username is None and "\\" not in url
            except ValueError:
                safe_url = False
            if safe_url:
                html.append(f'<a href="{escape(url, quote=True)}">{escape(token["label"])}</a>')
            else:
                html.append(escape(token[0]))
        previous = token.end()
    html.append(escape(text[previous:]))
    return "".join(html)


def render_guide(markdown: str) -> str:
    title = ""
    blocks = []
    links = []
    paragraph = []
    list_tag = ""

    def close_block() -> None:
        nonlocal list_tag
        if paragraph:
            blocks.append(f'<p>{inline(" ".join(paragraph))}</p>')
            paragraph.clear()
        if list_tag:
            blocks.append(f"</{list_tag}>")
            list_tag = ""

    for raw in markdown.splitlines():
        line = raw.strip()
        if not line:
            close_block()
        elif heading := HEADING.fullmatch(line):
            close_block()
            level, text = len(heading[1]), heading[2]
            if level == 1 and not title:
                title = text
            elif level == 2:
                anchor = f"section-{len(links) + 1}"
                label = inline(text)
                links.append(f'<li><a href="#{anchor}">{label}</a></li>')
                blocks.append(f'<h2 id="{anchor}">{label}</h2>')
            else:
                level = max(level, 2)
                blocks.append(f"<h{level}>{inline(text)}</h{level}>")
        elif item := LIST_ITEM.fullmatch(line):
            tag = "ol" if item[1] else "ul"
            if list_tag != tag:
                close_block()
                start = f' start="{int(item[1])}"' if tag == "ol" and item[1] != "1" else ""
                blocks.append(f"<{tag}{start}>")
                list_tag = tag
            blocks.append(f"<li>{inline(item[2])}</li>")
        else:
            if list_tag:
                close_block()
            paragraph.append(line)
    close_block()
    if not title or not links:
        raise ValueError("The onboarding guide needs a title and a section")

    text = "\n".join(blocks)
    navigation = "\n".join(links)
    return f"""<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>{escape(title)}</title>
<style>{STYLE}</style>
</head>
<body>
<main>
<h1>{inline(title)}</h1>
<div class="layout">
<nav aria-label="Разделы"><strong>Разделы</strong><ul>
{navigation}
</ul></nav>
<article class="content">
{text}
</article>
</div>
</main>
</body>
</html>
"""


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("markdown", type=Path)
    parser.add_argument("html", type=Path)
    arguments = parser.parse_args()
    arguments.html.write_text(render_guide(arguments.markdown.read_text(encoding="utf-8")), encoding="utf-8")
