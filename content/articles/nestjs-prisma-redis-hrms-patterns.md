![Event-driven NestJS, Prisma, Redis, and WebSocket backend architecture](assets/images/articles/nestjs-prisma-redis.svg)

# Production Patterns for NestJS + Prisma: OTP Auth, Redis Queues, and WebSockets

Building an enterprise Human Resource Management System (HRMS) is deceptively complex. On paper, it looks like a collection of CRUD resources: employees, departments, attendance logs, leave requests, and payroll runs. In production, however, an HRMS sits at the intersection of strict multi-tenant data isolation, role-based access control (RBAC), high-stakes security workflows, heavy asynchronous batch processing, and real-time operational visibility.

When an employee clocks in at 9:00 AM, a manager approves a leave request, or an HR administrator triggers a monthly attendance export for 10,000 employees, the backend cannot afford to block HTTP threads, leak cross-tenant data, or drop state updates. A naive monolith that couples synchronous database writes, inline SMTP calls, and polling-based dashboards will buckle under load and fail security audits.

This guide details production-tested architectural patterns for building and scaling an HRMS platform using **NestJS**, **Prisma** (PostgreSQL), **Redis** (caching, rate limiting, Pub/Sub, and **BullMQ**), **WebSockets** (Socket.IO), and a **React + TypeScript + Vite** multi-role frontend.

| Layer | Primary Technology | Core Responsibility | Key Production Pattern |
| :--- | :--- | :--- | :--- |
| **Persistence** | PostgreSQL + Prisma | Multi-tenant HRMS domain state & audit trails | Soft deletes via Prisma Extensions, partial unique indexes, PgBouncer pooling |
| **Authentication** | Redis + JWT + Crypto | Passwordless/2FA OTP login & session lifecycle | HMAC-SHA256 OTPs, sliding-window rate limits, refresh token family rotation |
| **Async Jobs** | Redis + BullMQ | Email dispatch, CSV ingestion, report generation | Separate priority queues, exponential backoff, DLQs, idempotent workers |
| **Real-Time** | NestJS + Socket.IO + Redis | Live attendance, leave approvals, job completion | Redis Pub/Sub adapter, JWT handshake auth, org/role-scoped rooms |
| **Frontend** | React + TypeScript + Vite | Multi-role dashboards (Admin, HR, Manager, Employee) | Route guards, optimistic TanStack Query mutations, WebSocket cache sync |
| **Observability** | Pino + OpenTelemetry + Terminus | End-to-end tracing & health readiness | Correlation IDs across HTTP/Queues/WS, queue depth & DB pool metrics |

---

## 1. Domain Modeling with Prisma

An HRMS database schema must balance strict relational integrity with multi-tenant isolation and regulatory auditability. Every query must be scoped to an organization (`organizationId`), sensitive mutations must leave an immutable trail, and deleting an employee must never orphan historical payroll or attendance records.

### Multi-Role RBAC and Organizational Hierarchy

Most HRMS platforms require at least four distinct roles:

1. **Admin (`ADMIN`)**: Manages organization-wide settings, billing, integrations, and role assignments.
2. **HR (`HR`)**: Manages employee onboarding/offboarding, leave policies, attendance overrides, and payroll exports.
3. **Manager (`MANAGER`)**: Views and approves attendance/leave requests only for their direct or department reports.
4. **Employee (`EMPLOYEE`)**: Manages their own profile, clocks in/out, submits leave requests, and downloads personal payslips.

Modeling this cleanly in Prisma requires separating identity (`User`) from organizational membership or embedding role and reporting-line references directly when a user belongs to a single tenant. For an enterprise HRMS where a user belongs to one organization, including `organizationId`, `role`, and a self-referential `managerId` on the `User` model keeps authorization checks fast without excessive joins.

### Attendance, Leave Requests, Payroll, and Audit Logs

Consider the following production-grade `schema.prisma` excerpt covering RBAC, attendance, leave workflows with optimistic concurrency, and immutable audit logs:

