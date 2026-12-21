Building a Human Resource Management System (HRMS) requires more than standard CRUD endpoints. It involves multi-role access control, time-sensitive verification, asynchronous background work, and real-time updates across admin and employee dashboards.

## OTP-Verified JWT Authentication

Instead of relying solely on static passwords, pairing JWT authentication with one-time passcodes (OTP) adds a practical verification layer for sensitive actions and onboarding:

- Store hashed OTPs with a short TTL in Redis rather than cluttering the primary database.
- Rate-limit verification attempts per user and IP to prevent brute-force guessing.
- Issue scoped JWT payloads containing only the user ID and role claims, keeping tokens compact.

## Offloading Heavy Work to Redis Queues

Sending emails, generating reports, or processing bulk attendance records should never block an HTTP request cycle.

```ts
// Enqueue background work instead of awaiting it in the controller
await this.notificationQueue.add('send-otp', {
  email: user.email,
  expiresInMinutes: 10,
});
```

By pushing these tasks into Redis-backed queues, API latency stays predictable and failed jobs can be retried automatically with exponential backoff.

## Real-Time Updates with WebSockets

For leave approvals, shift updates, and internal announcements, polling wastes bandwidth. Using NestJS WebSocket gateways lets the React + Vite frontend reflect state changes immediately when an admin approves or updates a record.
