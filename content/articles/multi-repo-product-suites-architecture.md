When building a product suite for a client—such as an API, an admin dashboard, a customer-facing web app, and a native Android or Electron desktop client—the hardest part is rarely any single repository. The real challenge is keeping contracts, authentication, and release cycles coherent across all of them.

## Why Separate Repositories Still Make Sense

While monorepos are popular, freelance and client engagements often benefit from separate repositories per runtime:

- **Independent deployment lifecycles**: A mobile release or Electron build does not block a hotfix on the NestJS API.
- **Clearer ownership & handoff**: Client teams can onboard onto a focused frontend or backend repo without navigating unrelated build tooling.
- **Tighter CI/CD pipelines**: Each repo runs only its own tests, linter, and container build.

## Keeping Contracts in Sync

When the backend and multiple clients live in separate repositories, drift between API payloads and client expectations is the primary source of bugs. Three practices keep this manageable:

1. **DTOs as the single source of truth**: Define explicit request and response DTOs in NestJS using `class-validator` and `class-transformer`.
2. **Versioned API prefixes**: Route breaking changes through `/api/v1` and `/api/v2` so older Android or Electron builds continue working until users update.
3. **Consistent error envelopes**: Return a predictable error shape (`statusCode`, `message`, `error`, `timestamp`) across every module so every client can handle failures uniformly.

## Authentication Across Web, Admin, and Desktop

Admin panels, public web apps, and desktop clients have different session requirements:

- **Web & Admin**: Short-lived access tokens paired with refresh tokens and strict CORS/origin policies.
- **Mobile & Electron**: Token-based authentication with secure local storage and graceful re-authentication when tokens expire.

Keeping the auth module isolated and well-documented ensures every client integrates with the exact same security guarantees.
