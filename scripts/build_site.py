#!/usr/bin/env python3
"""
Static HTML generator for Ravindra Valand's Engineering & Editorial articles.
Pre-renders:
  - /articles/<slug>.html  (Engineering: Native + TRV Labs)
  - /editorial/<slug>.html (Pop-Culture & Canon: VSMM Tech)
  - /sitemaps/sitemap.xml  (Sitemap Index)
  - /sitemaps/sitemap-core.xml
  - /sitemaps/sitemap-engineering.xml
  - /sitemaps/sitemap-editorial.xml
"""

import html
import json
import re
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASE_URL = "https://vsmm-world.github.io"
GSC_VERIFICATION = "QppgWOc9OsH5acBmqPr7bt8Was4qO0kCAD2RNFQ9ZTU"


def slugify_heading(text):
    s = re.sub(r"[^a-z0-9\s-]", "", text.lower()).strip()
    s = re.sub(r"\s+", "-", s)
    return s or "section"


def render_inline_md(text):
    out = html.escape(text, quote=False)
    out = re.sub(r"`([^`]+)`", r"<code>\1</code>", out)
    out = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", out)
    out = re.sub(r"\*([^*]+)\*", r"<em>\1</em>", out)

    def img_repl(m):
        alt = m.group(1)
        src = m.group(2)
        if src.startswith("assets/"):
            src = "../" + src
        return f'<img src="{html.escape(src)}" alt="{alt}" loading="lazy">'

    out = re.sub(r"!\[([^\]]*)\]\(([^)\s]+)\)", img_repl, out)
    out = re.sub(
        r"\[([^\]]+)\]\((https?://[^\s)]+)\)",
        r'<a href="\2" target="_blank" rel="noopener noreferrer">\1</a>',
        out,
    )
    return out