```prisma
generator client {
  provider = "prisma-client-js"
}

datasource db {
  provider  = "postgresql"
  url       = env("DATABASE_URL")
  directUrl = env("DIRECT_URL") // Used by Prisma Migrate to bypass PgBouncer
}

enum Role {
  ADMIN
  HR
  MANAGER
  EMPLOYEE
}

enum AttendanceStatus {
  PRESENT
  LATE
  HALF_DAY
  ABSENT
  ON_LEAVE
}

enum LeaveStatus {
  PENDING
  APPROVED
  REJECTED
  CANCELLED
}

model Organization {
  id        String   @id @default(uuid()) @db.Uuid
  name      String
  slug      String   @unique
  timezone  String   @default("UTC")
  createdAt DateTime @default(now())
  updatedAt DateTime @updatedAt
  deletedAt DateTime?

  users       User[]
  departments Department[]
  attendances AttendanceRecord[]
  leaves      LeaveRequest[]
  auditLogs   AuditLog[]
}

model Department {
  id             String   @id @default(uuid()) @db.Uuid
  organizationId String   @db.Uuid
  name           String
  createdAt      DateTime @default(now())
  updatedAt      DateTime @updatedAt
  deletedAt      DateTime?

  organization Organization @relation(fields: [organizationId], references: [id])
  users        User[]

  @@index([organizationId, deletedAt])
}

model User {
  id             String    @id @default(uuid()) @db.Uuid
  organizationId String    @db.Uuid
  departmentId   String?   @db.Uuid
  managerId      String?   @db.Uuid
  email          String
  fullName       String
  role           Role      @default(EMPLOYEE)
  isActive       Boolean   @default(true)
  createdAt      DateTime  @default(now())
  updatedAt      DateTime  @updatedAt
  deletedAt      DateTime?

  organization Organization @relation(fields: [organizationId], references: [id])
  department   Department?  @relation(fields: [departmentId], references: [id])
  manager      User?        @relation("ManagerToReports", fields: [managerId], references: [id])
  reports      User[]       @relation("ManagerToReports")

  attendances     AttendanceRecord[]
  leaveRequests   LeaveRequest[]     @relation("EmployeeLeaves")
  approvedLeaves  LeaveRequest[]     @relation("ApproverLeaves")
  refreshTokens   RefreshToken[]

  @@index([organizationId, role, deletedAt])
  @@index([organizationId, managerId, deletedAt])
}

model AttendanceRecord {
  id             String           @id @default(uuid()) @db.Uuid
  organizationId String           @db.Uuid
  userId         String           @db.Uuid
  workDate       DateTime         @db.Date
  checkInAt      DateTime?
  checkOutAt     DateTime?
  status         AttendanceStatus @default(PRESENT)
  source         String           @default("WEB") // WEB, BIOMETRIC, CSV_IMPORT
  notes          String?
  createdAt      DateTime         @default(now())
  updatedAt      DateTime         @updatedAt

  organization Organization @relation(fields: [organizationId], references: [id])
  user         User         @relation(fields: [userId], references: [id])

  @@unique([organizationId, userId, workDate])
  @@index([organizationId, workDate, status])
}

model LeaveRequest {
  id             String      @id @default(uuid()) @db.Uuid
  organizationId String      @db.Uuid
  userId         String      @db.Uuid
  approverId     String?     @db.Uuid
  startDate      DateTime    @db.Date
  endDate        DateTime    @db.Date
  leaveType      String
  reason         String?
  status         LeaveStatus @default(PENDING)
  version        Int         @default(1) // Optimistic concurrency control
  createdAt      DateTime    @default(now())
  updatedAt      DateTime    @updatedAt
  deletedAt      DateTime?

  organization Organization @relation(fields: [organizationId], references: [id])
  user         User         @relation("EmployeeLeaves", fields: [userId], references: [id])
  approver     User?        @relation("ApproverLeaves", fields: [approverId], references: [id])

  @@index([organizationId, status, createdAt(sort: Desc)])
  @@index([organizationId, userId, startDate, endDate])
}

model RefreshToken {
  id        String    @id @default(uuid()) @db.Uuid
  userId    String    @db.Uuid
  familyId  String    @db.Uuid
  tokenHash String    @unique
  expiresAt DateTime
  revokedAt DateTime?
  createdAt DateTime  @default(now())

  user User @relation(fields: [userId], references: [id], onDelete: Cascade)

  @@index([userId, familyId])
}

model AuditLog {
  id             String   @id @default(uuid()) @db.Uuid
  organizationId String   @db.Uuid
  actorId        String?  @db.Uuid
  entityType     String
  entityId       String
  action         String   // e.g., LEAVE_APPROVED, ROLE_CHANGED, PAYROLL_EXPORTED
  beforeState    Json?
  afterState     Json?
  ipAddress      String?
  correlationId  String?
  createdAt      DateTime @default(now())

  organization Organization @relation(fields: [organizationId], references: [id])

  @@index([organizationId, entityType, entityId])
  @@index([organizationId, createdAt(sort: Desc)])
}
```

### Soft Deletes, Partial Unique Indexes, and Prisma Extensions

Notice two critical details in the schema above:

1. **`User.email` does not have a global `@unique` constraint in Prisma.** Why? Because in a soft-delete system, if `alice@acme.com` leaves the company (`deletedAt` is set) and is later rehired with a new user record, a standard `UNIQUE(organizationId, email)` constraint would reject the rehire. Instead, create a **PostgreSQL partial unique index** in a custom SQL migration:

```sql
CREATE UNIQUE INDEX "User_org_email_active_key"
ON "User" ("organizationId", "email")
WHERE "deletedAt" IS NULL;
```

2. **Enforcing soft-delete filtering automatically.** Relying on every developer to remember `where: { deletedAt: null }` in every service method is a guaranteed source of data leaks. Instead of deprecated Prisma middleware (`$use`), use **Prisma Client Extensions (`$extends`)** to automatically inject `deletedAt: null` on read operations and intercept `delete` calls on soft-deletable models:

```typescript
import { Prisma, PrismaClient } from '@prisma/client';

const SOFT_DELETE_MODELS = new Set<string>(['Organization', 'Department', 'User', 'LeaveRequest']);

export function createExtendedPrismaClient() {
  const base = new PrismaClient({
    log: process.env.NODE_ENV === 'production' ? ['error', 'warn'] : ['query', 'error', 'warn'],
  });

  return base.$extends({
    name: 'soft-delete-extension',
    query: {
      $allModels: {
        async findMany({ model, args, query }) {
          if (SOFT_DELETE_MODELS.has(model)) {
            args.where = { deletedAt: null, ...args.where };
          }
          return query(args);
        },
        async findFirst({ model, args, query }) {
          if (SOFT_DELETE_MODELS.has(model)) {
            args.where = { deletedAt: null, ...args.where };
          }
          return query(args);
        },
        async count({ model, args, query }) {
          if (SOFT_DELETE_MODELS.has(model)) {
            args.where = { deletedAt: null, ...args.where };
          }
          return query(args);
        },
        async delete({ model, args, query }) {
          if (SOFT_DELETE_MODELS.has(model)) {
            // Convert hard delete into soft delete
            return (base as any)[model].update({
              where: args.where,
              data: { deletedAt: new Date() },
            });
          }
          return query(args);
        },
      },
    },
  });
}
```

> **Note on `findUnique`:** Prisma's `findUnique` only accepts unique fields in its `where` clause, so adding `deletedAt: null` directly to `findUnique` will fail type/runtime validation unless `findUnique` is rewritten to `findFirst` inside the extension or your services use `findFirst` for soft-deletable entities.

### Optimistic Concurrency for Leave Approvals

In an HRMS, two HR managers might open the same pending leave request simultaneously—one clicks **Approve** while the other clicks **Reject**. By including `version Int @default(1)` on `LeaveRequest` and performing an atomic conditional update, you prevent silent overwrites:

```typescript
const updated = await this.prisma.leaveRequest.updateMany({
  where: {
    id: leaveId,
    organizationId,
    status: 'PENDING',
    version: expectedVersion,
  },
  data: {
    status: 'APPROVED',
    approverId: actorId,
    version: { increment: 1 },
  },
});

if (updated.count === 0) {
  throw new ConflictException('Leave request was already processed or modified by another user.');
}
```

### Indexing and Connection Pooling Strategy

In production NestJS deployments running multiple pods behind a load balancer, PostgreSQL connection exhaustion is one of the most common failure modes. Each NestJS instance spawns a Prisma connection pool (`connection_limit`, defaulting to `num_physical_cpus * 2 + 1`). If you scale to 12 pods with a limit of 10 each, that is 120 idle/active connections before accounting for BullMQ workers.

