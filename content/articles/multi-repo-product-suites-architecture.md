![Multi-repository product suite architecture connecting NestJS API, React Web/Admin, Android, and Electron clients](assets/images/articles/multi-repo-architecture.jpg)

When engineering teams build a multi-platform product suite—typically composed of a central NestJS API, a React customer-facing web application, a React internal admin dashboard, a native Android (Kotlin) app, and an Electron desktop client—the hardest architectural failures rarely happen inside any single repository. The individual applications are usually straightforward to reason about. Instead, production incidents cluster in the **seams between repositories**: silent API contract drift, mismatched authentication boundaries, inconsistent error handling, orphaned media uploads, and out-of-sync offline caches.

In a single-application project, you can get away with informal conventions because the same engineer often edits the backend controller and the frontend component in the same afternoon. In a five-repository product suite with independent release cadences—where a mobile build takes days to clear Google Play review, an Electron desktop client lingers on user machines for weeks, and the NestJS API deploys multiple times a day—informal conventions collapse.

This article presents a battle-tested architectural blueprint for designing, governing, and operating multi-repository product suites. Every pattern here is grounded in production trade-offs: concrete NestJS TypeScript modules, React data-fetching layers, Kotlin/Android networking and persistence, Electron IPC boundaries, and Docker zero-downtime deployment pipelines.

---

## 1. Multi-Repo vs. Monorepo Decision Matrix

Before designing shared contracts or CI pipelines, you must be deliberate about repository topology. Monorepos (using Turborepo, Nx, or Bazel) are frequently treated as the default answer for full-stack TypeScript teams. However, once a product suite expands beyond JavaScript/TypeScript into native Android (Gradle/Kotlin) and desktop packaging (Electron + native C++ addons), the operational calculus shifts.

### When Multi-Repo Wins

Separate repositories per runtime are often the superior choice when:

1. **Toolchains are genuinely heterogeneous.** Integrating Gradle, Android SDK/NDK toolchains, Xcode/fastlane, and Electron native rebuilds into a Node-centric monorepo often creates brittle root-level build scripts and slow CI runners.
2. **Client handoff and IP boundaries matter.** In agency, consulting, or enterprise vendor engagements, you may need to grant an external mobile team access to `suite-android` without exposing proprietary pricing engines or internal admin tooling in `suite-api` and `suite-admin`.
3. **Release cadences are fundamentally decoupled.** A hotfix to a NestJS payment webhook should not trigger or wait on a 25-minute Electron notarization pipeline or an Android APK signing workflow.
4. **CI/CD blast radius must stay small.** Focused repositories keep GitHub Actions / GitLab CI configurations under 100 lines, make Docker layer caching predictable, and eliminate complex affected-graph (`nx affected`) debugging.

### Decision Matrix

| Dimension | Multi-Repo (Per-Runtime) | Monorepo (Nx / Turborepo) |
| :--- | :--- | :--- |
| **CI/CD Isolation** | High. Each repo owns its own runners, secrets, and Docker/Gradle caches. | Medium. Requires path filtering or affected-project graphs to avoid full rebuilds. |
| **Toolchain Heterogeneity** | Native fit for Node + Gradle + Electron-builder. Zero cross-ecosystem friction. | High friction when mixing JVM/Gradle, Python workers, and Node/pnpm workspaces. |
| **Client Handoff & Access Control** | Granular per-repo RBAC. Easy to hand off `suite-web` or `suite-android` cleanly. | Coarse by default; requires CODEOWNERS and specialized sparse-checkout setups. |
| **Atomic Cross-Layer Refactors** | Harder. Requires versioned contracts (OpenAPI, npm packages) and staged rollouts. | Easy. One PR can update a backend DTO and every TypeScript consumer simultaneously. |
| **Release Cadence** | Fully independent. API deploys 10x/day; Android releases biweekly. | Coupled unless release-please / changesets are configured per package. |
| **Contract Drift Risk** | High without automated OpenAPI codegen and contract tests. | Low for TypeScript apps; still exists for non-TS clients like Kotlin/Swift. |
| **Local Developer Onboarding** | Fast to clone and run one app; requires Docker Compose for full-stack testing. | Single `git clone`, but heavier IDE indexing and local disk footprint. |

### Recommended Repository Topology

A clean multi-repo suite separates runtimes by deployment target and optionally introduces a lightweight **contracts** repository (or publishes versioned OpenAPI artifacts directly from the API repo):

- `suite-api` — NestJS backend, Prisma/TypeORM migrations, BullMQ background workers, and OpenAPI schema emitter.
- `suite-web` — Public-facing React SPA/SSR client.
- `suite-admin` — Internal operations and RBAC-restricted React dashboard.
- `suite-android` — Native Kotlin/Jetpack Compose client with Room and WorkManager.
- `suite-desktop` — Electron shell + React renderer with IPC bridge and auto-updater.
- `suite-infra` — Docker Compose staging stacks, Terraform/Ansible, and cross-repo E2E Playwright suites.

The golden rule of a multi-repo architecture is simple: **code sharing happens through versioned artifacts and generated schemas, never through copy-pasted interfaces or git submodules.**

---

## 2. API Contract Governance & Schema Evolution

When `suite-api` and four client repositories evolve independently, payload drift is the single largest source of runtime bugs. A backend engineer renames `totalAmount` to `amountCents`, updates the API tests, and ships to production—while `suite-admin` crashes on `undefined.toFixed(2)` and `suite-android` silently deserializes `0` via a fallback default.

To eliminate contract drift, treat NestJS DTOs as the **single source of truth** and automate every downstream type and SDK artifact from the generated OpenAPI specification.

### DTOs as the Strict Runtime Boundary

In NestJS, enable a global `ValidationPipe` that strips unknown properties and rejects malformed payloads before they ever reach a service layer:

```typescript
// src/main.ts
import { ValidationPipe, VersioningType } from '@nestjs/common';
import { NestFactory } from '@nestjs/core';
import { AppModule } from './app.module';

async function bootstrap() {
  const app = await NestFactory.create(AppModule);

  app.setGlobalPrefix('api');
  app.enableVersioning({
    type: VersioningType.URI,
    defaultVersion: '1',
  });

  app.useGlobalPipes(
    new ValidationPipe({
      whitelist: true, // Strip properties not decorated in the DTO
      forbidNonWhitelisted: true, // Reject requests with unexpected fields
      transform: true, // Automatically cast primitives & instantiate DTO classes
      transformOptions: {
        enableImplicitConversion: false, // Require explicit @Type() decorators
      },
    }),
  );

  await app.listen(process.env.PORT ?? 3000);
}
bootstrap();
```