def md_to_html_and_toc(md_text, article_title):
    lines = md_text.replace("\r\n", "\n").split("\n")
    out = []
    toc = []
    seen_ids = {}
    in_code = False
    code_lines = []
    code_lang = ""
    list_type = None
    table_rows = []
    paragraph = []

    def unique_id(heading):
        base = slugify_heading(heading)
        cnt = seen_ids.get(base, 0) + 1
        seen_ids[base] = cnt
        return base if cnt == 1 else f"{base}-{cnt}"

    def flush_para():
        nonlocal paragraph
        if not paragraph:
            return
        joined = " ".join(paragraph)
        img_only = re.match(r"^!\[([^\]]*)\]\(([^)\s]+)\)$", joined)
        bold_heading = re.match(r"^\*\*([^*]{4,95})\*\*$", joined)
        if img_only:
            alt = html.escape(img_only.group(1))
            src = img_only.group(2)
            if src.startswith("assets/"):
                src = "../" + src
            cap = f"<figcaption>{alt}</figcaption>" if alt and alt != html.escape(article_title) else ""
            out.append(f'<figure><img src="{html.escape(src)}" alt="{alt}" loading="lazy" width="1200" height="675">{cap}</figure>')
        elif bold_heading and not joined.endswith((".", "!", "?", ":")):
            h_text = bold_heading.group(1).strip()
            hid = unique_id(h_text)
            toc.append((2, hid, h_text))
            out.append(f'<h2 id="{hid}">{render_inline_md(h_text)}</h2>')
        else:
            out.append(f"<p>{render_inline_md(joined)}</p>")
        paragraph = []

    def close_list():
        nonlocal list_type
        if list_type:
            out.append(f"</{list_type}>")
            list_type = None

    def flush_table():
        nonlocal table_rows
        if not table_rows:
            return
        parsed = [[c.strip() for c in r.strip("|").split("|")] for r in table_rows]
        header = parsed[0]
        body = [r for r in parsed[1:] if not all(re.match(r"^:?-{2,}:?$", c) for c in r)]
        t = "<table><thead><tr>" + "".join(f"<th>{render_inline_md(h)}</th>" for h in header) + "</tr></thead>"
        if body:
            t += "<tbody>" + "".join("<tr>" + "".join(f"<td>{render_inline_md(c)}</td>" for c in row) + "</tr>" for row in body) + "</tbody>"
        t += "</table>"
        out.append(t)
        table_rows = []

    for line in lines:
        trimmed = line.strip()
        if trimmed.startswith("```"):
            flush_para()
            close_list()
            flush_table()
            if not in_code:
                in_code = True
                code_lang = trimmed[3:].strip()
                code_lines = []
            else:
                lang_attr = f' data-lang="{html.escape(code_lang)}"' if code_lang else ""
                out.append(f'<div class="code-block-wrap"><button type="button" class="copy-code-btn" aria-label="Copy code">Copy</button><pre{lang_attr}><code>{html.escape(chr(10).join(code_lines))}</code></pre></div>')
                in_code = False
            continue

        if in_code:
            code_lines.append(line)
            continue

        if not trimmed:
            flush_para()
            close_list()
            flush_table()
            continue

        if re.match(r"^---+$", trimmed):
            flush_para()
            close_list()
            flush_table()
            out.append("<hr>")
            continue

        if trimmed.startswith("|") and trimmed.endswith("|"):
            flush_para()
            close_list()
            table_rows.append(trimmed)
            continue
        else:
            flush_table()

        if trimmed.startswith("# "):
            flush_para()
            close_list()
            continue

        if trimmed.startswith("## "):
            flush_para()
            close_list()
            h_text = trimmed[3:].strip()
            hid = unique_id(h_text)
            toc.append((2, hid, h_text))
            out.append(f'<h2 id="{hid}">{render_inline_md(h_text)}</h2>')
            continue

        if trimmed.startswith("### "):
            flush_para()
            close_list()
            h_text = trimmed[4:].strip()
            hid = unique_id(h_text)
            toc.append((3, hid, h_text))
            out.append(f'<h3 id="{hid}">{render_inline_md(h_text)}</h3>')
            continue

        if trimmed.startswith("#### "):
            flush_para()
            close_list()
            out.append(f"<h4>{render_inline_md(trimmed[5:].strip())}</h4>")
            continue

        if trimmed.startswith("> "):
            flush_para()
            close_list()
            out.append(f"<blockquote><p>{render_inline_md(trimmed[2:])}</p></blockquote>")
            continue

        ul_m = re.match(r"^[-*]\s+(.+)$", trimmed)
        if ul_m:
            flush_para()
            if list_type and list_type != "ul":
                close_list()
            if not list_type:
                list_type = "ul"
                out.append("<ul>")
            out.append(f"<li>{render_inline_md(ul_m.group(1))}</li>")
            continue

        ol_m = re.match(r"^\d+\.\s+(.+)$", trimmed)
        if ol_m:
            flush_para()
            if list_type and list_type != "ol":
                close_list()
            if not list_type:
                list_type = "ol"
                out.append("<ol>")
            out.append(f"<li>{render_inline_md(ol_m.group(1))}</li>")
            continue

        close_list()
        paragraph.append(trimmed)

    flush_para()
    close_list()
    flush_table()
    return "\n".join(out), toc


def fmt_date(iso):
    try:
        return datetime.strptime(iso, "%Y-%m-%d").strftime("%b %d, %Y")
    except Exception:
        return iso