| Configuration Parameter | Recommended Production Setting | Rationale |
| :--- | :--- | :--- |
| **PgBouncer Mode** | `transaction` | Allows hundreds of NestJS/worker clients to share a small pool of real PostgreSQL backends |
| **`DATABASE_URL` flags** | `?pgbouncer=true&connection_limit=10&pool_timeout=15` | Disables Prisma prepared statement caching incompatible with PgBouncer transaction pooling |
| **`DIRECT_URL`** | Direct Postgres connection string | Ensures `prisma migrate deploy` can acquire advisory locks outside PgBouncer |
| **Composite Indexes** | `(organizationId, ...filterCols, sortCol)` | Always lead with `organizationId` so tenant queries scan a narrow B-tree slice |
| **JSONB Audit Queries** | GIN index only if querying inside `afterState` | Avoid unnecessary GIN write amplification on high-throughput `AuditLog` tables |

---

## 2. OTP-Verified JWT Authentication

Static passwords alone are increasingly insufficient for HRMS platforms that house tax identifiers, bank account numbers, and salary data. Pairing short-lived JWTs with **One-Time Passcode (OTP)** verification provides strong security for passwordless logins, sensitive profile updates, and payroll actions—without bloating the PostgreSQL database with transient verification rows.

### Cryptographically Random OTPs and HMAC Hashing

Never use `Math.random()` to generate OTPs; it is a non-cryptographic PRNG whose internal state can be inferred. Use Node's `crypto.randomInt`, which relies on the OS CSPRNG:

1. **Generate**: `crypto.randomInt(0, 1_000_000).toString().padStart(6, '0')`.
2. **Hash with Pepper**: Store an **HMAC-SHA256** digest in Redis using a server-side secret (`OTP_HMAC_SECRET`), never the plaintext OTP. Even if Redis memory is dumped or a backup leaks, attackers cannot recover active codes.
3. **Constant-Time Verification**: Use `crypto.timingSafeEqual` when comparing the submitted OTP's HMAC against the stored digest to eliminate timing side channels.
4. **Strict TTL**: Store the digest in Redis with `EX 300` (5 minutes) and delete it immediately upon successful verification (single-use guarantee).

### Sliding-Window Rate Limiting and Brute-Force Lockouts

A 6-digit OTP has only 1,000,000 combinations. Without aggressive rate limiting and lockouts, an attacker can brute-force a code within seconds. We enforce two independent controls in Redis:

- **Resend / Generation Rate Limit (Sliding Window)**: Using a Redis Sorted Set (`ZSET`), track timestamps of OTP generation requests per `userId` and per `ipAddress` (e.g., max 3 OTPs per 10 minutes).
- **Verification Attempt Lockout**: Track failed verification attempts in a Redis counter (`otp:fail:{email}`). After 5 failed attempts, delete the active OTP and set a lockout key (`otp:lock:{email}`) with an exponential or fixed cooldown (e.g., 15 minutes).

```typescript
import { Injectable, HttpException, HttpStatus, UnauthorizedException } from '@nestjs/common';
import { ConfigService } from '@nestjs/config';
import * as crypto from 'crypto';
import Redis from 'ioredis';

@Injectable()
export class OtpService {
  private readonly otpTtlSeconds = 300;
  private readonly maxVerifyAttempts = 5;
  private readonly lockoutSeconds = 900;
  private readonly pepper: string;

  constructor(
    private readonly redis: Redis,
    private readonly config: ConfigService,
  ) {
    this.pepper = this.config.getOrThrow<string>('OTP_HMAC_SECRET');
  }

  private hashOtp(identifier: string, otp: string): string {
    return crypto
      .createHmac('sha256', this.pepper)
      .update(`${identifier}:${otp}`)
      .digest('hex');
  }

  /**
   * Sliding-window rate limiter using Redis ZSET.
   * Allows `limit` requests within `windowSeconds`.
   */
  async assertWithinSlidingWindow(key: string, limit: number, windowSeconds: number): Promise<void> {
    const now = Date.now();
    const windowStart = now - windowSeconds * 1000;
    const member = `${now}-${crypto.randomBytes(4).toString('hex')}`;

    const pipeline = this.redis.multi();
    pipeline.zremrangebyscore(key, 0, windowStart);
    pipeline.zadd(key, now, member);
    pipeline.zcard(key);
    pipeline.expire(key, windowSeconds);

    const results = await pipeline.exec();
    const count = results?.[2]?.[1] as number;

    if (count > limit) {
      throw new HttpException(
        'Too many OTP requests. Please wait before requesting another code.',
        HttpStatus.TOO_MANY_REQUESTS,
      );
    }
  }

  async issueOtp(email: string, ipAddress: string): Promise<string> {
    const normalizedEmail = email.trim().toLowerCase();
    const lockKey = `otp:lock:${normalizedEmail}`;

    if (await this.redis.exists(lockKey)) {
      throw new HttpException('Account temporarily locked due to failed attempts.', HttpStatus.TOO_MANY_REQUESTS);
    }

    await Promise.all([
      this.assertWithinSlidingWindow(`otp:rl:email:${normalizedEmail}`, 3, 600),
      this.assertWithinSlidingWindow(`otp:rl:ip:${ipAddress}`, 10, 600),
    ]);

    const otp = crypto.randomInt(0, 1_000_000).toString().padStart(6, '0');
    const digest = this.hashOtp(normalizedEmail, otp);

    const otpKey = `otp:code:${normalizedEmail}`;
    await this.redis.set(otpKey, digest, 'EX', this.otpTtlSeconds);
    await this.redis.del(`otp:fail:${normalizedEmail}`);

    return otp; // Hand off to BullMQ email queue; never log or return in HTTP response
  }

  async verifyOtp(email: string, candidateOtp: string): Promise<void> {
    const normalizedEmail = email.trim().toLowerCase();
    const lockKey = `otp:lock:${normalizedEmail}`;
    const otpKey = `otp:code:${normalizedEmail}`;
    const failKey = `otp:fail:${normalizedEmail}`;

    if (await this.redis.exists(lockKey)) {
      throw new HttpException('Too many failed attempts. Try again later.', HttpStatus.TOO_MANY_REQUESTS);
    }

    const storedDigest = await this.redis.get(otpKey);
    if (!storedDigest) {
      throw new UnauthorizedException('OTP expired or not found.');
    }

    const candidateDigest = this.hashOtp(normalizedEmail, candidateOtp.trim());
    const storedBuf = Buffer.from(storedDigest, 'hex');
    const candidateBuf = Buffer.from(candidateDigest, 'hex');

    const isValid =
      storedBuf.length === candidateBuf.length && crypto.timingSafeEqual(storedBuf, candidateBuf);

    if (!isValid) {
      const attempts = await this.redis.incr(failKey);
      if (attempts === 1) {
        await this.redis.expire(failKey, this.otpTtlSeconds);
      }
      if (attempts >= this.maxVerifyAttempts) {
        await this.redis.set(lockKey, '1', 'EX', this.lockoutSeconds);
        await this.redis.del(otpKey, failKey);
        throw new HttpException('Maximum attempts exceeded. Account locked for 15 minutes.', HttpStatus.TOO_MANY_REQUESTS);
      }
      throw new UnauthorizedException('Invalid OTP code.');
    }

    // Consume OTP atomically to prevent replay
    await this.redis.del(otpKey, failKey);
  }
}
```