Notice `enableImplicitConversion: false`. Implicit conversion in `class-transformer` can silently coerce strings like `"false"` into boolean `true` because any non-empty string is truthy in JavaScript. Explicit `@Type(() => Number)` or `@Transform(...)` decorators prevent subtle type bugs across mobile and web clients.

Every endpoint must declare explicit request and response DTOs annotated with `@nestjs/swagger` decorators so the runtime validation rules and the OpenAPI schema cannot diverge:

```typescript
// src/orders/dto/create-order.dto.ts
import { ApiProperty, ApiPropertyOptional } from '@nestjs/swagger';
import { Type } from 'class-transformer';
import {
  ArrayMinSize,
  IsArray,
  IsEnum,
  IsInt,
  IsOptional,
  IsString,
  IsUUID,
  Min,
  ValidateNested,
} from 'class-validator';

export enum CurrencyCode {
  USD = 'USD',
  EUR = 'EUR',
  INR = 'INR',
}

export class OrderLineItemDto {
  @ApiProperty({ format: 'uuid', example: '8a3f2c10-4b2a-4e9d-9c1e-123456789abc' })
  @IsUUID()
  skuId!: string;

  @ApiProperty({ minimum: 1, example: 2 })
  @IsInt()
  @Min(1)
  quantity!: number;
}

export class CreateOrderDto {
  @ApiProperty({ enum: CurrencyCode, example: CurrencyCode.USD })
  @IsEnum(CurrencyCode)
  currency!: CurrencyCode;

  @ApiProperty({ type: [OrderLineItemDto] })
  @IsArray()
  @ArrayMinSize(1)
  @ValidateNested({ each: true })
  @Type(() => OrderLineItemDto)
  items!: OrderLineItemDto[];

  @ApiPropertyOptional({ maxLength: 240 })
  @IsOptional()
  @IsString()
  deliveryNotes?: string;
}
```

### Headless OpenAPI Emission in CI

Never rely on a developer manually copying JSON from `/api/docs-json` in a browser. Instead, add a dedicated CLI script in `suite-api` that boots the NestJS application context without opening a listening socket (and without requiring live database connections if modules are decoupled) to emit `openapi.json`:

```typescript
// scripts/generate-openapi.ts
import { writeFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { NestFactory } from '@nestjs/core';
import { DocumentBuilder, SwaggerModule } from '@nestjs/swagger';
import { AppModule } from '../src/app.module';

async function generate() {
  const app = await NestFactory.create(AppModule, { logger: false });
  app.setGlobalPrefix('api');

  const config = new DocumentBuilder()
    .setTitle('Product Suite Core API')
    .setVersion('1.2.0')
    .addBearerAuth()
    .build();

  const document = SwaggerModule.createDocument(app, config);
  const outPath = resolve(process.cwd(), 'dist/openapi.json');
  writeFileSync(outPath, JSON.stringify(document, null, 2), 'utf-8');
  await app.close();
}

generate().catch((err) => {
  console.error('Failed to generate OpenAPI spec:', err);
  process.exit(1);
});
```

In CI, `suite-api` runs `openapi-diff` against the `main` branch's previous `openapi.json`. If a PR introduces a breaking change on `/api/v1/*` (such as removing a required response field, narrowing an enum, or adding a new required request property), the CI check fails immediately unless the change is placed under `/api/v2/*`.

### Client SDK and Type Generation

Once `openapi.json` is published as a versioned GitHub Release asset or npm package (`@suite/openapi-spec`), each client consumes it using idiomatic tooling:

- **React Web & Admin (`suite-web`, `suite-admin`)**: Use `openapi-typescript` to generate zero-runtime-overhead TypeScript definitions, paired with `openapi-fetch` for type-checked `GET`/`POST` calls:
  ```bash
  npx openapi-typescript https://artifacts.example.com/openapi/v1.2.0.json -o src/api/schema.d.ts
  ```
- **Electron (`suite-desktop`)**: Share the same `schema.d.ts` in the main process API client, and expose strictly typed DTOs across the `contextBridge` IPC boundary.
- **Android (`suite-android`)**: Use `openapi-generator-cli` with the `kotlin` + `jvm-retrofit2` + `kotlinx_serialization` generator inside a Gradle task so Kotlin `data class` models and Retrofit interfaces stay 1:1 with the NestJS DTOs:
  ```kotlin
  // Generated or verified against OpenAPI schema
  @Serializable
  data class CreateOrderRequest(
      val currency: CurrencyCode,
      val items: List<OrderLineItemDto>,
      val deliveryNotes: String? = null
  )
  ```

### Backwards Compatibility and URI Versioning (`/v1` vs `/v2`)

Mobile and desktop clients cannot be force-upgraded instantaneously. Even with aggressive auto-update policies, older Android APKs and Electron binaries will hit your API for weeks or months after a new release.

Follow strict **additive-only evolution** within a major version:
- **Safe in `/v1`**: Adding optional request fields, adding new nullable or non-null response fields (provided clients ignore unknown JSON keys—configure `ignoreUnknownKeys = true` in `kotlinx.serialization`), and adding new endpoints.
- **Requires `/v2`**: Renaming or removing fields, changing field types (e.g., `string` to `number`), changing enum semantics, or altering pagination envelopes.

When `/v1` endpoints are superseded by `/v2`, attach standardized **RFC 8594** `Deprecation` and `Sunset` headers via a NestJS interceptor so clients and monitoring dashboards know when an endpoint is scheduled for removal:

```typescript
// src/common/interceptors/deprecation.interceptor.ts
import {
  CallHandler,
  ExecutionContext,
  Injectable,
  NestInterceptor,
  SetMetadata,
} from '@nestjs/common';
import { Reflector } from '@nestjs/core';
import { Observable } from 'rxjs';
import { Response } from 'express';

export const DEPRECATION_META = 'endpoint_deprecation';

export interface DeprecationOptions {
  sunsetDate: string; // HTTP-date, e.g., 'Wed, 01 Oct 2026 00:00:00 GMT'
  successorPath: string;
}

export const DeprecatedEndpoint = (options: DeprecationOptions) =>
  SetMetadata(DEPRECATION_META, options);

@Injectable()
export class DeprecationInterceptor implements NestInterceptor {
  constructor(private readonly reflector: Reflector) {}

  intercept(context: ExecutionContext, next: CallHandler): Observable<unknown> {
    const meta = this.reflector.getAllAndOverride<DeprecationOptions>(
      DEPRECATION_META,
      [context.getHandler(), context.getClass()],
    );

    if (meta) {
      const res = context.switchToHttp().getResponse<Response>();
      res.setHeader('Deprecation', 'true');
      res.setHeader('Sunset', meta.sunsetDate);
      res.setHeader('Link', `<${meta.successorPath}>; rel="successor-version"`);
    }

    return next.handle();
  }
}
```