def render_page(item, idx, all_items, channel_dir, back_href, back_label):
    slug = item["slug"]
    title = item["title"]
    excerpt = item.get("excerpt", "")
    date_str = item.get("date", "")
    reading_time = item.get("readingTime", "")
    tags = item.get("tags", [])
    item_type = item.get("type", "Article")
    cover = item.get("coverImage") or "assets/images/Ravindra-Valand.png"
    canonical_url = f"{BASE_URL}/{channel_dir}/{slug}.html"
    og_image = f"{BASE_URL}/{cover}"

    md_path = ROOT / item["markdownPath"]
    md_text = md_path.read_text(encoding="utf-8")
    body_html, toc = md_to_html_and_toc(md_text, title)

    toc_html = ""
    if len(toc) >= 2:
        toc_items = "".join(
            f'<li class="toc-level-{lvl}"><a href="#{hid}">{html.escape(htext)}</a></li>'
            for lvl, hid, htext in toc
        )
        toc_html = f"""
        <aside class="toc-sidebar" aria-label="Table of contents">
            <div class="toc-card">
                <div class="toc-title">On this page</div>
                <ul class="toc-list">{toc_items}</ul>
            </div>
        </aside>"""

    # Prev / Next
    prev_item = all_items[idx - 1] if idx > 0 else None
    next_item = all_items[idx + 1] if idx + 1 < len(all_items) else None
    nav_html = '<nav class="article-pager" aria-label="Article navigation">'
    if prev_item:
        nav_html += f'<a href="{prev_item["slug"]}.html" class="pager-link"><span class="pager-dir">← Previous</span><span class="pager-title">{html.escape(prev_item["title"])}</span></a>'
    else:
        nav_html += "<span></span>"
    if next_item:
        nav_html += f'<a href="{next_item["slug"]}.html" class="pager-link pager-next"><span class="pager-dir">Next →</span><span class="pager-title">{html.escape(next_item["title"])}</span></a>'
    nav_html += "</nav>"

    # Related (up to 3 sharing tags)
    tag_set = set(t.lower() for t in tags)
    scored = []
    for other in all_items:
        if other["slug"] == slug:
            continue
        overlap = len(tag_set & set(t.lower() for t in other.get("tags", [])))
        if overlap > 0:
            scored.append((overlap, other))
    scored.sort(key=lambda x: (-x[0], x[1].get("date", "")), reverse=False)
    related = [x[1] for x in scored[:3]]
    related_html = ""
    if related:
        cards = "".join(
            f'<a href="{r["slug"]}.html" class="related-card"><span class="article-type-badge">{html.escape(r.get("type","Article"))}</span><h4>{html.escape(r["title"])}</h4><span class="related-meta">{html.escape(fmt_date(r.get("date","")))}</span></a>'
            for r in related
        )
        related_html = f'<section class="related-section"><h3 class="related-heading">Related Reading</h3><div class="related-grid">{cards}</div></section>'

    tags_html = "".join(f'<span class="tag">{html.escape(t)}</span>' for t in tags)

    json_ld = json.dumps({
        "@context": "https://schema.org",
        "@type": "BlogPosting",
        "headline": title,
        "description": excerpt,
        "image": og_image,
        "datePublished": date_str,
        "author": {"@type": "Person", "name": "Ravindra Valand", "url": BASE_URL + "/"},
        "publisher": {"@type": "Person", "name": "Ravindra Valand"},
        "mainEntityOfPage": {"@type": "WebPage", "@id": canonical_url},
    }, ensure_ascii=False)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <meta name="google-site-verification" content="{GSC_VERIFICATION}" />
    <meta name="description" content="{html.escape(excerpt)}">
    <meta name="author" content="Ravindra Valand">
    <meta name="robots" content="index, follow">
    <meta name="theme-color" content="#fafafa">

    <meta property="og:type" content="article">
    <meta property="og:url" content="{canonical_url}">
    <meta property="og:title" content="{html.escape(title)} — Ravindra Valand">
    <meta property="og:description" content="{html.escape(excerpt)}">
    <meta property="og:image" content="{og_image}">

    <meta name="twitter:card" content="summary_large_image">
    <meta name="twitter:title" content="{html.escape(title)}">
    <meta name="twitter:description" content="{html.escape(excerpt)}">
    <meta name="twitter:image" content="{og_image}">

    <title>{html.escape(title)} — Ravindra Valand</title>
    <link rel="canonical" href="{canonical_url}">
    <link rel="icon" type="image/png" href="../assets/images/Ravindra-Valand.png">

    <link rel="preconnect" href="https://fonts.googleapis.com">
    <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
    <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&family=JetBrains+Mono:wght@400;500;600;700&display=swap" rel="stylesheet" media="print" onload="this.media='all'">
    <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.5.1/css/all.min.css" media="print" onload="this.media='all'">
    <noscript>
        <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&family=JetBrains+Mono:wght@400;500;600;700&display=swap" rel="stylesheet">
        <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.5.1/css/all.min.css">
    </noscript>

    <link rel="stylesheet" href="../css/styles.css">
    <script>
        (function () {{
            const saved = localStorage.getItem('rv-theme');
            const prefersDark = window.matchMedia('(prefers-color-scheme: dark)').matches;
            document.documentElement.setAttribute('data-theme', saved || (prefersDark ? 'dark' : 'light'));
        }})();
    </script>
    <script type="application/ld+json">{json_ld}</script>