### JWT Access + Refresh Token Rotation

Once the OTP is verified, the server issues a **short-lived Access Token** (15 minutes) and a **long-lived Refresh Token** (7–30 days) stored in an `HttpOnly`, `Secure`, `SameSite=Strict` cookie.

Keeping the access token payload compact (`sub`, `orgId`, `role`, `jti`) minimizes header overhead on every HTTP and WebSocket request. For refresh tokens, **rotation with reuse detection** protects against token theft:

1. Every refresh token belongs to a `familyId` stored in PostgreSQL (`RefreshToken` model) and cached in Redis for fast revocation checks.
2. When `/auth/refresh` is called, the server hashes the incoming refresh token (`SHA-256`) and looks up the record.
3. **If `revokedAt` is already set**, someone is replaying a previously rotated token (either the legitimate user after an attacker stole and rotated it, or the attacker after the user rotated it). The server immediately **revokes the entire `familyId`**, forcing re-authentication.
4. Otherwise, the server marks the current token as revoked and issues a brand-new refresh token in the same `familyId` inside a database transaction.

```typescript
import { Injectable, UnauthorizedException } from '@nestjs/common';
import { JwtService } from '@nestjs/jwt';
import * as crypto from 'crypto';
import { PrismaService } from '../prisma/prisma.service';

export interface AccessTokenPayload {
  sub: string;
  orgId: string;
  role: string;
  jti: string;
}

@Injectable()
export class TokenService {
  constructor(
    private readonly prisma: PrismaService,
    private readonly jwtService: JwtService,
  ) {}

  private hashToken(rawToken: string): string {
    return crypto.createHash('sha256').update(rawToken).digest('hex');
  }

  async issueTokenPair(user: { id: string; organizationId: string; role: string }, existingFamilyId?: string) {
    const familyId = existingFamilyId ?? crypto.randomUUID();
    const rawRefreshToken = crypto.randomBytes(48).toString('base64url');
    const tokenHash = this.hashToken(rawRefreshToken);
    const expiresAt = new Date(Date.now() + 14 * 24 * 60 * 60 * 1000); // 14 days

    await this.prisma.refreshToken.create({
      data: {
        userId: user.id,
        familyId,
        tokenHash,
        expiresAt,
      },
    });

    const payload: AccessTokenPayload = {
      sub: user.id,
      orgId: user.organizationId,
      role: user.role,
      jti: crypto.randomUUID(),
    };

    const accessToken = await this.jwtService.signAsync(payload, { expiresIn: '15m' });
    return { accessToken, refreshToken: rawRefreshToken };
  }

  async rotateRefreshToken(rawRefreshToken: string) {
    const tokenHash = this.hashToken(rawRefreshToken);
    const existing = await this.prisma.refreshToken.findUnique({
      where: { tokenHash },
      include: { user: true },
    });

    if (!existing) {
      throw new UnauthorizedException('Invalid refresh token.');
    }

    // Reuse detection: token was already rotated/revoked
    if (existing.revokedAt !== null) {
      await this.prisma.refreshToken.updateMany({
        where: { familyId: existing.familyId, revokedAt: null },
        data: { revokedAt: new Date() },
      });
      throw new UnauthorizedException('Refresh token reuse detected. Session revoked.');
    }

    if (existing.expiresAt < new Date() || !existing.user.isActive || existing.user.deletedAt) {
      throw new UnauthorizedException('Refresh token expired or user inactive.');
    }

    // Atomically revoke old token and issue new pair in same family
    await this.prisma.refreshToken.update({
      where: { id: existing.id },
      data: { revokedAt: new Date() },
    });

    return this.issueTokenPair(existing.user, existing.familyId);
  }
}
```

### Custom NestJS Guards and Decorators

With JWTs verified, enforce RBAC declaratively across controllers using `@Public()`, `@Roles(...)`, and `@CurrentUser()` decorators backed by global `APP_GUARD` providers. Registering `JwtAuthGuard` and `RolesGuard` globally ensures endpoints are **deny-by-default** unless explicitly marked `@Public()`.

```typescript
// auth/decorators.ts
import { createParamDecorator, ExecutionContext, SetMetadata } from '@nestjs/common';
import { Role } from '@prisma/client';

export const IS_PUBLIC_KEY = 'isPublic';
export const ROLES_KEY = 'roles';

export const Public = () => SetMetadata(IS_PUBLIC_KEY, true);
export const Roles = (...roles: Role[]) => SetMetadata(ROLES_KEY, roles);

export const CurrentUser = createParamDecorator((_data: unknown, ctx: ExecutionContext) => {
  const request = ctx.switchToHttp().getRequest();
  return request.user;
});

// auth/roles.guard.ts
import { CanActivate, ExecutionContext, ForbiddenException, Injectable } from '@nestjs/common';
import { Reflector } from '@nestjs/core';
import { Role } from '@prisma/client';
import { IS_PUBLIC_KEY, ROLES_KEY } from './decorators';

@Injectable()
export class RolesGuard implements CanActivate {
  constructor(private readonly reflector: Reflector) {}

  canActivate(context: ExecutionContext): boolean {
    const isPublic = this.reflector.getAllAndOverride<boolean>(IS_PUBLIC_KEY, [
      context.getHandler(),
      context.getClass(),
    ]);
    if (isPublic) return true;

    const requiredRoles = this.reflector.getAllAndOverride<Role[]>(ROLES_KEY, [
      context.getHandler(),
      context.getClass(),
    ]);
    if (!requiredRoles || requiredRoles.length === 0) {
      return true;
    }

    const { user } = context.switchToHttp().getRequest();
    if (!user || !requiredRoles.includes(user.role)) {
      throw new ForbiddenException('Insufficient role permissions for this resource.');
    }
    return true;
  }
}
```