Android and Electron clients can inspect the `Sunset` header in their HTTP interceptor: if the current date is within 14 days of `Sunset`, the app surfaces a non-intrusive "Update required soon" banner before hard cutover occurs.

---

## 3. Unified Error Envelopes & Observability

By default, NestJS produces inconsistent error shapes. A standard `NotFoundException` returns `{ statusCode: 404, message: "Not found", error: "Not Found" }`, whereas `ValidationPipe` returns `message` as an *array of strings*, and an unhandled database constraint error might leak an HTML 500 or raw driver stack trace.

When four different clients must parse errors reliably—mapping field errors to React Hook Form inputs, showing localized snackbars in Kotlin, or logging IPC failures in Electron—every API response error must conform to a **single, deterministic envelope**.

### The Canonical Error Envelope

Define a strict JSON contract for all non-2xx responses:

```json
{
  "statusCode": 422,
  "errorCode": "VALIDATION_FAILED",
  "message": "One or more request fields failed validation.",
  "details": [
    { "field": "items[0].quantity", "constraint": "min", "message": "quantity must not be less than 1" }
  ],
  "correlationId": "req_01J9X7K2M8N4P6Q8R0T2V4W6",
  "timestamp": "2026-04-12T14:22:09.412Z",
  "path": "/api/v1/orders"
}
```

Key properties of this design:
- `errorCode` is a stable, machine-readable string enum (`AUTH_TOKEN_EXPIRED`, `RESOURCE_NOT_FOUND`, `QUOTA_EXCEEDED`, `CONFLICT_DUPLICATE_KEY`) that clients switch on—never parse human-readable `message` strings in client code.
- `details` is always an array (empty `[]` if not a field-level validation error) so Android/Kotlin deserializers never crash on polymorphic JSON types.
- `correlationId` ties the user-facing error dialog directly to backend distributed traces and structured logs.

### Correlation IDs with `AsyncLocalStorage`

To ensure every log line emitted during a request automatically includes the `correlationId` without passing `req` into every service method, use Node's built-in `AsyncLocalStorage` combined with Express/NestJS middleware:

```typescript
// src/common/context/request-context.ts
import { AsyncLocalStorage } from 'node:async_hooks';

export interface RequestContextStore {
  correlationId: string;
  userId?: string;
  clientPlatform?: string;
}

export const requestContext = new AsyncLocalStorage<RequestContextStore>();

export function getCorrelationId(): string | undefined {
  return requestContext.getStore()?.correlationId;
}
```

```typescript
// src/common/middleware/correlation-id.middleware.ts
import { Injectable, NestMiddleware } from '@nestjs/common';
import { randomUUID } from 'node:crypto';
import { NextFunction, Request, Response } from 'express';
import { requestContext } from '../context/request-context';

@Injectable()
export class CorrelationIdMiddleware implements NestMiddleware {
  use(req: Request, res: Response, next: NextFunction) {
    const incomingId = req.header('x-request-id');
    const correlationId = incomingId && incomingId.length <= 64 ? incomingId : `req_${randomUUID()}`;
    const clientPlatform = req.header('x-client-platform') ?? 'unknown';

    res.setHeader('X-Request-Id', correlationId);

    requestContext.run({ correlationId, clientPlatform }, () => {
      next();
    });
  }
}
```

Your Pino or Winston logger mixin simply reads `getCorrelationId()` on every log call, automatically indexing logs by `correlationId`, `clientPlatform` (`web`, `admin`, `android`, `electron`), and `userId`.

### Global Exception Filter in NestJS

Implement a catch-all `@Catch()` filter in NestJS that normalizes `HttpException`, `ValidationPipe` errors, database unique-constraint errors, and unexpected `Error` instances into the canonical envelope:

```typescript
// src/common/filters/global-exception.filter.ts
import {
  ArgumentsHost,
  Catch,
  ExceptionFilter,
  HttpException,
  HttpStatus,
  Logger,
} from '@nestjs/common';
import { Request, Response } from 'express';
import { getCorrelationId } from '../context/request-context';

export interface FieldErrorDetail {
  field: string;
  message: string;
}

export interface ApiErrorEnvelope {
  statusCode: number;
  errorCode: string;
  message: string;
  details: FieldErrorDetail[];
  correlationId: string;
  timestamp: string;
  path: string;
}

@Catch()
export class GlobalExceptionFilter implements ExceptionFilter {
  private readonly logger = new Logger(GlobalExceptionFilter.name);

  catch(exception: unknown, host: ArgumentsHost): void {
    const ctx = host.switchToHttp();
    const res = ctx.getResponse<Response>();
    const req = ctx.getRequest<Request>();
    const correlationId = getCorrelationId() ?? 'unknown';

    let statusCode = HttpStatus.INTERNAL_SERVER_ERROR;
    let errorCode = 'INTERNAL_SERVER_ERROR';
    let message = 'An unexpected error occurred.';
    let details: FieldErrorDetail[] = [];

    if (exception instanceof HttpException) {
      statusCode = exception.getStatus();
      const responseBody = exception.getResponse();

      if (typeof responseBody === 'string') {
        message = responseBody;
        errorCode = this.mapStatusToErrorCode(statusCode);
      } else if (typeof responseBody === 'object' && responseBody !== null) {
        const body = responseBody as Record<string, unknown>;
        errorCode =
          typeof body.errorCode === 'string'
            ? body.errorCode
            : this.mapStatusToErrorCode(statusCode);

        if (Array.isArray(body.message)) {
          errorCode = 'VALIDATION_FAILED';
          message = 'Request validation failed.';
          details = body.message.map((msg) => ({
            field: this.extractFieldName(String(msg)),
            message: String(msg),
          }));
        } else {
          message = typeof body.message === 'string' ? body.message : exception.message;
        }
      }
    } else if (this.isUniqueConstraintError(exception)) {
      statusCode = HttpStatus.CONFLICT;
      errorCode = 'RESOURCE_CONFLICT';
      message = 'A record with the provided unique identifier already exists.';
    } else {
      // Log full stack trace internally, never expose it to clients
      this.logger.error(
        `Unhandled exception [${correlationId}] on ${req.method} ${req.url}`,
        exception instanceof Error ? exception.stack : String(exception),
      );
    }

    const envelope: ApiErrorEnvelope = {
      statusCode,
      errorCode,
      message,
      details,
      correlationId,
      timestamp: new Date().toISOString(),
      path: req.url,
    };

    res.status(statusCode).json(envelope);
  }

  private mapStatusToErrorCode(status: number): string {
    switch (status) {
      case HttpStatus.BAD_REQUEST:
        return 'BAD_REQUEST';
      case HttpStatus.UNAUTHORIZED:
        return 'AUTH_UNAUTHORIZED';
      case HttpStatus.FORBIDDEN:
        return 'AUTH_FORBIDDEN';
      case HttpStatus.NOT_FOUND:
        return 'RESOURCE_NOT_FOUND';
      case HttpStatus.CONFLICT:
        return 'RESOURCE_CONFLICT';
      case HttpStatus.TOO_MANY_REQUESTS:
        return 'RATE_LIMIT_EXCEEDED';
      default:
        return `HTTP_${status}`;
    }
  }

  private extractFieldName(message: string): string {
    const firstToken = message.split(' ')[0];
    return firstToken || 'request';
  }

  private isUniqueConstraintError(err: unknown): boolean {
    if (typeof err !== 'object' || err === null) return false;
    const code = (err as Record<string, unknown>).code;
    return code === 'P2002' || code === '23505' || code === 11000;
  }
}
```