</head>
<body>
    <div class="reading-progress" id="reading-progress" aria-hidden="true"></div>
    <a href="#main-content" class="skip-link">Skip to article</a>

    <header class="site-header">
        <div class="container header-inner">
            <a href="../index.html" class="brand-logo" aria-label="Ravindra Valand Home">
                <span class="brand-mark">RV</span>
                <span>Ravindra Valand</span>
            </a>

            <nav class="nav-links" id="nav-links" aria-label="Primary navigation">
                <a href="../index.html#about" class="nav-link">About</a>
                <a href="../index.html#work" class="nav-link">Work</a>
                <a href="../writing.html" class="nav-link{' active' if channel_dir == 'articles' else ''}">Writing</a>
                <a href="../editorial.html" class="nav-link{' active' if channel_dir == 'editorial' else ''}">Editorial</a>
                <a href="../index.html#services" class="nav-link">Services</a>
                <a href="../index.html#contact" class="nav-link">Contact</a>
            </nav>

            <div class="header-actions">
                <button type="button" class="icon-btn" id="theme-toggle" aria-label="Toggle color theme" title="Toggle light/dark theme">
                    <i class="fas fa-moon" id="theme-icon"></i>
                </button>
                <button type="button" class="icon-btn mobile-menu-btn" id="mobile-menu-btn" aria-label="Toggle navigation menu" aria-expanded="false" aria-controls="nav-links">
                    <i class="fas fa-bars"></i>
                </button>
            </div>
        </div>
    </header>

    <main id="main-content">
        <div class="article-layout{' article-layout--no-toc' if not toc_html else ''}">
            <article class="article-main">
                <a href="../{back_href}" class="back-link">
                    <i class="fas fa-arrow-left" aria-hidden="true"></i>
                    <span>{back_label}</span>
                </a>

                <header class="article-header">
                    <div class="article-meta-row" style="justify-content: flex-start; gap: 1rem; flex-wrap: wrap;">
                        <span class="article-type-badge">{html.escape(item_type)}</span>
                        <span>{html.escape(fmt_date(date_str))}</span>
                        {f'<span>· {html.escape(reading_time)}</span>' if reading_time else ''}
                    </div>
                    <h1 class="article-title">{html.escape(title)}</h1>
                    <p class="article-subtitle">{html.escape(excerpt)}</p>
                    <div class="tag-list" style="margin-top: 1.15rem;">{tags_html}</div>
                </header>

                <div class="prose">
                    {body_html}
                </div>

                {nav_html}
                {related_html}
            </article>
            {toc_html}
        </div>
    </main>

    <footer class="site-footer">
        <div class="container footer-inner">
            <p class="footer-copy">&copy; <span id="footer-year"></span> Ravindra Valand. Built in Ahmedabad, India.</p>
            <nav class="footer-nav" aria-label="Footer navigation">
                <a href="../index.html">Home</a>
                <a href="../writing.html">Writing</a>
                <a href="../editorial.html">Editorial</a>
                <a href="../index.html#contact">Contact</a>
            </nav>
        </div>
    </footer>

    <div class="toast" id="toast" role="status" aria-live="polite"></div>
    <script src="../js/main.js" defer></script>