---

## 3. Asynchronous Job Processing with Redis & BullMQ

An HRMS performs several operations that must never run inside an HTTP request lifecycle:

- **Transactional OTP and notification emails** (latency-sensitive, external SMTP/API calls).
- **Bulk attendance CSV imports** (CPU + DB write intensive, thousands of rows).
- **Monthly payroll and attendance report generation** (heavy aggregations, file streaming to S3/R2).

Using **BullMQ** on top of Redis gives us durable job persistence, delayed retries, concurrency limits, rate limiting, and worker isolation.

### Queue Topology and Retry Strategies

A common mistake is dumping all background jobs into a single `default` queue. If an HR admin uploads a 50,000-row attendance CSV that saturates all worker slots for 4 minutes, OTP login emails queued behind it will time out for every user trying to log in.

Separate queues by **latency SLA and resource profile**:

| Queue Name | Workload | Concurrency | Retry Strategy | Failure Handling |
| :--- | :--- | :--- | :--- | :--- |
| `notifications` | OTP emails, leave alerts | High (20–50) | 5 attempts, exponential backoff (`1000ms` base + jitter) | Alert on-call; fallback SMTP provider |
| `attendance-import` | Bulk CSV parsing & upserts | Low (2–4) | 3 attempts, exponential backoff (`5000ms` base) | Move permanent validation errors to DLQ immediately |
| `reports` | Payroll / attendance PDF/CSV | Low (2–5) | 3 attempts, exponential backoff (`10000ms` base) | Emit `report.failed` WS event to requester |

### Idempotent Workers and Dead-Letter Queues (DLQ)

In distributed systems, **at-least-once delivery** means a worker may execute the same job twice (for example, if a pod crashes right after committing to PostgreSQL but before acknowledging the Redis lock). Workers must therefore be **idempotent**:

1. **Deterministic `jobId` deduplication**: When enqueueing a monthly report or an OTP email, supply a deterministic `jobId` (e.g., `attendance-report:${orgId}:${month}`). BullMQ ignores duplicate additions while a job with that ID is active or waiting.
2. **Idempotent database writes**: For bulk attendance imports, use `prisma.attendanceRecord.createMany({ data: rows, skipDuplicates: true })` or PostgreSQL `INSERT ... ON CONFLICT ("organizationId", "userId", "workDate") DO UPDATE` so re-running a failed chunk never creates duplicate records.
3. **Dead-Letter Queues & `UnrecoverableError`**: Transient errors (network timeouts, DB deadlocks) should retry with exponential backoff. Permanent errors (malformed CSV headers, missing `organizationId`) should throw BullMQ's `UnrecoverableError` to skip useless retries and move straight to a `failed` state or dedicated DLQ for admin inspection.

```typescript
import { Processor, WorkerHost, OnWorkerEvent } from '@nestjs/bullmq';
import { Injectable, Logger, OnModuleDestroy } from '@nestjs/common';
import { InjectQueue } from '@nestjs/bullmq';
import { Job, Queue, UnrecoverableError } from 'bullmq';
import { PrismaService } from '../prisma/prisma.service';
import { RealtimeGateway } from '../realtime/realtime.gateway';

export interface AttendanceImportJobData {
  organizationId: string;
  requestedByUserId: string;
  fileKey: string;
  batchId: string;
}

@Injectable()
export class JobsProducer {
  constructor(
    @InjectQueue('attendance-import') private readonly importQueue: Queue,
    @InjectQueue('notifications') private readonly notificationQueue: Queue,
  ) {}

  async enqueueAttendanceImport(data: AttendanceImportJobData) {
    return this.importQueue.add('process-csv', data, {
      jobId: `import-${data.organizationId}-${data.batchId}`, // Deduplicates accidental double-clicks
      attempts: 3,
      backoff: { type: 'exponential', delay: 5000 },
      removeOnComplete: { age: 3600, count: 500 },
      removeOnFail: false, // Retain failed jobs for DLQ inspection/replay
    });
  }

  async enqueueOtpEmail(email: string, otp: string, correlationId: string) {
    return this.notificationQueue.add(
      'send-otp',
      { email, otp, correlationId },
      {
        attempts: 5,
        backoff: { type: 'exponential', delay: 1000 },
        removeOnComplete: true,
        removeOnFail: { age: 86400 },
      },
    );
  }
}

@Processor('attendance-import', {
  concurrency: 2,
  lockDuration: 60_000, // 60s lock; worker renews automatically while event loop is healthy
})
export class AttendanceImportProcessor extends WorkerHost implements OnModuleDestroy {
  private readonly logger = new Logger(AttendanceImportProcessor.name);

  constructor(
    private readonly prisma: PrismaService,
    private readonly realtime: RealtimeGateway,
    @InjectQueue('attendance-import-dlq') private readonly dlq: Queue,
  ) {
    super();
  }

  async process(job: Job<AttendanceImportJobData>): Promise<{ inserted: number }> {
    const { organizationId, requestedByUserId, fileKey, batchId } = job.data;
    this.logger.log(`Processing attendance batch ${batchId} for org ${organizationId}`);

    const parsedRows = await this.parseAndValidateCsv(fileKey);
    if (parsedRows.length === 0) {
      // Permanent failure: do not retry
      throw new UnrecoverableError(`CSV ${fileKey} contained no valid attendance rows.`);
    }

    // Chunked idempotent upserts inside bounded batches
    const CHUNK_SIZE = 500;
    let totalProcessed = 0;

    for (let i = 0; i < parsedRows.length; i += CHUNK_SIZE) {
      const chunk = parsedRows.slice(i, i + CHUNK_SIZE);
      await this.prisma.attendanceRecord.createMany({
        data: chunk.map((row) => ({
          organizationId,
          userId: row.userId,
          workDate: row.workDate,
          checkInAt: row.checkInAt,
          checkOutAt: row.checkOutAt,
          status: row.status,
          source: 'CSV_IMPORT',
        })),
        skipDuplicates: true,
      });

      totalProcessed += chunk.length;
      await job.updateProgress(Math.round((totalProcessed / parsedRows.length) * 100));
    }

    // Notify the initiating HR user over WebSockets
    this.realtime.emitToUser(requestedByUserId, 'attendance.import.completed', {
      batchId,
      processed: totalProcessed,
    });

    return { inserted: totalProcessed };
  }

  @OnWorkerEvent('failed')
  async onFailed(job: Job<AttendanceImportJobData>, error: Error) {
    const isExhausted = job.attemptsMade >= (job.opts.attempts ?? 1);
    if (isExhausted || error instanceof UnrecoverableError) {
      this.logger.error(`Job ${job.id} permanently failed; routing to DLQ: ${error.message}`);
      await this.dlq.add('dead-letter', {
        originalJobId: job.id,
        data: job.data,
        error: error.message,
        failedAt: new Date().toISOString(),
      });
    }
  }

  async onModuleDestroy() {
    // Graceful shutdown: wait for active jobs to finish before SIGTERM exits
    this.logger.log('Closing attendance-import worker gracefully...');
    await this.worker.close();
  }

  private async parseAndValidateCsv(_fileKey: string): Promise<any[]> {
    // Stream from S3/R2 and validate rows with Zod/csv-parse
    return [];
  }
}
```