### Handling Network & Offline Errors Across Clients

An API error envelope only covers requests that *reach* the NestJS server. Across web, mobile, and desktop, clients must cleanly distinguish **network/transport failures** (offline, DNS failure, TLS mismatch, timeout) from **server 4xx/5xx envelopes**:

- **React Web & Admin**: Wrap `fetch` or Axios in a typed `AppError` union (`NetworkError | ApiError`). When `!navigator.onLine` or `TypeError: Failed to fetch` occurs, show a non-destructive offline banner rather than crashing an ErrorBoundary. For `422 VALIDATION_FAILED`, iterate `error.details` and call `form.setError(detail.field, { message: detail.message })`.
- **Android (Kotlin)**: Model repository responses with a sealed `NetworkResult<T>` rather than throwing exceptions across coroutines:
  ```kotlin
  sealed interface NetworkResult<out T> {
      data class Success<T>(val data: T) : NetworkResult<T>
      data class ApiFailure(val envelope: ApiErrorEnvelope) : NetworkResult<Nothing>
      data class TransportFailure(val isOffline: Boolean, val cause: Throwable) : NetworkResult<Nothing>
  }
  ```
  Catch `IOException` (`UnknownHostException`, `SocketTimeoutException`) into `TransportFailure`, and parse non-2xx `ResponseBody` JSON into `ApiFailure`. Always display `envelope.correlationId` in a subtle "Copy Support ID" action on fatal error screens.
- **Electron Desktop**: Network requests executed in the main process must serialize errors into plain JSON objects before returning across `ipcMain.handle`. Never throw raw Node `Error` objects across `contextBridge`—Electron strips custom properties and can expose internal file paths in stack traces.

---

## 4. Cross-Platform Authentication & Session Boundaries

One of the most common security mistakes in multi-client suites is forcing a single authentication mechanism onto every platform. Browser SPAs and native mobile/desktop apps operate under fundamentally different threat models.

In a browser (`suite-web` and `suite-admin`), JavaScript shares the execution environment with third-party scripts, analytics tags, and browser extensions, making **XSS** the primary threat to stored tokens. In contrast, Android and Electron apps do not execute arbitrary third-party web scripts in their native storage layers, but they must survive app restarts for weeks without forcing users to re-enter passwords.

### Platform Session Matrix

| Client | Access Token Storage | Refresh Token Storage | CSRF Protection | CORS / Origin Policy |
| :--- | :--- | :--- | :--- | :--- |
| **Public Web (`suite-web`)** | In-memory JS variable (React state/closure) | `HttpOnly; Secure; SameSite=Lax` cookie scoped to `/api/v1/auth` | `X-CSRF-Token` double-submit or custom header + `SameSite` | Strict allowlist: `https://app.example.com` |
| **Admin (`suite-admin`)** | In-memory JS variable | `HttpOnly; Secure; SameSite=Strict` cookie scoped to `/api/v1/auth` | Strict `SameSite=Strict` + `X-CSRF-Token` + IP/VPN or MFA | Strict allowlist: `https://admin.example.com` |
| **Android (`suite-android`)** | In-memory `TokenProvider` | `EncryptedSharedPreferences` backed by Android Keystore (`AES256_GCM`) | Not applicable (no ambient browser cookies) | Not applicable (native OkHttp client) |
| **Electron (`suite-desktop`)** | Main process memory (never exposed to Renderer) | OS Keychain / DPAPI / libsecret via Electron `safeStorage` | Not applicable when requests proxy through Main process | Renderer locked to `app://` or `file://` with `nodeIntegration: false` |

### Web & Admin: Short-Lived JWTs + `HttpOnly` Refresh Cookies

For `suite-web` and `suite-admin`, access tokens should have a short TTL (5–15 minutes) and live **only in memory**. Never write JWTs to `localStorage` or `sessionStorage`, where a single XSS payload can exfiltrate them.

When the access token expires (or on initial page load), the browser calls `POST /api/v1/auth/refresh` with `credentials: 'include'`. Because the refresh token lives in an `HttpOnly` cookie, JavaScript never reads it. To prevent Cross-Site Request Forgery (CSRF) on cookie-authenticated endpoints (`/auth/refresh`, `/auth/logout`), require a custom header (e.g., `X-Requested-With: suite-web`) or validate a cryptographic double-submit CSRF token alongside `SameSite=Lax` (or `SameSite=Strict` for Admin).

Configure NestJS CORS strictly per environment—never use `origin: '*'` when `credentials: true`:

