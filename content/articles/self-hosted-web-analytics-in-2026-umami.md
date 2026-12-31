TRV Labs Engineering Publications
 

Applied Systems Architecture, AI Infrastructure & Low-Latency Engineering

 

 

 Engineering Paper • Privacy & DevOps
 

 

 
 
 

Web Infrastructure & Privacy Engineering

 

## Self-Hosted Web Analytics in 2026: Umami vs Plausible vs Matomo — Zero-Cookie GDPR-Compliant Tracking Architecture

 

A comprehensive technical evaluation of modern open-source web analytics. We compare ClickHouse vs PostgreSQL storage efficiency, sub-2KB client tracking payloads, ad-blocker evasion proxies, and production Docker Compose deployment architectures.

 

 By **TRV Labs DevOps Team**
 •
 Published: November 2026
 •
 Reading Time: 13 Minutes
 

 

 
 

 

![Self-Hosted Web Analytics Umami vs Plausible Architecture](assets/images/covers/self-hosted-web-analytics-in-2026-umami.svg)

 

Analytics architecture: Comparing real-time relational ingestion against columnar ClickHouse aggregation engines.

 

 
 

 

### Core Architectural Takeaways

 

 
- **The Payload Weight Reality:** Google Analytics 4 (GA4) forces visitors to download ~45KB of JavaScript that slows Core Web Vitals (LCP/INP). Umami and Plausible execute tracking via hyper-optimized **< 2KB scripts** executed asynchronously.
 
- **Zero-Cookie Exemption:** By generating daily-salted cryptographic hashes from the visitor's IP address and User-Agent, modern self-hosted tools count unique daily visitors without storing persistent cookies, making your site 100% exempt from GDPR/ePrivacy cookie banner mandates.
 
- **Database Architecture Determines Scale:** Umami uses PostgreSQL (ideal for < 5M pageviews/month on small servers). Plausible uses **ClickHouse** (columnar database capable of aggregating 100M+ events with sub-50ms query times).
 
- **Ad-Blocker Resilience:** Over 40% of technical audiences run uBlock Origin or Brave Shield, completely blinding GA4. Self-hosting behind a custom domain proxy (e.g. `/api/event`) restores 100% data visibility.
 

 

 
 

## 1. The Death of GA4 for Modern Developers

 

Google Analytics 4 has alienated software engineers and privacy-conscious webmasters worldwide. Its bloated client payload, clunky interface, 24-to-48 hour reporting delays, and aggressive data tracking require intrusive cookie consent banners that degrade user conversion by up to 25%.

 
 

Self-hosted privacy analytics solve this through cryptographic session hashing:

 

 Session_Hash = SHA256(Client_IP + User_Agent + Salt_Rotated_At_Midnight_UTC)
 

 

Because the salt rotates automatically every 24 hours at midnight, it is mathematically impossible to track a user across different websites or across consecutive days, completely satisfying strict EU GDPR, PECR, and CCPA compliance frameworks without collecting Personally Identifiable Information (PII).

 
 

## 2. Architecture Comparison: Umami vs Plausible vs Matomo

 

 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 

| Metric / Feature | Umami (v2.x) | Plausible CE | Matomo |
| --- | --- | --- | --- |
| Core Technology Stack | Node.js / Next.js + Prisma | Elixir / Phoenix Framework | PHP 8.x + Apache/Nginx |
| Database Storage Engine | PostgreSQL or MySQL | ClickHouse (Columnar) | MySQL / MariaDB |
| Script Payload Size | ~1.8 KB (Gzipped) | ~1.2 KB (Gzipped) | ~22.8 KB (Gzipped) |
| RAM Consumption (Idle) | ~180 MB | ~1.2 GB (ClickHouse + Elixir) | ~350 MB |
| Scale Ceiling | 10M pageviews / month | 250M+ pageviews / month | 25M pageviews / month |
| Open Source License | MIT (Fully Permissive) | AGPLv3 (Strict Copyleft) | GPLv3 |

 

 
 

## 3. Production Deployment: Zero-Overhead Umami Stack via Docker Compose

 

Umami is the easiest self-hosted analytics platform to maintain. It pairs a Next.js Node container with an existing PostgreSQL database and consumes under 250MB of RAM. Below is a production-hardened `docker-compose.yml` file with automatic healthchecks:

 