### Graceful Shutdown

In Kubernetes or ECS, deployments send `SIGTERM` to old pods while new pods spin up. If NestJS terminates immediately, an active BullMQ job is left dangling until its `lockDuration` expires, causing stalled-job delays or partial processing. Enabling `app.enableShutdownHooks()` in `main.ts` and calling `await this.worker.close()` inside `OnModuleDestroy` ensures BullMQ stops picking up new jobs and waits for in-flight jobs to complete before the process exits.

---

## 4. Real-Time State Synchronization with NestJS WebSockets

HRMS dashboards feel broken when a manager approves a leave request and the employee still sees `PENDING` until they hit refresh, or when HR triggers a bulk attendance export and has to poll an endpoint every 3 seconds. NestJS WebSockets (backed by **Socket.IO**) solve this cleanly—provided you design for horizontal scaling, strict authentication, and intermittent client networks.

### Horizontal Scaling with the Redis Pub/Sub Adapter

A single NestJS instance holds WebSocket connections in local memory. The moment you scale to two or more pods behind a load balancer, a socket connected to Pod A will miss events emitted by a REST controller or BullMQ worker running on Pod B.

To bridge pods, attach `@socket.io/redis-adapter` using a custom NestJS `IoAdapter`. The adapter maintains dedicated `pubClient` and `subClient` Redis connections so any `server.to(room).emit(...)` call is broadcast across all pods via Redis Pub/Sub.

```typescript
import { INestApplicationContext, Logger } from '@nestjs/common';
import { IoAdapter } from '@nestjs/platform-socket.io';
import { createAdapter } from '@socket.io/redis-adapter';
import { ServerOptions } from 'socket.io';
import Redis from 'ioredis';

export class RedisIoAdapter extends IoAdapter {
  private adapterConstructor: ReturnType<typeof createAdapter>;
  private readonly logger = new Logger(RedisIoAdapter.name);

  constructor(
    app: INestApplicationContext,
    private readonly redisUrl: string,
  ) {
    super(app);
  }

  async connectToRedis(): Promise<void> {
    const pubClient = new Redis(this.redisUrl, { maxRetriesPerRequest: null });
    const subClient = pubClient.duplicate();

    await Promise.all([
      new Promise<void>((resolve) => pubClient.once('ready', resolve)),
      new Promise<void>((resolve) => subClient.once('ready', resolve)),
    ]);

    this.adapterConstructor = createAdapter(pubClient, subClient);
    this.logger.log('Socket.IO Redis Pub/Sub adapter connected');
  }

  createIOServer(port: number, options?: ServerOptions) {
    const server = super.createIOServer(port, {
      ...options,
      cors: {
        origin: process.env.FRONTEND_ORIGIN,
        credentials: true,
      },
      pingInterval: 25_000,
      pingTimeout: 20_000,
    });
    server.adapter(this.adapterConstructor);
    return server;
  }
}
```

### JWT Handshake Authentication and Room-Based Broadcasting

Never trust client-emitted `joinRoom` events with raw `organizationId` or `role` strings—an attacker could simply emit `{ organizationId: 'victim-org' }` and eavesdrop on another company's leave approvals. Instead:

1. **Authenticate during the handshake**: Extract the JWT from `socket.handshake.auth?.token` (never from URL query strings, which leak into access logs). Verify it with `JwtService.verifyAsync` inside `handleConnection` (or an `io.use()` middleware). If verification fails, call `client.disconnect(true)` immediately.
2. **Server-derived room membership**: Derive rooms exclusively from the verified JWT claims (`sub`, `orgId`, `role`):
   - `org:${orgId}` — Organization-wide announcements (e.g., holiday calendar updates).
   - `org:${orgId}:role:HR` and `org:${orgId}:role:ADMIN` — Privileged events (e.g., new leave requests submitted, bulk import status).
   - `user:${userId}` — Personal notifications (e.g., your leave request was approved, your report download is ready).

```typescript
import {
  OnGatewayConnection,
  OnGatewayDisconnect,
  WebSocketGateway,
  WebSocketServer,
} from '@nestjs/websockets';
import { Logger } from '@nestjs/common';
import { JwtService } from '@nestjs/jwt';
import { Server, Socket } from 'socket.io';
import { AccessTokenPayload } from '../auth/token.service';

@WebSocketGateway({ namespace: '/realtime' })
export class RealtimeGateway implements OnGatewayConnection, OnGatewayDisconnect {
  @WebSocketServer()
  server: Server;

  private readonly logger = new Logger(RealtimeGateway.name);

  constructor(private readonly jwtService: JwtService) {}

  async handleConnection(client: Socket) {
    try {
      const token = client.handshake.auth?.token as string | undefined;
      if (!token) {
        client.disconnect(true);
        return;
      }

      const payload = await this.jwtService.verifyAsync<AccessTokenPayload>(token);
      client.data.user = payload;

      // Join server-authoritative tenant, role, and personal rooms
      await client.join([
        `org:${payload.orgId}`,
        `org:${payload.orgId}:role:${payload.role}`,
        `user:${payload.sub}`,
      ]);

      this.logger.debug(`Socket ${client.id} joined org=${payload.orgId} role=${payload.role}`);
    } catch {
      this.logger.warn(`Rejected unauthenticated socket ${client.id}`);
      client.disconnect(true);
    }
  }

  handleDisconnect(client: Socket) {
    this.logger.debug(`Socket ${client.id} disconnected`);
  }

  emitToUser(userId: string, event: string, data: unknown) {
    this.server.to(`user:${userId}`).emit(event, data);
  }

  emitToOrgRoles(orgId: string, roles: string[], event: string, data: unknown) {
    const rooms = roles.map((role) => `org:${orgId}:role:${role}`);
    this.server.to(rooms).emit(event, data);
  }
}
```