```typescript
// src/main.ts (CORS configuration)
const allowedOrigins = (process.env.CORS_ORIGINS ?? '')
  .split(',')
  .map((o) => o.trim())
  .filter(Boolean);

app.enableCors({
  origin: (origin, callback) => {
    // Allow non-browser clients (Android, Electron main process, curl) with no Origin header
    if (!origin || allowedOrigins.includes(origin)) {
      callback(null, true);
    } else {
      callback(new Error(`Origin ${origin} not allowed by CORS policy`));
    }
  },
  credentials: true,
  methods: ['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS'],
  allowedHeaders: ['Content-Type', 'Authorization', 'X-Request-Id', 'X-Client-Platform', 'X-CSRF-Token'],
});
```

### Android & Electron: Hardware-Backed & OS-Encrypted Token Storage

Native mobile and desktop clients cannot rely on browser cookies reliably across app restarts. Instead, they authenticate via `Authorization: Bearer <access_token>` and send the refresh token in the JSON request body to `POST /api/v1/auth/token/refresh`.

On **Android**, store the refresh token using Jetpack Security's `EncryptedSharedPreferences` backed by the hardware Keystore:

```kotlin
// app/src/main/java/com/suite/auth/SecureTokenStore.kt
class SecureTokenStore(context: Context) {
    private val masterKey = MasterKey.Builder(context)
        .setKeyScheme(MasterKey.KeyScheme.AES256_GCM)
        .build()

    private val prefs = EncryptedSharedPreferences.create(
        context,
        "suite_auth_prefs",
        masterKey,
        EncryptedSharedPreferences.PrefKeyEncryptionScheme.AES256_SIV,
        EncryptedSharedPreferences.PrefValueEncryptionScheme.AES256_GCM
    )

    fun saveRefreshToken(token: String) {
        prefs.edit().putString("refresh_token", token).apply()
    }

    fun getRefreshToken(): String? = prefs.getString("refresh_token", null)

    fun clear() {
        prefs.edit().clear().apply()
    }
}
```

On **Electron**, never store refresh tokens in the renderer's `localStorage` or plaintext JSON files in `app.getPath('userData')`. Use Electron's `safeStorage` API inside the main process, which delegates encryption to macOS Keychain, Windows DPAPI, or Linux Secret Service:

```typescript
// electron/main/auth-store.ts
import { app, safeStorage } from 'electron';
import { existsSync, readFileSync, writeFileSync, unlinkSync } from 'node:fs';
import { join } from 'node:path';

const TOKEN_FILE = join(app.getPath('userData'), 'session.enc');

export function saveRefreshToken(token: string): void {
  if (!safeStorage.isEncryptionAvailable()) {
    throw new Error('OS-level credential encryption is unavailable.');
  }
  const encrypted = safeStorage.encryptString(token);
  writeFileSync(TOKEN_FILE, encrypted);
}

export function loadRefreshToken(): string | null {
  if (!existsSync(TOKEN_FILE) || !safeStorage.isEncryptionAvailable()) {
    return null;
  }
  const encrypted = readFileSync(TOKEN_FILE);
  return safeStorage.decryptString(encrypted);
}

export function clearRefreshToken(): void {
  if (existsSync(TOKEN_FILE)) unlinkSync(TOKEN_FILE);
}
```

### Refresh Token Rotation, Reuse Detection, and Device Revocation

Long-lived refresh tokens without rotation are a major liability if a device is lost or compromised. Implement **refresh token rotation with family tracking**:

1. Every login creates a `DeviceSession` row in PostgreSQL/Redis with `id`, `userId`, `familyId`, `tokenHash` (SHA-256 of the opaque refresh token), `platform`, `deviceName`, `lastActiveAt`, and `revokedAt`.
2. When a client sends `refreshToken` to `/auth/refresh`:
   - Look up `tokenHash`.
   - If the token is already marked `usedAt != null` (meaning it was previously rotated), **assume token theft**: immediately revoke the entire `familyId` (`revokedAt = now()`), forcing both the attacker and the legitimate device to re-authenticate.
   - Otherwise, mark the old token `usedAt = now()`, issue a new refresh token in the same `familyId`, and return a fresh short-lived JWT access token.
3. Because `suite-admin` displays active `DeviceSession` records per user, an admin or user can click "Revoke Device" on a stolen laptop or Android phone. The next refresh attempt—or any WebSocket reconnect—is immediately rejected.

### RBAC Guards in NestJS

Enforce role boundaries declaratively on controllers using a custom `@Roles()` decorator and `RolesGuard` that runs after `JwtAuthGuard`:

```typescript
// src/auth/guards/roles.guard.ts
import { CanActivate, ExecutionContext, ForbiddenException, Injectable, SetMetadata } from '@nestjs/common';
import { Reflector } from '@nestjs/core';

export enum UserRole {
  CUSTOMER = 'CUSTOMER',
  SUPPORT = 'SUPPORT',
  ADMIN = 'ADMIN',
}

export const ROLES_KEY = 'roles';
export const Roles = (...roles: UserRole[]) => SetMetadata(ROLES_KEY, roles);

@Injectable()
export class RolesGuard implements CanActivate {
  constructor(private readonly reflector: Reflector) {}

  canActivate(context: ExecutionContext): boolean {
    const requiredRoles = this.reflector.getAllAndOverride<UserRole[]>(ROLES_KEY, [
      context.getHandler(),
      context.getClass(),
    ]);

    if (!requiredRoles || requiredRoles.length === 0) {
      return true;
    }

    const { user } = context.switchToHttp().getRequest<{ user?: { role: UserRole } }>();
    if (!user || !requiredRoles.includes(user.role)) {
      throw new ForbiddenException({
        errorCode: 'INSUFFICIENT_ROLE',
        message: 'You do not have permission to perform this action.',
      });
    }

    return true;
  }
}
```

Additionally, for sensitive admin routes, enforce **audience (`aud`) or client-platform checks** so a token minted for `suite-web` cannot accidentally access internal `suite-admin` endpoints even if an admin logs into the public web app.

---

## 5. File Uploads, Media Pipelines, and Presigned URLs

A classic scalability trap in multi-client suites is proxying binary uploads (receipts, PDFs, high-resolution photos, video clips) through `suite-api` via `multipart/form-data`. When 50 Android and Electron clients upload 80 MB files simultaneously over slow cellular connections, Node.js workers hold open sockets, exhaust reverse-proxy timeouts (`504 Gateway Timeout`), and burn memory buffering streams before forwarding them to S3 or Cloudflare R2.

