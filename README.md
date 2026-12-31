# Ravindra Valand — Personal Brand & Publications Platform

Live at **[vsmm-world.github.io](https://vsmm-world.github.io/)** — a clean, professional personal brand website, engineering portfolio, and technical articles/publications platform built with vanilla HTML, CSS, and JavaScript (no build step, zero runtime dependencies beyond CDN fonts/icons).

## Overview

- **Personal Brand & Identity**: Editorial layout highlighting full-stack product engineering across NestJS, TypeScript, React, MongoDB, Prisma, Android, and Electron.
- **Refined Light & Dark Theme**: Toggleable via the header, persisted in `localStorage`, and automatically initialized from `prefers-color-scheme`.
- **Articles & Publications (`writing.html` & `article.html`)**: JSON + Markdown publishing system supporting both internal Markdown articles and external publication links, with category filtering and live search.
- **Selected Work**: Clear breakdown of private client product suites (*Anusutra Platform*, *Port Glint Suite*) and open-source repositories (*HRMS Platform*, *NestJS E-Commerce API*).
- **Live GitHub Telemetry**: Fetches public profile metrics, language breakdown, and top repositories directly from the GitHub REST API (`@vsmm-world`).
- **SEO & Google Search Console Ready**: Preserves Google Search Console site verification, canonical URLs, Open Graph/Twitter cards, JSON-LD structured data (`Person`, `WebSite`), `new/sitemap.xml`, and `robots.txt`.

## Project Structure

```text
index.html              # Main personal brand landing page
writing.html            # Searchable & filterable Articles & Publications index
article.html            # Distraction-free Markdown article reader
css/
└── styles.css          # Light/Dark design tokens, editorial layout, prose & responsive rules
js/
└── main.js             # Theme toggle, publications loader, Markdown parser, GitHub API, contact form
data/
└── publications.json   # Metadata index for all articles & publications
content/
└── articles/           # Markdown source files for internal articles
assets/
└── images/             # Portrait assets
new/sitemap.xml         # Search engine sitemap index (with Image Sitemap sub-sitemaps)
robots.txt              # Crawler directives
LICENSE                 # MIT License
```

## Managing Articles & Publications

All entries are indexed in `data/publications.json`.

### 1. Adding an Internal Markdown Article
1. Create a Markdown file in `content/articles/your-slug.md`.
2. Add an entry to `data/publications.json`:
   ```json
   {
     "slug": "your-slug",
     "title": "Your Article Title",
     "type": "Article",
     "date": "2026-12-21",
     "readingTime": "5 min read",
     "featured": true,
     "tags": ["NestJS", "Architecture"],
     "excerpt": "A concise summary shown on cards and used for meta descriptions.",
     "markdownPath": "content/articles/your-slug.md"
   }
   ```
   - Supported `type` values: `"Article"`, `"Publication"`, `"Engineering Note"`.
   - Set `"featured": true` to display the entry in the home page's **Articles & Publications** section.
3. Run `python scripts/build_site.py` to regenerate static HTML pages and `new/sitemap.xml`.

### 2. Linking an External Publication
For articles or papers hosted on external platforms (Medium, Dev.to, Hashnode, IEEE, etc.), omit `markdownPath` and provide `externalUrl`:
```json
{
  "slug": "external-paper-slug",
  "title": "External Publication Title",
  "type": "Publication",
  "date": "2026-12-21",
  "readingTime": "8 min read",
  "featured": true,
  "tags": ["Distributed Systems"],
  "excerpt": "Short abstract or summary.",
  "externalUrl": "https://example.com/your-publication"
}
```

## Customization

- **Theme & Colors**: Edit `:root` and `[data-theme="dark"]` CSS custom properties in `css/styles.css`.
- **GitHub Username**: Update `GITHUB_USERNAME` at the top of `js/main.js`.
- **SEO & Verification**: The `<meta name="google-site-verification" ... />` tag is present in `index.html`, `writing.html`, and `article.html`—keep it intact when editing `<head>` metadata.

## Running Locally

```bash
git clone https://github.com/vsmm-world/vsmm-world.github.io.git
cd vsmm-world.github.io
python -m http.server 8000
```

Then open `http://localhost:8000`.

## Author

**Ravindra Valand**
- Website: [vsmm-world.github.io](https://vsmm-world.github.io/)
- GitHub: [@vsmm-world](https://github.com/vsmm-world)
- LinkedIn: [Ravindra Valand](https://linkedin.com/in/ravindra-valand)
- X / Twitter: [@Mhz_144](https://twitter.com/Mhz_144)

## License

See [LICENSE](LICENSE).