### Handling Reconnecting Clients and Missed Events

Corporate VPNs drop, laptops sleep, and mobile browsers background tabs. When a Socket.IO client reconnects, it may have missed events emitted while offline. Relying solely on WebSockets for state durability is fragile. Treat WebSockets as a **real-time invalidation and delta channel**, backed by REST catch-up on reconnect:

- Configure exponential backoff with randomization (`reconnectionDelay: 1000`, `reconnectionDelayMax: 30000`, `randomizationFactor: 0.5`) so a brief pod restart does not trigger a thundering-herd reconnect storm.
- Refresh the JWT before reconnecting if the access token has expired, using a callback in `auth: (cb) => cb({ token: getAccessToken() })`.
- On the `connect` event (specifically when `socket.recovered === false` after a disconnect), invalidate active TanStack Query caches so the client reconciles any missed state from PostgreSQL.

---

## 5. Multi-Role Frontend Architecture in React + TypeScript + Vite

A multi-role HRMS frontend must enforce clear UI boundaries between **Admin**, **HR**, **Manager**, and **Employee** views while keeping bundle sizes lean and synchronizing live WebSocket updates with server state without race conditions.

### Role-Aware Route Guards and Lazy-Loaded Bundles

Using React Router and `React.lazy`, split heavy administrative modules (such as Payroll Runs or Bulk Attendance CSV Importers) into separate Vite chunks. Employees never download HR/Admin JavaScript bundles, and `RoleGuard` prevents unauthorized navigation cleanly:

```tsx
import { Navigate, Outlet, useLocation } from 'react-router-dom';
import { useAuthStore, Role } from '../stores/auth.store';

interface RoleGuardProps {
  allowedRoles: Role[];
}

export function RoleGuard({ allowedRoles }: RoleGuardProps) {
  const { user, isBootstrapping } = useAuthStore();
  const location = useLocation();

  if (isBootstrapping) {
    return <div className="p-8 text-sm text-slate-500">Verifying session...</div>;
  }

  if (!user) {
    return <Navigate to="/login" state={{ from: location }} replace />;
  }

  if (!allowedRoles.includes(user.role)) {
    return <Navigate to="/unauthorized" replace />;
  }

  return <Outlet />;
}
```

### Optimistic Updates with TanStack Query

When a manager clicks **Approve** on a leave request, waiting 300–600ms for the round-trip before updating the UI feels sluggish. With TanStack Query, we apply an **optimistic update** inside `onMutate`, snapshot the previous cache for rollback on `onError` (for example, if the server returns `409 Conflict` due to optimistic concurrency), and reconcile on `onSettled`:

```tsx
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { apiClient } from '../lib/api-client';

export interface LeaveItem {
  id: string;
  status: 'PENDING' | 'APPROVED' | 'REJECTED' | 'CANCELLED';
  version: number;
}

export const leaveKeys = {
  all: (orgId: string) => ['leaves', orgId] as const,
  list: (orgId: string, status: string) => [...leaveKeys.all(orgId), 'list', status] as const,
};

export function useApproveLeave(orgId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({ leaveId, version }: { leaveId: string; version: number }) => {
      const { data } = await apiClient.patch<LeaveItem>(`/leaves/${leaveId}/approve`, { version });
      return data;
    },
    onMutate: async ({ leaveId }) => {
      await queryClient.cancelQueries({ queryKey: leaveKeys.all(orgId) });
      const previousPending = queryClient.getQueryData<LeaveItem[]>(leaveKeys.list(orgId, 'PENDING'));

      queryClient.setQueryData<LeaveItem[]>(leaveKeys.list(orgId, 'PENDING'), (old) =>
        old ? old.filter((item) => item.id !== leaveId) : [],
      );

      return { previousPending };
    },
    onError: (_err, _vars, context) => {
      if (context?.previousPending) {
        queryClient.setQueryData(leaveKeys.list(orgId, 'PENDING'), context.previousPending);
      }
    },
    onSettled: () => {
      queryClient.invalidateQueries({ queryKey: leaveKeys.all(orgId) });
    },
  });
}
```

### WebSocket Event Reconciliation with the Query Cache

Rather than opening WebSocket listeners inside individual page components (which causes duplicate listeners and memory leaks), mount a single `useRealtimeSync` hook at the authenticated layout root. It subscribes to typed server events and reconciles them directly with TanStack Query:

- **Direct cache patching** (`setQueryData`) for small, self-contained deltas (such as updating a single leave status badge).
- **Targeted invalidation** (`invalidateQueries`) for aggregate views (such as attendance summary counters or paginated tables where sort order/counts change).

```tsx
import { useEffect } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { io, Socket } from 'socket.io-client';
import { useAuthStore } from '../stores/auth.store';
import { leaveKeys } from '../hooks/useApproveLeave';

export function useRealtimeSync() {
  const queryClient = useQueryClient();
  const { user, getFreshAccessToken } = useAuthStore();

  useEffect(() => {
    if (!user) return;

    const socket: Socket = io(`${import.meta.env.VITE_WS_URL}/realtime`, {
      transports: ['websocket'],
      auth: async (cb) => {
        const token = await getFreshAccessToken();
        cb({ token });
      },
      reconnectionDelay: 1000,
      reconnectionDelayMax: 30000,
      randomizationFactor: 0.5,
    });

    let hasConnectedBefore = false;

    socket.on('connect', () => {
      if (hasConnectedBefore && !socket.recovered) {
        // Reconcile any state missed while offline
        queryClient.invalidateQueries({ queryKey: leaveKeys.all(user.organizationId) });
        queryClient.invalidateQueries({ queryKey: ['attendance', user.organizationId] });
      }
      hasConnectedBefore = true;
    });

    socket.on('leave.updated', (event: { leaveId: string; status: string }) => {
      queryClient.invalidateQueries({ queryKey: leaveKeys.all(user.organizationId) });
    });

    socket.on('attendance.import.completed', () => {
      queryClient.invalidateQueries({ queryKey: ['attendance', user.organizationId] });
    });

    return () => {
      socket.disconnect();
    };
  }, [user, queryClient, getFreshAccessToken]);
}
```