The production pattern is **direct-to-object-storage uploads using short-lived presigned URLs**, coordinated by a three-step state machine in NestJS.

### The Three-Step Upload State Machine

1. **Intent & Presign (`POST /api/v1/media/presign`)**: The client sends metadata only (`filename`, `mimeType`, `sizeBytes`, `sha256Checksum`). NestJS validates the user's storage quota, checks the MIME allowlist (`image/jpeg`, `image/png`, `application/pdf`, `video/mp4`), creates a `MediaAsset` row in `PENDING` status, and signs a 5-minute `PutObjectCommand` URL with `ContentLength` and `ContentType` conditions locked into the signature.
2. **Direct Binary Upload**: The client executes an HTTP `PUT` directly to S3 / Cloudflare R2 / MinIO. Zero bytes touch `suite-api`.
3. **Confirmation & Async Processing (`POST /api/v1/media/:assetId/confirm`)**: The client notifies `suite-api` that the upload completed. NestJS performs a `HeadObjectCommand` against S3 to verify the object actually exists and matches the declared `sizeBytes`, transitions the record to `PROCESSING`, and enqueues a BullMQ job.

```typescript
// src/media/media.service.ts
import { BadRequestException, Injectable, NotFoundException } from '@nestjs/common';
import { HeadObjectCommand, PutObjectCommand, S3Client } from '@aws-sdk/client-s3';
import { getSignedUrl } from '@aws-sdk/s3-request-presigner';
import { InjectQueue } from '@nestjs/bullmq';
import { Queue } from 'bullmq';
import { randomUUID } from 'node:crypto';

const ALLOWED_MIME_TYPES = new Set(['image/jpeg', 'image/png', 'image/webp', 'application/pdf']);
const MAX_UPLOAD_BYTES = 50 * 1024 * 1024; // 50 MB

@Injectable()
export class MediaService {
  constructor(
    private readonly s3: S3Client,
    private readonly prisma: PrismaService,
    @InjectQueue('media-processing') private readonly mediaQueue: Queue,
  ) {}

  async createPresignedUpload(userId: string, dto: CreatePresignDto) {
    if (!ALLOWED_MIME_TYPES.has(dto.mimeType)) {
      throw new BadRequestException({ errorCode: 'UNSUPPORTED_MEDIA_TYPE', message: 'MIME type not allowed.' });
    }
    if (dto.sizeBytes > MAX_UPLOAD_BYTES) {
      throw new BadRequestException({ errorCode: 'FILE_TOO_LARGE', message: 'Exceeds 50 MB limit.' });
    }

    const assetId = randomUUID();
    const objectKey = `uploads/${userId}/${assetId}`;

    await this.prisma.mediaAsset.create({
      data: {
        id: assetId,
        ownerId: userId,
        objectKey,
        mimeType: dto.mimeType,
        expectedSizeBytes: dto.sizeBytes,
        status: 'PENDING',
      },
    });

    const command = new PutObjectCommand({
      Bucket: process.env.MEDIA_BUCKET!,
      Key: objectKey,
      ContentType: dto.mimeType,
      ContentLength: dto.sizeBytes,
    });

    const uploadUrl = await getSignedUrl(this.s3, command, { expiresIn: 300 });
    return { assetId, uploadUrl, expiresInSeconds: 300 };
  }

  async confirmUpload(userId: string, assetId: string) {
    const asset = await this.prisma.mediaAsset.findFirst({
      where: { id: assetId, ownerId: userId },
    });
    if (!asset) throw new NotFoundException({ errorCode: 'ASSET_NOT_FOUND' });

    const head = await this.s3.send(
      new HeadObjectCommand({ Bucket: process.env.MEDIA_BUCKET!, Key: asset.objectKey }),
    );

    if (head.ContentLength !== asset.expectedSizeBytes) {
      throw new BadRequestException({
        errorCode: 'UPLOAD_SIZE_MISMATCH',
        message: 'Uploaded object size does not match declared intent.',
      });
    }

    await this.prisma.mediaAsset.update({
      where: { id: assetId },
      data: { status: 'PROCESSING' },
    });

    await this.mediaQueue.add('process-asset', { assetId, objectKey: asset.objectKey, mimeType: asset.mimeType });
    return { assetId, status: 'PROCESSING' };
  }
}
```

### Client-Specific Upload Mechanics

Each client runtime has unique constraints when executing the direct `PUT`:

- **React Web & Admin**: Configure bucket CORS rules to allow `PUT` from `https://app.example.com` and `https://admin.example.com` with `Content-Type` in `AllowedHeaders`. Because the Fetch API still lacks universal upload progress events, use `XMLHttpRequest` wrapped in a Promise with `xhr.upload.onprogress` and `AbortSignal` support so users can cancel large uploads cleanly.
- **Android (Kotlin)**: Never call `readBytes()` on a `ContentResolver` `InputStream`—loading a 45 MB photo or video into a `ByteArray` will trigger an `OutOfMemoryError` on mid-range devices. Instead, stream directly from `ContentResolver` inside an OkHttp `RequestBody` scheduled via `WorkManager`:
  ```kotlin
  class ContentUriRequestBody(
      private val contentResolver: ContentResolver,
      private val uri: Uri,
      private val contentType: MediaType?,
      private val contentLength: Long
  ) : RequestBody() {
      override fun contentType(): MediaType? = contentType
      override fun contentLength(): Long = contentLength

      override fun writeTo(sink: BufferedSink) {
          contentResolver.openInputStream(uri)?.use { input ->
              sink.writeAll(input.source())
          } ?: throw IOException("Unable to open input stream for $uri")
      }
  }
  ```
- **Electron Desktop**: Perform the `PUT` upload from the **main process** (or a Node worker thread) using `fs.createReadStream(filePath)` rather than passing a `File` buffer over IPC. Emit throttled progress events (`upload:progress`) back to the renderer every 100 ms so the UI remains responsive at 60 fps.

### Post-Upload Media Pipeline

The BullMQ worker in `suite-api` handles everything that should never run synchronously on an API request thread:
1. **Malware scanning**: Stream the object through ClamAV before marking it `READY`.
2. **EXIF stripping & transcoding**: Use `sharp` to strip GPS/camera EXIF metadata (a critical privacy requirement for user-uploaded photos), generate responsive WebP thumbnails (`320w`, `1024w`), and store derivatives under a separate `/public/` prefix served through CloudFront or Cloudflare CDN with `Cache-Control: public, max-age=31536000, immutable`.
3. **Orphan cleanup**: A nightly cron job deletes `PENDING` `MediaAsset` rows older than 24 hours along with any incomplete multipart parts in S3.