</body>
</html>
"""


def write_urlset(path, urls, include_images=False):
    entries = []
    for item in urls:
        loc, lastmod, freq, prio = item[:4]
        img_xml = ""
        if include_images and len(item) > 4 and item[4]:
            img_loc, img_title = item[4]
            img_xml = (
                f"\n    <image:image>\n"
                f"      <image:loc>{html.escape(img_loc)}</image:loc>\n"
                f"      <image:title>{html.escape(img_title)}</image:title>\n"
                f"    </image:image>"
            )
        entries.append(
            f"  <url>\n"
            f"    <loc>{html.escape(loc)}</loc>\n"
            f"    <lastmod>{lastmod}</lastmod>\n"
            f"    <changefreq>{freq}</changefreq>\n"
            f"    <priority>{prio}</priority>{img_xml}\n"
            f"  </url>"
        )
    ns = (
        'xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"\n'
        '        xmlns:image="http://www.google.com/schemas/sitemap-image/1.1"'
        if include_images
        else 'xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"'
    )
    xml = f'<?xml version="1.0" encoding="UTF-8"?>\n<urlset {ns}>\n\n' + "\n\n".join(entries) + "\n\n</urlset>\n"
    path.write_text(xml, encoding="utf-8")


def main():
    pubs = json.loads((ROOT / "data" / "publications.json").read_text(encoding="utf-8"))
    editorial = json.loads((ROOT / "data" / "editorial.json").read_text(encoding="utf-8"))

    # Add coverImage to native pubs if missing
    native_covers = {
        "multi-repo-product-suites-architecture": "assets/images/articles/multi-repo-architecture.jpg",
        "nestjs-prisma-redis-hrms-patterns": "assets/images/articles/nestjs-prisma-redis.svg",
        "dual-payment-gateways-stripe-razorpay": "assets/images/articles/dual-payment-pipeline.svg",
    }
    for p in pubs:
        if not p.get("coverImage") and p["slug"] in native_covers:
            p["coverImage"] = native_covers[p["slug"]]
    (ROOT / "data" / "publications.json").write_text(json.dumps(pubs, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    articles_dir = ROOT / "articles"
    articles_dir.mkdir(parents=True, exist_ok=True)
    for idx, item in enumerate(pubs):
        html_str = render_page(item, idx, pubs, "articles", "writing.html", "Back to Engineering Writing")
        (articles_dir / f"{item['slug']}.html").write_text(html_str, encoding="utf-8")

    editorial_dir = ROOT / "editorial"
    editorial_dir.mkdir(parents=True, exist_ok=True)
    for idx, item in enumerate(editorial):
        html_str = render_page(item, idx, editorial, "editorial", "editorial.html", "Back to Editorial Chronicles")
        (editorial_dir / f"{item['slug']}.html").write_text(html_str, encoding="utf-8")

    # Sitemaps under /new/
    new_dir = ROOT / "new"
    sub_dir = new_dir / "sitemaps"
    sub_dir.mkdir(parents=True, exist_ok=True)
    today = datetime.now().strftime("%Y-%m-%d")

    write_urlset(
        sub_dir / "core.xml",
        [
            (f"{BASE_URL}/", today, "weekly", "1.0"),
            (f"{BASE_URL}/writing.html", today, "weekly", "0.9"),
            (f"{BASE_URL}/editorial.html", today, "weekly", "0.8"),
        ],
    )
    write_urlset(
        sub_dir / "engineering.xml",
        [
            (
                f"{BASE_URL}/articles/{p['slug']}.html",
                p.get("date") or today,
                "monthly",
                "0.8",
                (f"{BASE_URL}/{p['coverImage']}", p["title"]) if p.get("coverImage") else None,
            )
            for p in pubs
        ],
        include_images=True,
    )
    write_urlset(
        sub_dir / "editorial.xml",
        [
            (
                f"{BASE_URL}/editorial/{p['slug']}.html",
                p.get("date") or today,
                "monthly",
                "0.7",
                (f"{BASE_URL}/{p['coverImage']}", p["title"]) if p.get("coverImage") else None,
            )
            for p in editorial
        ],
        include_images=True,
    )

    sitemap_index = f"""<?xml version="1.0" encoding="UTF-8"?>
<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <sitemap>
    <loc>{BASE_URL}/new/sitemaps/core.xml</loc>
    <lastmod>{today}</lastmod>
  </sitemap>
  <sitemap>
    <loc>{BASE_URL}/new/sitemaps/engineering.xml</loc>
    <lastmod>{today}</lastmod>
  </sitemap>
  <sitemap>
    <loc>{BASE_URL}/new/sitemaps/editorial.xml</loc>
    <lastmod>{today}</lastmod>
  </sitemap>
</sitemapindex>
"""
    (new_dir / "sitemap.xml").write_text(sitemap_index, encoding="utf-8")

    # Clean up old sitemap locations
    import shutil
    if (ROOT / "sitemap.xml").exists():
        (ROOT / "sitemap.xml").unlink()
    if (ROOT / "sitemaps").exists():
        shutil.rmtree(ROOT / "sitemaps")

    print(f"Built {len(pubs)} engineering HTML pages, {len(editorial)} editorial HTML pages, and 4 sitemaps under /new/.")


if __name__ == "__main__":
    main()