### Step 1: Production Docker Compose Configuration

 

```
version: '3.8'

services:
  umami-db:
    image: postgres:16-alpine
    container_name: umami-postgres
    restart: unless-stopped
    environment:
      POSTGRES_DB: umami
      POSTGRES_USER: umami_user
      POSTGRES_PASSWORD: StrongProductionPassword123!
    volumes:
      - umami-db-data:/var/lib/postgresql/data
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U umami_user -d umami"]
      interval: 10s
      timeout: 5s
      retries: 5

  umami-app:
    image: ghcr.io/umami-software/umami:postgresql-latest
    container_name: umami-service
    restart: unless-stopped
    depends_on:
      umami-db:
        condition: service_healthy
    environment:
      DATABASE_URL: postgres://umami_user:StrongProductionPassword123!@umami-db:5432/umami
      DATABASE_TYPE: postgresql
      APP_SECRET: 64ByteRandomHexSecretKeyForSessionEncryption
    ports:
      - "127.0.0.1:3000:3000"

volumes:
  umami-db-data:
    driver: local

```

 

### Step 2: Caddy Reverse Proxy & Ad-Blocker Bypass Script

 

To prevent browser ad-blockers from blocking your analytics tracking script, proxy the tracker under a generic path using **Caddy**:

 

```
# /etc/caddy/Caddyfile
analytics.yourdomain.com {
    reverse_proxy 127.0.0.1:3000

    # Optional: Disguise tracking endpoint to bypass naive DNS blocklists
    rewrite /stats.js /script.js
    rewrite /api/collect /api/send

    header {
        Strict-Transport-Security "max-age=31536000; includeSubDomains; preload"
        X-Content-Type-Options "nosniff"
        X-Frame-Options "DENY"
        Referrer-Policy "strict-origin-when-cross-origin"
    }
}

```

 
 

## 4. The Columnar Advantage: When ClickHouse Becomes Mandatory

 

In standard row-oriented relational databases (PostgreSQL/MySQL), counting events across time requires scanning entire rows containing metadata, user agents, referrers, and timestamps. When your site exceeds 10 million pageviews, queries like *"Calculate top referrers across last 90 days"* require full table scans across gigabytes of data.

 
 

**ClickHouse** solves this by storing data column-by-column with aggressive LZ4/ZSTD compression. When computing visitor totals, ClickHouse only reads the `timestamp` and `visitor_id` columns off disk, processing over **100 million rows per second per CPU core**. This architectural distinction is why Plausible outperforms Umami at enterprise scale, despite requiring more baseline memory.

 
 

## Frequently Asked Questions (DevOps FAQ)

 

 

 

### Do self-hosted tools comply with GDPR without a cookie consent banner?

 

Yes. Because neither Umami nor Plausible writes persistent cookies or localStorage tokens to the client machine, and IP addresses are cryptographically hashed with daily-rotating salts without being stored on disk, they operate completely within the ePrivacy Directive exemption, requiring zero cookie consent banners.

 

 

 

### How can I track custom conversion events in Umami?

 

Umami supports declarative HTML data attributes: simply add `data-umami-event="Signup Button Click"` directly to any button or link, and Umami tracks conversion metrics automatically without manual JavaScript event listeners.

 

 

 

### What is the minimum VPS hardware needed to run Umami?

 

A budget 1 vCPU / 1GB RAM virtual private server (e.g., $4/month on Hetzner or DigitalOcean) can effortlessly process up to 1.5 million monthly pageviews with sub-50ms dashboard response times.

 

 

 
 

 

**TRV Labs Engineering Publications:** Dedicated to open-source systems architecture, privacy engineering, and high-performance developer infrastructure.

 

© 2026 TRV Labs. Published for software engineers, systems architects, and infrastructure teams.

 

 

 

Author & Benchmark Methodology Disclosure

 

 Authored by **Ravindra Valand** (Principal Systems Architect, [TRV Labs](/p/about.html)). Benchmark tables and architectural sizing figures combine reproducible CLI harnesses with documented reference/modeled hardware baselines; multi-rack cluster numbers represent analytical sizing models unless a local single-node testbed is explicitly specified. See our [Benchmark & Testing Methodology](/p/methodology.html) or report technical errata via [Contact](/p/contact.html).