---

## 6. Real-Time Sync & Offline Resilience

Modern product suites rarely feel responsive if users must manually refresh pages to see updates made by teammates on another platform. An admin approving an order in `suite-admin` should update the status in `suite-web` and `suite-android` within milliseconds. Conversely, a field technician on `suite-android` or an accountant on `suite-desktop` must be able to continue working seamlessly when Wi-Fi drops.

### Horizontally Scaled WebSockets in NestJS

When `suite-api` runs behind a load balancer with multiple Docker replicas, an in-memory Socket.IO gateway will fail: Client A connected to Pod 1 will never receive events emitted by Pod 2. Solve this by attaching `@socket.io/redis-adapter` and authenticating every WebSocket handshake with the same JWT verification logic used by HTTP guards:

```typescript
// src/realtime/events.gateway.ts
import {
  OnGatewayConnection,
  WebSocketGateway,
  WebSocketServer,
} from '@nestjs/websockets';
import { Server, Socket } from 'socket.io';
import { JwtService } from '@nestjs/jwt';

@WebSocketGateway({
  namespace: '/realtime',
  cors: { origin: process.env.CORS_ORIGINS?.split(',') ?? [], credentials: true },
})
export class EventsGateway implements OnGatewayConnection {
  @WebSocketServer()
  server!: Server;

  constructor(private readonly jwtService: JwtService) {}

  async handleConnection(client: Socket) {
    try {
      const token =
        (client.handshake.auth?.token as string | undefined) ??
        client.handshake.headers.authorization?.replace('Bearer ', '');

      if (!token) {
        client.disconnect(true);
        return;
      }

      const payload = await this.jwtService.verifyAsync<{ sub: string; orgId: string }>(token);
      client.data.userId = payload.sub;
      client.data.orgId = payload.orgId;

      // Join tenant-scoped and user-scoped rooms
      await client.join(`org:${payload.orgId}`);
      await client.join(`user:${payload.sub}`);
    } catch {
      client.disconnect(true);
    }
  }

  emitOrderUpdated(orgId: string, orderId: string, status: string) {
    this.server.to(`org:${orgId}`).emit('order.updated', { orderId, status, occurredAt: Date.now() });
  }
}
```

Notice the thin event payload (`{ orderId, status, occurredAt }`) rather than broadcasting full, sensitive database rows over WebSockets. Clients treat WebSocket messages as **invalidation signals** (or lightweight state patches) and re-fetch authoritative data over HTTPS when needed, ensuring RBAC field filtering is never bypassed.

### Optimistic UI & Cache Reconciliation in React

In `suite-web` and `suite-admin`, pair **TanStack Query** with the WebSocket listener. When a user mutates a record, update the local cache optimistically in `onMutate`, roll back if the API returns an error, and let `onSettled` or incoming WebSocket events reconcile the final state:

```typescript
// src/hooks/useUpdateOrderStatus.ts
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { apiClient } from '../api/client';

export function useUpdateOrderStatus(orderId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: (status: string) =>
      apiClient.PATCH('/api/v1/orders/{id}/status', {
        params: { path: { id: orderId } },
        body: { status },
      }),
    onMutate: async (newStatus) => {
      await queryClient.cancelQueries({ queryKey: ['order', orderId] });
      const previous = queryClient.getQueryData(['order', orderId]);

      queryClient.setQueryData(['order', orderId], (old: Record<string, unknown> | undefined) =>
        old ? { ...old, status: newStatus } : old,
      );

      return { previous };
    },
    onError: (_err, _newStatus, context) => {
      if (context?.previous) {
        queryClient.setQueryData(['order', orderId], context.previous);
      }
    },
    onSettled: () => {
      queryClient.invalidateQueries({ queryKey: ['order', orderId] });
    },
  });
}
```

### Android Offline-First: Room + WorkManager + Idempotency Keys

On Android, treat the local **Room** SQLite database as the single source of truth for the UI (`Flow<List<OrderEntity>>`). Network responses write into Room; Jetpack Compose observes Room.

When the user performs a mutation while offline:
1. Write the change locally to Room with `syncState = PENDING_SYNC` and generate a client-side UUID (`idempotencyKey`).
2. Enqueue a `OneTimeWorkRequest` in **WorkManager** with `NetworkType.CONNECTED` and exponential backoff (`BackoffPolicy.EXPONENTIAL`).
3. When connectivity returns, `SyncWorker` sends the mutation with an `Idempotency-Key: <uuid>` header.

On `suite-api`, an `IdempotencyInterceptor` checks Redis for `idem:<userId>:<key>`. If the request was already processed (for example, the mobile client timed out waiting for the response on a flaky 3G connection and retried), NestJS returns the cached original response without creating a duplicate order or charging a card twice.

### Electron IPC Boundaries & Auto-Updates

In `suite-desktop`, offline resilience and security converge at the **IPC boundary**. Never enable `nodeIntegration: true` or expose raw `ipcRenderer` to React. Instead, expose a narrow, typed API via `contextBridge` in `preload.ts`:

```typescript
// electron/preload.ts
import { contextBridge, ipcRenderer } from 'electron';

export const desktopBridge = {
  orders: {
    listOffline: () => ipcRenderer.invoke('orders:list-offline'),
    queueMutation: (payload: CreateOrderInput) => ipcRenderer.invoke('orders:queue-mutation', payload),
  },
  updates: {
    onUpdateReady: (cb: (version: string) => void) => {
      const listener = (_event: unknown, version: string) => cb(version);
      ipcRenderer.on('updater:ready', listener);
      return () => ipcRenderer.removeListener('updater:ready', listener);
    },
    installAndRestart: () => ipcRenderer.invoke('updater:install'),
  },
};

contextBridge.exposeInMainWorld('desktopApi', desktopBridge);
```

Inside the main process, `better-sqlite3` persists offline mutations in an embedded SQLite outbox, while `electron-updater` checks a S3/GitHub Releases feed for differential block-map updates. Always send `X-Client-Version: 2.4.1` on every Electron and Android HTTP request: if a critical security or schema incompatibility arises, `suite-api` can return `426 Upgrade Required` (`errorCode: CLIENT_UPDATE_REQUIRED`) to trigger an immediate update prompt.

---