---

## 6. Performance, Caching, Testing, and Production Observability

### Multi-Layer Caching and Prisma Query Hygiene

Not every read should hit PostgreSQL. Organization-level settings (leave policies, holiday calendars, timezone) change rarely but are read on almost every request. Use a **cache-aside pattern** in Redis with a short-to-medium TTL (e.g., 5–15 minutes) and explicit cache invalidation (`redis.del`) whenever HR updates a policy.

At the Prisma layer, enforce three non-negotiable rules in code reviews:

1. **Always project with `select`**: Never return full `User` models when only `id`, `fullName`, and `role` are needed—especially inside list endpoints.
2. **Use cursor-based pagination for `AuditLog` and `AttendanceRecord`**: Offset pagination (`skip: 50000, take: 50`) forces PostgreSQL to scan and discard 50,000 rows. Cursor pagination (`cursor: { id: lastId }, take: 50`) uses the B-tree index in $O(\log N)$ time.
3. **Keep transactions short**: Never perform HTTP calls, S3 uploads, or BullMQ enqueueing inside `prisma.$transaction(...)` unless using a transactional outbox table, as holding a DB connection open starves the PgBouncer pool.

### Integration Testing with Testcontainers

Mocking Prisma and Redis in unit tests is fast for pure business logic, but mocks cannot catch PostgreSQL partial unique index violations, Prisma `$extends` edge cases, or Redis Lua/ZSET rate-limiting bugs. Pair unit tests with **Testcontainers** integration tests that spin up real ephemeral PostgreSQL and Redis containers in CI:

```typescript
import { Test } from '@nestjs/testing';
import { PostgreSqlContainer, StartedPostgreSqlContainer } from '@testcontainers/postgresql';
import { RedisContainer, StartedRedisContainer } from '@testcontainers/redis';
import { execSync } from 'child_process';
import Redis from 'ioredis';
import { OtpService } from '../src/auth/otp.service';
import { ConfigService } from '@nestjs/config';

describe('OtpService (Integration with Redis)', () => {
  let redisContainer: StartedRedisContainer;
  let redis: Redis;
  let otpService: OtpService;

  beforeAll(async () => {
    redisContainer = await new RedisContainer('redis:7-alpine').start();
    redis = new Redis(redisContainer.getConnectionUrl());

    const moduleRef = await Test.createTestingModule({
      providers: [
        OtpService,
        { provide: Redis, useValue: redis },
        {
          provide: ConfigService,
          useValue: { getOrThrow: () => 'test-hmac-pepper-secret-value' },
        },
      ],
    }).compile();

    otpService = moduleRef.get(OtpService);
  }, 60_000);

  afterAll(async () => {
    await redis.quit();
    await redisContainer.stop();
  });

  it('locks out user after 5 failed OTP verification attempts', async () => {
    const email = 'hr.admin@acme.test';
    const otp = await otpService.issueOtp(email, '127.0.0.1');
    expect(otp).toHaveLength(6);

    for (let i = 0; i < 4; i++) {
      await expect(otpService.verifyOtp(email, '000000')).rejects.toThrow('Invalid OTP code.');
    }

    // 5th failure triggers 15-minute lockout
    await expect(otpService.verifyOtp(email, '000000')).rejects.toThrow('Maximum attempts exceeded');
    // Even the valid OTP is now rejected while locked
    await expect(otpService.verifyOtp(email, otp)).rejects.toThrow('Too many failed attempts');
  });
});
```

### Production Observability, Correlation IDs, and Health Probes

When a user reports "my attendance import never showed up," you need to trace a single request across HTTP -> BullMQ -> PostgreSQL -> Socket.IO.

1. **Structured JSON Logging (`nestjs-pino`)**: Attach a `correlationId` (`x-request-id` header or generated UUID) to every incoming request, pass it inside BullMQ job payloads (`{ ..., correlationId }`), and log it in every worker and WebSocket event.
2. **Readiness & Liveness Probes (`@nestjs/terminus`)**: Expose `/health/live` (process up) and `/health/ready` (verifies `SELECT 1` on Prisma and `PING` on Redis) so Kubernetes stops routing traffic to pods experiencing Redis or database connectivity drops.
3. **Key Production Metrics & Alerting**:

| Signal | Source | Warning Threshold | Actionable Remediation |
| :--- | :--- | :--- | :--- |
| **Queue Waiting Depth** | BullMQ (`notifications`) | > 200 jobs for 2 mins | Scale worker replicas or check SMTP provider latency |
| **DLQ Count** | BullMQ (`*-dlq`) | > 0 new jobs | Inspect malformed payloads or schema regressions |
| **DB Pool Wait Time** | Prisma / PgBouncer | > 100ms p95 wait | Reduce transaction duration or increase PgBouncer `default_pool_size` |
| **Redis Memory Usage** | Redis `INFO memory` | > 75% `maxmemory` | Audit keys missing TTLs; separate BullMQ Redis from cache Redis |
| **WS Disconnect Rate** | Socket.IO metrics | > 5% spike in 1 min | Check load balancer idle timeouts and sticky-session / WS upgrade config |

---

## Production Deployment Checklist

Before shipping this NestJS + Prisma + Redis + WebSocket HRMS architecture to production, verify every item below:

- **Database**: `pgbouncer=true` enabled in `DATABASE_URL`, `DIRECT_URL` configured for migrations, partial unique indexes applied for soft-deleted models, and cursor pagination enforced on audit/attendance tables.
- **Auth & Security**: `OTP_HMAC_SECRET` stored in a secrets manager, Redis sliding-window rate limits active on `/auth/otp`, refresh token reuse detection revoking token families, and `RolesGuard` registered globally.
- **Queues**: Latency-sensitive `notifications` queue isolated from heavy `attendance-import` and `reports` queues, `UnrecoverableError` used for permanent validation failures, and `OnModuleDestroy` closing BullMQ workers gracefully.
- **WebSockets**: `@socket.io/redis-adapter` configured for multi-pod broadcasting, JWT verified on `handleConnection`, rooms derived strictly from token claims, and React clients reconciling missed state on reconnect.
- **Observability**: Correlation IDs propagated from HTTP to BullMQ and WebSockets, `/health/ready` checking both PostgreSQL and Redis, and Prometheus alerts configured for queue depth and DLQ growth.
