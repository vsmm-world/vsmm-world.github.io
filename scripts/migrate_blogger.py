#!/usr/bin/env python3
"""
Migrate Blogger exports (TRV Labs & VSMM Tech) into clean Markdown files,
download & optimize unique images (converting to WebP), and generate
unique SVG covers whenever an image URL would otherwise be duplicated.
"""

import hashlib
import html
import io
import json
import os
import re
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent

TRV_EXPORT = Path(r"C:\Users\theki\.gemini\antigravity\brain\e7dcb11a-f403-4fe7-b872-4b77ca9f7b06\.system_generated\steps\337\output.txt")
VSMM_EXPORT = Path(r"C:\Users\theki\.gemini\antigravity\brain\e7dcb11a-f403-4fe7-b872-4b77ca9f7b06\.system_generated\steps\338\output.txt")

IMG_MIGRATED_DIR = ROOT / "assets" / "images" / "migrated"
IMG_COVERS_DIR = ROOT / "assets" / "images" / "covers"
CONTENT_ENG_DIR = ROOT / "content" / "articles"
CONTENT_ED_DIR = ROOT / "content" / "editorial"


class BloggerHTMLToMarkdown(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out = []
        self.in_pre = False
        self.in_code = False
        self.list_stack = []
        self.link_href = None
        self.link_text = []
        self.in_link = False
        self.skip_depth = 0
        self.in_th = False
        self.table_rows = []
        self.current_row = []
        self.current_cell = []
        self.in_cell = False

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        attr_dict = dict(attrs)
        if tag in ("script", "style"):
            self.skip_depth += 1
            return
        if self.skip_depth:
            return

        if tag in ("h1", "h2", "h3", "h4"):
            level = {"h1": "##", "h2": "##", "h3": "###", "h4": "####"}[tag]
            self.out.append(f"\n\n{level} ")
        elif tag in ("p", "div"):
            if not self.in_pre:
                self.out.append("\n\n")
        elif tag == "br":
            self.out.append("\n" if self.in_pre else "  \n")
        elif tag == "hr":
            self.out.append("\n\n---\n\n")
        elif tag == "blockquote":
            self.out.append("\n\n> ")
        elif tag == "pre":
            self.in_pre = True
            self.out.append("\n\n```\n")
        elif tag == "code":
            if not self.in_pre:
                self.in_code = True
                self.out.append("`")
        elif tag in ("strong", "b"):
            if not self.in_pre:
                self.out.append("**")
        elif tag in ("em", "i"):
            if not self.in_pre:
                self.out.append("*")
        elif tag == "ul":
            self.list_stack.append(("ul", 0))
            self.out.append("\n")
        elif tag == "ol":
            self.list_stack.append(("ol", 0))
            self.out.append("\n")
        elif tag == "li":
            if self.list_stack:
                ltype, idx = self.list_stack[-1]
                idx += 1
                self.list_stack[-1] = (ltype, idx)
                prefix = f"{idx}. " if ltype == "ol" else "- "
                self.out.append(f"\n{prefix}")
            else:
                self.out.append("\n- ")
        elif tag == "a":
            href = attr_dict.get("href", "").strip()
            if href and not href.startswith("javascript:"):
                self.in_link = True
                self.link_href = href
                self.link_text = []
        elif tag == "img":
            src = (attr_dict.get("src") or attr_dict.get("data-src") or "").strip()
            alt = (attr_dict.get("alt") or "").strip()
            if src:
                self.out.append(f"\n\n![{alt}]({src})\n\n")
        elif tag == "table":
            self.table_rows = []
        elif tag == "tr":
            self.current_row = []
        elif tag in ("th", "td"):
            self.in_cell = True
            self.current_cell = []

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in ("script", "style"):
            if self.skip_depth:
                self.skip_depth -= 1
            return
        if self.skip_depth:
            return

        if tag in ("h1", "h2", "h3", "h4", "p", "div", "blockquote"):
            if not self.in_pre:
                self.out.append("\n\n")
        elif tag == "pre":
            self.in_pre = False
            self.out.append("\n```\n\n")
        elif tag == "code":
            if not self.in_pre and self.in_code:
                self.in_code = False
                self.out.append("`")
        elif tag in ("strong", "b"):
            if not self.in_pre:
                self.out.append("**")
        elif tag in ("em", "i"):
            if not self.in_pre:
                self.out.append("*")
        elif tag in ("ul", "ol"):
            if self.list_stack:
                self.list_stack.pop()
            self.out.append("\n\n")
        elif tag == "a":
            if self.in_link:
                text = "".join(self.link_text).strip() or self.link_href
                # Avoid wrapping image markdown in links
                if text.startswith("!["):
                    self.out.append(text)
                else:
                    self.out.append(f"[{text}]({self.link_href})")
                self.in_link = False
                self.link_href = None
                self.link_text = []
        elif tag in ("th", "td"):
            if self.in_cell:
                cell_txt = re.sub(r"\s+", " ", "".join(self.current_cell)).strip()
                self.current_row.append(cell_txt.replace("|", "\\|"))
                self.in_cell = False
        elif tag == "tr":
            if self.current_row:
                self.table_rows.append(self.current_row)
                self.current_row = []
        elif tag == "table":
            if self.table_rows:
                cols = max(len(r) for r in self.table_rows)
                lines = []
                for idx, row in enumerate(self.table_rows):
                    padded = row + [""] * (cols - len(row))
                    lines.append("| " + " | ".join(padded) + " |")
                    if idx == 0:
                        lines.append("| " + " | ".join(["---"] * cols) + " |")
                self.out.append("\n\n" + "\n".join(lines) + "\n\n")
                self.table_rows = []

    def handle_data(self, data):
        if self.skip_depth:
            return
        if self.in_cell:
            self.current_cell.append(data)
            return
        if self.in_link:
            self.link_text.append(data)
            return
        if self.in_pre:
            self.out.append(data)
        else:
            cleaned = re.sub(r"[ \t]+", " ", data)
            self.out.append(cleaned)

    def get_markdown(self):
        raw = "".join(self.out)
        raw = re.sub(r"\n{3,}", "\n\n", raw)
        # Clean empty bold/italic markers
        raw = re.sub(r"\*\*\s*\*\*", "", raw)
        return raw.strip()


def slugify_from_url(url, title):
    m = re.search(r"/([^/]+)\.html$", url or "")
    if m:
        slug = m.group(1)
    else:
        slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    return slug[:90].strip("-")


def clean_excerpt(md_text, max_len=190):
    # Strip markdown images, headings, code blocks
    text = re.sub(r"```[\s\S]*?```", "", md_text)
    text = re.sub(r"!\[[^\]]*\]\([^)]+\)", "", text)
    text = re.sub(r"^#{1,6}\s+.*$", "", text, flags=re.M)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"[`*_>|#-]", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= max_len:
        return text
    cut = text[:max_len].rsplit(" ", 1)[0]
    return cut + "…"


def estimate_reading_time(md_text):
    words = len(re.findall(r"\S+", md_text))
    mins = max(2, round(words / 230))
    return f"{mins} min read"


def generate_unique_svg_cover(slug, title, channel, tags):
    IMG_COVERS_DIR.mkdir(parents=True, exist_ok=True)
    out_path = IMG_COVERS_DIR / f"{slug}.svg"

    # Deterministic palette per slug hash
    h = int(hashlib.sha256(slug.encode("utf-8")).hexdigest()[:8], 16)
    if channel == "engineering":
        palettes = [
            ("#090d16", "#0f172a", "#38bdf8", "#34d399"),
            ("#0b1120", "#172554", "#60a5fa", "#a78bfa"),
            ("#090f13", "#111827", "#2dd4bf", "#38bdf8"),
            ("#0f172a", "#1e1b4b", "#818cf8", "#38bdf8"),
        ]
        eyebrow = "SYSTEMS &amp; AI INFRASTRUCTURE"
    else:
        palettes = [
            ("#14090b", "#2a0f14", "#f87171", "#fbbf24"),
            ("#0f0b1a", "#1e1b4b", "#c084fc", "#f472b6"),
            ("#111827", "#1f2937", "#fb923c", "#facc15"),
            ("#0c1220", "#172554", "#38bdf8", "#f43f5e"),
        ]
        eyebrow = "CANON &amp; CINEMATIC CHRONICLES"

    bg1, bg2, c1, c2 = palettes[h % len(palettes)]

    # Wrap title into up to 3 lines
    words = title.split()
    lines = []
    cur = ""
    for w in words:
        if len(cur) + len(w) + 1 <= 42:
            cur = (cur + " " + w).strip()
        else:
            lines.append(cur)
            cur = w
            if len(lines) == 3:
                break
    if cur and len(lines) < 3:
        lines.append(cur)
    if len(lines) == 3 and len(" ".join(words)) > sum(len(x) for x in lines) + 2:
        lines[-1] = lines[-1][:38].rstrip() + "…"

    title_tspans = ""
    for idx, line in enumerate(lines):
        y = 265 + idx * 54
        title_tspans += f'<text x="72" y="{y}" fill="#f8fafc" font-family="Inter, system-ui, sans-serif" font-size="38" font-weight="800">{html.escape(line)}</text>\n'

    tag_pills = ""
    tx = 72
    for t in (tags or [])[:4]:
        label = html.escape(t[:20])
        w = max(80, len(label) * 9 + 28)
        tag_pills += f'<rect x="{tx}" y="520" width="{w}" height="34" rx="17" fill="#1e293b" stroke="{c1}" stroke-opacity="0.45"/><text x="{tx + w/2}" y="542" text-anchor="middle" fill="#e2e8f0" font-family="ui-monospace, monospace" font-size="13">{label}</text>'
        tx += w + 12

    cx = 960 + (h % 90)
    cy = 240 + ((h >> 4) % 120)

    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1200 675" width="1200" height="675">
  <defs>
    <linearGradient id="g_{slug[:10]}" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="{bg1}"/>
      <stop offset="100%" stop-color="{bg2}"/>
    </linearGradient>
    <linearGradient id="l_{slug[:10]}" x1="0" y1="0" x2="1" y2="0">
      <stop offset="0%" stop-color="{c1}"/>
      <stop offset="100%" stop-color="{c2}"/>
    </linearGradient>
  </defs>
  <rect width="1200" height="675" fill="url(#g_{slug[:10]})"/>
  <g stroke="#ffffff" stroke-opacity="0.05" stroke-width="1">
    <path d="M0 135 H1200 M0 270 H1200 M0 405 H1200 M0 540 H1200"/>
    <path d="M200 0 V675 M400 0 V675 M600 0 V675 M800 0 V675 M1000 0 V675"/>
  </g>
  <circle cx="{cx}" cy="{cy}" r="210" fill="{c1}" fill-opacity="0.08"/>
  <circle cx="{cx}" cy="{cy}" r="130" fill="none" stroke="{c2}" stroke-opacity="0.25" stroke-width="2" stroke-dasharray="8 8"/>
  <rect x="72" y="150" width="96" height="5" rx="2.5" fill="url(#l_{slug[:10]})"/>
  <text x="72" y="195" fill="{c1}" font-family="ui-monospace, Menlo, monospace" font-size="15" font-weight="700" letter-spacing="2.5">{eyebrow}</text>
  {title_tspans}
  {tag_pills}
  <text x="72" y="615" fill="#94a3b8" font-family="ui-monospace, monospace" font-size="14">ravindra valand · vsmm-world.github.io</text>
</svg>"""
    out_path.write_text(svg, encoding="utf-8")
    return f"assets/images/covers/{slug}.svg"


def predownload_urls(url_slug_pairs):
    from concurrent.futures import ThreadPoolExecutor, as_completed
    IMG_MIGRATED_DIR.mkdir(parents=True, exist_ok=True)
    results = {}

    def worker(url, slug):
        out_webp = IMG_MIGRATED_DIR / f"{slug}.webp"
        if out_webp.exists():
            return url, f"assets/images/migrated/{slug}.webp"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                raw = resp.read()
            img = Image.open(io.BytesIO(raw))
            if img.mode in ("RGBA", "P"):
                img = img.convert("RGB")
            if img.width > 1200:
                ratio = 1200 / img.width
                img = img.resize((1200, int(img.height * ratio)), Image.Resampling.LANCZOS)
            img.save(out_webp, "WEBP", quality=82, method=4)
            return url, f"assets/images/migrated/{slug}.webp"
        except Exception:
            return url, None

    with ThreadPoolExecutor(max_workers=12) as pool:
        futs = [pool.submit(worker, u, s) for u, s in url_slug_pairs]
        for f in as_completed(futs):
            u, p = f.result()
            if p:
                results[u] = p
    return results


def download_and_optimize_image(url, slug, prefetched=None):
    if prefetched is not None:
        return prefetched.get(url)
    IMG_MIGRATED_DIR.mkdir(parents=True, exist_ok=True)
    out_webp = IMG_MIGRATED_DIR / f"{slug}.webp"
    if out_webp.exists():
        return f"assets/images/migrated/{slug}.webp"

    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            raw = resp.read()
        img = Image.open(io.BytesIO(raw))
        if img.mode in ("RGBA", "P"):
            img = img.convert("RGB")
        if img.width > 1200:
            ratio = 1200 / img.width
            img = img.resize((1200, int(img.height * ratio)), Image.Resampling.LANCZOS)
        img.save(out_webp, "WEBP", quality=82, method=4)
        return f"assets/images/migrated/{slug}.webp"
    except Exception as e:
        print(f"  [warn] image download failed for {slug} ({url}): {e}")
        return None


def migrate_blog(export_path, channel, source_name, content_dir, used_urls, used_hashes, prefetched=None):
    data = json.load(open(export_path, encoding="utf-8"))
    items = data.get("items", [])
    records = []
    seen_slugs = set()

    for post in items:
        title = html.unescape(post.get("title", "").strip())
        orig_url = post.get("url", "")
        slug = slugify_from_url(orig_url, title)
        if slug in seen_slugs:
            slug = f"{slug}-{post.get('id', '')[-4:]}"
        seen_slugs.add(slug)

        published = post.get("published", "")[:10]
        labels = [l.strip() for l in (post.get("labels") or []) if l.strip()]

        parser = BloggerHTMLToMarkdown()
        parser.feed(post.get("content", ""))
        md_body = parser.get_markdown()

        # Find all image references in md_body
        img_matches = re.findall(r"!\[([^\]]*)\]\(([^)]+)\)", md_body)
        cover_path = None

        for idx, (alt, img_url) in enumerate(img_matches):
            replacement = None
            if img_url not in used_urls:
                local_rel = download_and_optimize_image(img_url, f"{slug}-{idx+1}" if idx > 0 else slug, prefetched)
                if local_rel and (ROOT / local_rel).exists():
                    # Also deduplicate by file content hash
                    file_bytes = (ROOT / local_rel).read_bytes()
                    fhash = hashlib.md5(file_bytes).hexdigest()
                    if fhash not in used_hashes:
                        used_urls.add(img_url)
                        used_hashes.add(fhash)
                        replacement = local_rel
                    else:
                        (ROOT / local_rel).unlink(missing_ok=True)
            if idx == 0:
                if replacement:
                    cover_path = replacement
                else:
                    cover_path = generate_unique_svg_cover(slug, title, channel, labels)
                md_body = md_body.replace(f"![{alt}]({img_url})", f"![{alt or title}]({cover_path})", 1)
            else:
                if replacement:
                    md_body = md_body.replace(f"![{alt}]({img_url})", f"![{alt or title}]({replacement})", 1)
                else:
                    # Remove duplicate inline image so no image repeats across posts
                    md_body = md_body.replace(f"![{alt}]({img_url})", "", 1)

        if not cover_path:
            cover_path = generate_unique_svg_cover(slug, title, channel, labels)
            md_body = f"![{title}]({cover_path})\n\n" + md_body

        md_body = re.sub(r"\n{3,}", "\n\n", md_body).strip() + "\n"

        content_dir.mkdir(parents=True, exist_ok=True)
        md_file = content_dir / f"{slug}.md"
        md_file.write_text(md_body, encoding="utf-8")

        rel_md = md_file.relative_to(ROOT).as_posix()
        records.append({
            "slug": slug,
            "title": title,
            "type": "Engineering Note" if channel == "engineering" else "Chronicle",
            "source": source_name,
            "originalUrl": orig_url,
            "date": published,
            "readingTime": estimate_reading_time(md_body),
            "featured": False,
            "tags": labels[:5] if labels else ([source_name]),
            "coverImage": cover_path,
            "excerpt": clean_excerpt(md_body),
            "markdownPath": rel_md,
        })

    return records


def main():
    used_urls = set()
    used_hashes = set()

    # Preserve existing 3 native engineering articles in data/publications.json
    pub_path = ROOT / "data" / "publications.json"
    existing_pubs = json.loads(pub_path.read_text(encoding="utf-8"))
    native_pubs = [p for p in existing_pubs if p.get("source", "Native") == "Native" and not p.get("originalUrl")]

    print("Prefetching unique images in parallel...")
    url_slug_pairs = []
    seen_fetch = set()
    for exp in (TRV_EXPORT, VSMM_EXPORT):
        for post in json.load(open(exp, encoding="utf-8")).get("items", []):
            slug = slugify_from_url(post.get("url", ""), html.unescape(post.get("title", "")))
            for idx, img_url in enumerate(re.findall(r'<img[^>]+src=["\']([^"\']+)["\']', post.get("content", ""), re.I)):
                if img_url not in seen_fetch:
                    seen_fetch.add(img_url)
                    url_slug_pairs.append((img_url, f"{slug}-{idx+1}" if idx > 0 else slug))
    prefetched = predownload_urls(url_slug_pairs)
    print(f"  -> Prefetched {len(prefetched)}/{len(url_slug_pairs)} unique images.")

    print("Migrating TRV Labs (Engineering)...")
    trv_records = migrate_blog(TRV_EXPORT, "engineering", "TRV Labs", CONTENT_ENG_DIR, used_urls, used_hashes, prefetched)
    print(f"  -> Migrated {len(trv_records)} TRV Labs posts.")

    all_engineering = native_pubs + trv_records
    all_engineering.sort(key=lambda x: x.get("date", ""), reverse=True)
    pub_path.write_text(json.dumps(all_engineering, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    print("Migrating VSMM Tech (Editorial)...")
    vsmm_records = migrate_blog(VSMM_EXPORT, "editorial", "VSMM Tech", CONTENT_ED_DIR, used_urls, used_hashes, prefetched)
    vsmm_records.sort(key=lambda x: x.get("date", ""), reverse=True)
    ed_path = ROOT / "data" / "editorial.json"
    ed_path.write_text(json.dumps(vsmm_records, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"  -> Migrated {len(vsmm_records)} VSMM Tech posts.")

    # Verify zero duplicate cover images
    covers = [r["coverImage"] for r in trv_records + vsmm_records]
    assert len(covers) == len(set(covers)), "Duplicate cover image detected!"
    print(f"Verified {len(covers)} unique non-duplicate cover images.")


if __name__ == "__main__":
    main()