## 7. End-to-End Testing, Staging Environments, and Zero-Downtime Deployments with Docker

In a multi-repo suite, unit tests inside each repository can all pass while the integrated system is broken in production. You need automated verification across the seams and a deployment pipeline that never drops in-flight mobile or web requests.

### Cross-Repo Contract & E2E Testing Strategy

Structure testing in three concentric rings:

1. **API Integration Tests (`suite-api`)**: Use `@nestjs/testing` + `supertest` backed by **Testcontainers** (`PostgreSQL` and `Redis` containers spun up automatically in Jest/Vitest). Never mock SQL queries or Prisma in integration tests—real constraint violations and transaction isolation bugs only surface against a real database engine.
2. **Cross-Repo Contract Verification**: Whenever `suite-api` merges to `main`, its GitHub Actions workflow emits `openapi.json`, publishes a pre-release schema artifact, and dispatches a `repository_dispatch` webhook to `suite-web`, `suite-admin`, and `suite-desktop`. Each client runs a lightweight CI job that regenerates TypeScript types and runs `tsc --noEmit` to catch breaking assumptions before a human ever opens a PR.
3. **Full-Stack E2E (`suite-infra`)**: A dedicated nightly and pre-release Playwright suite boots `suite-api`, `suite-web`, and `suite-admin` together via Docker Compose against a seeded deterministic database, verifying critical multi-app flows (e.g., customer places order in `suite-web` -> admin approves in `suite-admin` -> WebSocket updates customer status).

### Production-Grade Multi-Stage Dockerfile for NestJS

Build lean, non-root containers using multi-stage builds and `dumb-init` so `SIGTERM` signals propagate cleanly to the Node.js process (PID 1 in a container does not handle `SIGTERM` by default without an init shim or explicit handlers):

```dockerfile
# Dockerfile (suite-api)
FROM node:22-alpine AS builder
WORKDIR /app
COPY package.json pnpm-lock.yaml ./
RUN corepack enable && pnpm install --frozen-lockfile
COPY . .
RUN pnpm prisma generate && pnpm build

FROM node:22-alpine AS runner
RUN apk add --no-cache dumb-init
WORKDIR /app
ENV NODE_ENV=production

# Run as unprivileged user
RUN addgroup -S appgroup && adduser -S appuser -G appgroup

COPY --from=builder --chown=appuser:appgroup /app/package.json /app/pnpm-lock.yaml ./
COPY --from=builder --chown=appuser:appgroup /app/node_modules ./node_modules
COPY --from=builder --chown=appuser:appgroup /app/dist ./dist
COPY --from=builder --chown=appuser:appgroup /app/prisma ./prisma

USER appuser
EXPOSE 3000

HEALTHCHECK --interval=15s --timeout=3s --start-period=20s --retries=3 \
  CMD wget -qO- http://127.0.0.1:3000/api/health/live || exit 1

ENTRYPOINT ["dumb-init", "--"]
CMD ["node", "dist/main.js"]
```

### Health Probes & Graceful Shutdown

Separate **liveness** (`/api/health/live` — is the Node event loop responsive?) from **readiness** (`/api/health/ready` — can this pod reach PostgreSQL and Redis?). If PostgreSQL blips for 2 seconds, failing the *readiness* probe removes the pod from the load balancer without Docker/Kubernetes killing and restarting the container unnecessarily.

Enable NestJS shutdown hooks so rolling deployments drain active HTTP requests and close database pools cleanly:

```typescript
// src/main.ts
app.enableShutdownHooks();
```

### Expand-and-Contract Database Migrations

The #1 cause of downtime during multi-repo deployments is coupling a destructive database migration with an application rollout. During a rolling Docker update, old containers (`v1.4`) and new containers (`v1.5`) run **simultaneously** for 30–120 seconds. If `v1.5`'s migration runs `ALTER TABLE orders DROP COLUMN legacy_note`, every `v1.4` container still serving traffic will immediately throw SQL errors.

Follow the **Expand-and-Contract** pattern:

1. **Expand (Release N)**: Run `prisma migrate deploy` as a pre-deploy CI/CD job *before* starting new containers. Add new columns as nullable (or with defaults) and dual-write if renaming.
2. **Migrate Data (Backfill)**: Run an idempotent background script to backfill existing rows.
3. **Contract (Release N+1)**: Once `v1.4` containers are 100% drained and retired, deploy a subsequent migration to drop the obsolete column or enforce `NOT NULL`.

---

## Conclusion & Production Checklist

Architecting a multi-repository product suite is an exercise in disciplined boundaries. When your NestJS API, React Web/Admin apps, Android client, and Electron desktop shell live in separate repositories, reliability comes from automating the contracts between them rather than relying on tribal knowledge.

Use this checklist to audit your multi-repo architecture before scaling to production:

| Pillar | Production Standard |
| :--- | :--- |
| **Repo Topology** | One repo per runtime (`api`, `web`, `admin`, `android`, `desktop`); zero copy-pasted DTOs. |
| **API Contracts** | `ValidationPipe` (`whitelist`, `forbidNonWhitelisted`), headless `openapi.json` CI emission, `openapi-diff` breaking-change gates, RFC 8594 `Sunset` headers on `/v1`. |
| **Errors & Tracing** | Canonical JSON error envelope (`errorCode`, `details[]`, `correlationId`), `AsyncLocalStorage` `X-Request-Id` propagation, typed offline/transport errors on clients. |
| **Authentication** | Short-lived in-memory JWT + `HttpOnly` CSRF-protected cookies on Web/Admin; Keystore (`EncryptedSharedPreferences`) on Android; `safeStorage` on Electron; refresh token family rotation. |
| **Media Pipelines** | 3-step presigned `PUT` direct to S3/R2; `HeadObject` size verification; BullMQ EXIF stripping & ClamAV scanning; streaming `ContentResolver` on Android. |
| **Sync & Offline** | Redis-backed Socket.IO rooms emitting thin invalidation events; TanStack Query optimistic rollbacks; Android Room + WorkManager + `Idempotency-Key`; Electron typed `contextBridge` + `electron-updater`. |
| **Deployments** | Testcontainers integration suite; cross-repo `repository_dispatch` typechecks; non-root `dumb-init` Docker images; `/health/ready` probes; expand-and-contract DB migrations. |

By treating every repository boundary as an explicit, versioned, and testable interface, small and mid-sized engineering teams can ship across five platforms with the velocity of independent repos and the coherence of a unified system.
