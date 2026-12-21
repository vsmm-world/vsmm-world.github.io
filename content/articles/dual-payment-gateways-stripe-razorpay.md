![Dual payment gateway pipeline with Stripe, Razorpay, webhook idempotency, and automated PDF invoicing](assets/images/articles/dual-payment-pipeline.svg)

# Designing Reliable Payment & Invoice Pipelines with Stripe, Razorpay, and MongoDB

E-commerce payment backends rarely fail because an API call to a payment gateway returns an error. They fail in the seams between systems: when two shoppers race to buy the last unit of a SKU, when a payment gateway delivers the same webhook three times out of order, when floating-point arithmetic silently drops a cent on a multi-item tax calculation, or when a PDF invoice generator blocks the webhook handler long enough to trigger a gateway timeout and retry storm.

Supporting a single payment gateway already forces you to reason about asynchronous state transitions, idempotency, and eventual consistency. Supporting **two** gateways—such as **Stripe** for international multi-currency cards and **Razorpay** for regional Indian UPI, netbanking, and domestic cards—multiplies that complexity unless your architecture enforces strict boundaries between catalog/inventory management, gateway-specific protocol translation, atomic order state transitions, and post-payment automation.

This guide walks through the end-to-end design and implementation of a production-grade e-commerce backend built with **NestJS**, **Prisma**, and **MongoDB** (configured as a replica set). We will cover:

1. **Product Catalog Variants, Carts & Inventory Reservations**: Modeling variants and snapshots in Prisma + MongoDB, integer minor-unit arithmetic, and atomic stock reservations that prevent overselling under concurrent load.
2. **Dual-Gateway Abstraction Layer in NestJS**: Designing a clean `PaymentProvider` interface, Strategy/Factory routing, and normalizing Stripe `PaymentIntent` flows alongside Razorpay `Order` and UPI flows.
3. **Cryptographic Webhook Verification & Idempotency**: Preserving raw request bodies in NestJS, timing-safe signature verification, MongoDB unique-index deduplication, and atomic state transitions.
4. **Order State Machine & Edge Cases**: Handling authorizations, captures, partial refunds, chargebacks/disputes, and distributed reconciliation cron jobs for missed webhooks.
5. **Post-Payment Automation Pipeline**: Generating tax-compliant PDF invoices with embedded tracking QR codes, uploading to object storage, and dispatching transactional emails via a reliable MongoDB outbox and scheduled jobs.
6. **Security, PCI-DSS Scope Minimization, Testing & Auditing**: Keeping cardholder data off your servers, testing webhooks locally and in CI, and maintaining an immutable financial audit trail.

---

## 1. Product Catalog Variants, Carts & Inventory Reservations

A reliable payment pipeline starts long before a user clicks "Pay." If your catalog, cart, and inventory models allow prices to drift mid-checkout or let two concurrent requests claim the same inventory unit, no amount of webhook idempotency will save you from manual customer-support refunds.

### 1.1 MongoDB + Prisma Schema Design

When using Prisma with MongoDB, there are two foundational rules for financial and inventory workloads:

1. **Run MongoDB as a Replica Set**: Prisma's `$transaction` API relies on MongoDB multi-document ACID transactions, which are only supported on replica sets (including single-node replica sets in development or MongoDB Atlas in production). Without a replica set, you cannot atomically decrement stock, create an order, and record an inventory reservation together.
2. **Snapshot Prices and Variant Metadata at Checkout**: A `CartItem` should reference a live `ProductVariant` so the shopper sees current pricing while browsing, but an `OrderItem` must **snapshot** the SKU, title, attributes, unit price, and tax rate at the moment the order is created. Catalog updates must never retroactively mutate historical orders or invoices.

Below is a production-oriented Prisma schema (`prisma/schema.prisma`) covering catalog variants, carts, inventory reservations, orders, payments, webhooks, shipments, and invoices.

```prisma
generator client {
  provider = "prisma-client-js"
}

datasource db {
  provider = "mongodb"
  url      = env("DATABASE_URL")
}

enum Currency {
  USD
  EUR
  GBP
  INR
}

enum PaymentGateway {
  STRIPE
  RAZORPAY
}

enum OrderStatus {
  PENDING
  REQUIRES_ACTION
  AUTHORIZED
  CAPTURED
  PARTIALLY_REFUNDED
  REFUNDED
  DISPUTED
  CHARGEBACK_WON
  CHARGEBACK_LOST
  FAILED
  EXPIRED
  CANCELLED
}

enum ReservationStatus {
  ACTIVE
  COMMITTED
  RELEASED
  EXPIRED
}

enum WebhookStatus {
  PROCESSING
  PROCESSED
  FAILED
}

enum OutboxStatus {
  PENDING
  PROCESSING
  SENT
  FAILED
}

model Product {
  id          String           @id @default(auto()) @map("_id") @db.ObjectId
  slug        String           @unique
  name        String
  description String
  taxRateBps  Int              @default(0) // Basis points: 1800 = 18.00%
  isActive    Boolean          @default(true)
  variants    ProductVariant[]
  createdAt   DateTime         @default(now())
  updatedAt   DateTime         @updatedAt
}

model ProductVariant {
  id            String   @id @default(auto()) @map("_id") @db.ObjectId
  productId     String   @db.ObjectId
  product       Product  @relation(fields: [productId], references: [id])
  sku           String   @unique
  title         String   // e.g., "Matte Black / 500ml"
  attributes    Json     // { color: "Matte Black", capacity: "500ml" }
  // Prices stored in minor units (e.g., cents for USD, paise for INR)
  prices        VariantPrice[]
  stockOnHand   Int      @default(0)
  reservedStock Int      @default(0)
  version       Int      @default(0) // Optimistic concurrency counter
  createdAt     DateTime @default(now())
  updatedAt     DateTime @updatedAt

  @@index([productId])
}

type VariantPrice {
  currency   Currency
  unitAmount Int // Integer minor units (e.g., 2499 = $24.99 or ₹24.99)
}

model Cart {
  id        String     @id @default(auto()) @map("_id") @db.ObjectId
  userId    String?    @db.ObjectId
  sessionId String     @unique
  currency  Currency   @default(USD)
  items     CartItem[]
  expiresAt DateTime
  createdAt DateTime   @default(now())
  updatedAt DateTime   @updatedAt
}

type CartItem {
  variantId String @db.ObjectId
  sku       String
  quantity  Int
}

model InventoryReservation {
  id        String            @id @default(auto()) @map("_id") @db.ObjectId
  orderId   String            @db.ObjectId
  variantId String            @db.ObjectId
  quantity  Int
  status    ReservationStatus @default(ACTIVE)
  expiresAt DateTime
  createdAt DateTime          @default(now())
  updatedAt DateTime          @updatedAt

  @@unique([orderId, variantId])
  @@index([status, expiresAt])
  @@index([variantId, status])
}

type OrderItemSnapshot {
  variantId      String   @db.ObjectId
  sku            String
  name           String
  variantTitle   String
  quantity       Int
  unitAmount     Int      // Minor units
  taxRateBps     Int      // Snapshot of tax rate in basis points
  taxAmount      Int      // Calculated line tax in minor units
  lineTotal      Int      // (unitAmount * quantity) + taxAmount
}

type AddressSnapshot {
  fullName   String
  line1      String
  line2      String?
  city       String
  state      String
  postalCode String
  country    String // ISO 3166-1 alpha-2
  phone      String?
}

model Order {
  id                String              @id @default(auto()) @map("_id") @db.ObjectId
  orderNumber       String              @unique // Human-readable, e.g., ORD-2026-000142
  userId            String?             @db.ObjectId
  customerEmail     String
  currency          Currency
  items             OrderItemSnapshot[]
  subtotalAmount    Int                 // Minor units
  taxAmount         Int                 // Minor units
  shippingAmount    Int                 // Minor units
  discountAmount    Int                 @default(0)
  totalAmount       Int                 // Minor units
  refundedAmount    Int                 @default(0)
  status            OrderStatus         @default(PENDING)
  gateway           PaymentGateway?
  gatewayOrderId    String?             // Stripe PaymentIntent ID or Razorpay Order ID
  gatewayPaymentId  String?             // Stripe Charge/PI ID or Razorpay Payment ID
  shippingAddress   AddressSnapshot
  billingAddress    AddressSnapshot
  shipment          Shipment?
  invoice           Invoice?
  paymentAttempts   PaymentAttempt[]
  expiresAt         DateTime
  paidAt            DateTime?
  createdAt         DateTime            @default(now())
  updatedAt         DateTime            @updatedAt

  @@index([status, expiresAt])
  @@index([gateway, gatewayOrderId])
  @@index([customerEmail])
}

model PaymentAttempt {
  id               String         @id @default(auto()) @map("_id") @db.ObjectId
  orderId          String         @db.ObjectId
  order            Order          @relation(fields: [orderId], references: [id])
  gateway          PaymentGateway
  gatewayOrderId   String
  gatewayPaymentId String?
  idempotencyKey   String         @unique
  amount           Int
  currency         Currency
  status           String
  rawResponse      Json?
  createdAt        DateTime       @default(now())
  updatedAt        DateTime       @updatedAt

  @@index([orderId])
  @@index([gateway, gatewayOrderId])
}

model WebhookEvent {
  id          String         @id @default(auto()) @map("_id") @db.ObjectId
  gateway     PaymentGateway
  eventId     String         // Stripe evt_... or Razorpay x-razorpay-event-id
  eventType   String
  payloadHash String         // SHA-256 of raw payload for audit integrity
  status      WebhookStatus  @default(PROCESSING)
  attempts    Int            @default(1)
  lastError   String?
  processedAt DateTime?
  createdAt   DateTime       @default(now())
  updatedAt   DateTime       @updatedAt

  @@unique([gateway, eventId])
  @@index([status, createdAt])
}

model Shipment {
  id             String   @id @default(auto()) @map("_id") @db.ObjectId
  orderId        String   @unique @db.ObjectId
  order          Order    @relation(fields: [orderId], references: [id])
  trackingNumber String   @unique
  carrier        String
  trackingUrl    String
  qrToken        String   @unique // HMAC-signed or random high-entropy verification token
  status         String   @default("LABEL_PENDING")
  createdAt      DateTime @default(now())
  updatedAt      DateTime @updatedAt
}

model Invoice {
  id            String   @id @default(auto()) @map("_id") @db.ObjectId
  orderId       String   @unique @db.ObjectId
  order         Order    @relation(fields: [orderId], references: [id])
  invoiceNumber String   @unique // e.g., INV-2026-000142
  storageKey    String   // S3 / R2 object key
  sha256        String   // Integrity checksum of generated PDF
  issuedAt      DateTime @default(now())
}

model EmailOutbox {
  id           String       @id @default(auto()) @map("_id") @db.ObjectId
  orderId      String       @db.ObjectId
  recipient    String
  template     String       // e.g., "ORDER_CONFIRMED_WITH_INVOICE"
  payload      Json
  status       OutboxStatus @default(PENDING)
  attempts     Int          @default(0)
  nextRetryAt  DateTime     @default(now())
  lastError    String?
  sentAt       DateTime?
  createdAt    DateTime     @default(now())
  updatedAt    DateTime     @updatedAt

  @@unique([orderId, template])
  @@index([status, nextRetryAt])
}
```

Notice how `OrderItemSnapshot` and `VariantPrice` use Prisma `type` (MongoDB embedded documents) while `InventoryReservation`, `WebhookEvent`, and `EmailOutbox` are top-level collections with compound unique indexes. This hybrid modeling gives us single-query reads for order details and invoices while preserving strict uniqueness guarantees on webhook events and inventory reservations.

### 1.2 Integer Minor-Unit Arithmetic & Currency Precision

Never represent monetary amounts as IEEE-754 `number` floats (e.g., `19.99`). In JavaScript, `0.1 + 0.2 === 0.30000000000000004`, and `19.99 * 100 === 1998.9999999999998`. When calculating taxes, discounts, or multi-currency totals, floating-point drift causes penny discrepancies that trigger gateway rejections (`amount_mismatch`) or accounting reconciliation failures.

All amounts in the database, APIs, and payment provider layers must be **integer minor units**—the smallest indivisible unit of the currency.

| Currency | ISO 4217 | Minor Unit Name | Decimal Exponent | Major `10.50` in Minor Units | Stripe Minimum Charge |
| :--- | :--- | :--- | :--- | :--- | :--- |
| US Dollar | `USD` | Cent | `2` ($10^2$) | `1050` | `50` ($0.50) |
| Euro | `EUR` | Cent | `2` ($10^2$) | `1050` | `50` (€0.50) |
| Indian Rupee | `INR` | Paise | `2` ($10^2$) | `1050` | `50` (₹0.50 / Razorpay ₹1.00 = `100`) |
| Japanese Yen | `JPY` | Yen | `0` ($10^0$) | `11` (no decimals) | `50` (¥50) |
| Bahraini Dinar | `BHD` | Fils | `3` ($10^3$) | `10500` | `100` (0.100 BHD) |

When applying percentage taxes or discounts in integer math, use **basis points** (`1% = 100 bps`, `18.00% = 1800 bps`) and **banker's rounding (round half to even)** or explicit remainder allocation so that `sum(lineTotals) === orderTotal`:

```typescript
// src/common/money.util.ts
import { Currency } from '@prisma/client';

const CURRENCY_EXPONENTS: Record<Currency, number> = {
  USD: 2,
  EUR: 2,
  GBP: 2,
  INR: 2,
};

/**
 * Computes percentage tax in integer minor units using round-half-to-even
 * (banker's rounding) to avoid systematic upward/downward bias.
 */
export function calculateTaxMinorUnits(
  taxableMinorUnits: number,
  taxRateBps: number,
): number {
  if (!Number.isSafeInteger(taxableMinorUnits) || taxableMinorUnits < 0) {
    throw new Error(`Invalid taxable amount: ${taxableMinorUnits}`);
  }
  if (!Number.isSafeInteger(taxRateBps) || taxRateBps < 0) {
    throw new Error(`Invalid tax rate bps: ${taxRateBps}`);
  }

  const numerator = taxableMinorUnits * taxRateBps;
  const denominator = 10_000;
  const quotient = Math.floor(numerator / denominator);
  const remainder = numerator % denominator;
  const half = denominator / 2;

  if (remainder > half) return quotient + 1;
  if (remainder < half) return quotient;
  // Tie-break: round to even
  return quotient % 2 === 0 ? quotient : quotient + 1;
}

export function formatMinorUnits(amount: number, currency: Currency): string {
  const exponent = CURRENCY_EXPONENTS[currency] ?? 2;
  const major = amount / Math.pow(10, exponent);
  return new Intl.NumberFormat('en-US', {
    style: 'currency',
    currency,
    minimumFractionDigits: exponent,
    maximumFractionDigits: exponent,
  }).format(major);
}
```

### 1.3 Preventing Overselling with Atomic Stock Reservations

A classic e-commerce bug is the **Check-Then-Act race condition**:

1. Request A reads `variant.stockOnHand = 1`.
2. Request B reads `variant.stockOnHand = 1`.
3. Request A decrements stock to `0` and creates Order A.
4. Request B decrements stock to `-1` (or overwrites `0`) and creates Order B.

In MongoDB, you can prevent overselling without distributed locks by combining **two-phase inventory reservation** (`stockOnHand` vs. `reservedStock`) with **atomic conditional updates** inside a Prisma transaction.

- `availableStock` is always computed as `stockOnHand - reservedStock`.
- When checkout starts, we do **not** decrement `stockOnHand` immediately; instead, we atomically increment `reservedStock` **only if** `stockOnHand - reservedStock >= quantity`, and insert an `InventoryReservation` with a 15-minute `expiresAt`.
- When payment is `CAPTURED`, we commit the reservation: decrement both `stockOnHand` and `reservedStock` by `quantity`, and mark the reservation `COMMITTED`.
- If payment fails or the checkout expires, a cleanup job (or failure handler) decrements `reservedStock` and marks the reservation `EXPIRED` or `RELEASED`.

Because Prisma's `updateMany` cannot compare two fields (`stockOnHand - reservedStock >= qty`) in a single `where` clause on MongoDB, we execute a raw MongoDB `findAndModify` command via `prisma.$runCommandRaw` (or use optimistic concurrency with the `version` field and bounded retries). Using `$runCommandRaw` with `$expr` inside a transaction or directly on the collection guarantees single-document atomicity at the storage engine level:

```typescript
// src/inventory/inventory.service.ts
import { ConflictException, Injectable, Logger } from '@nestjs/common';
import { PrismaService } from '../prisma/prisma.service';
import { ReservationStatus } from '@prisma/client';

export interface ReservationItemInput {
  variantId: string;
  quantity: number;
}

@Injectable()
export class InventoryService {
  private readonly logger = new Logger(InventoryService.name);

  constructor(private readonly prisma: PrismaService) {}

  /**
   * Atomically reserves stock for all items in an order.
   * Uses optimistic concurrency on ProductVariant.version inside a MongoDB
   * replica-set transaction so partial reservations roll back cleanly.
   */
  async reserveForOrder(
    orderId: string,
    items: ReservationItemInput[],
    ttlMinutes = 15,
  ): Promise<void> {
    const expiresAt = new Date(Date.now() + ttlMinutes * 60_000);

    await this.prisma.$transaction(async (tx) => {
      for (const item of items) {
        if (item.quantity <= 0 || !Number.isInteger(item.quantity)) {
          throw new ConflictException(`Invalid quantity for variant ${item.variantId}`);
        }

        const variant = await tx.productVariant.findUnique({
          where: { id: item.variantId },
          select: {
            id: true,
            sku: true,
            stockOnHand: true,
            reservedStock: true,
            version: true,
          },
        });

        if (!variant) {
          throw new ConflictException(`Variant ${item.variantId} not found`);
        }

        const available = variant.stockOnHand - variant.reservedStock;
        if (available < item.quantity) {
          throw new ConflictException(
            `Insufficient stock for SKU ${variant.sku}: requested ${item.quantity}, available ${available}`,
          );
        }

        // Conditional update: fails if another transaction modified `version` concurrently
        const updated = await tx.productVariant.updateMany({
          where: {
            id: item.variantId,
            version: variant.version,
          },
          data: {
            reservedStock: { increment: item.quantity },
            version: { increment: 1 },
          },
        });

        if (updated.count === 0) {
          throw new ConflictException(
            `Concurrent inventory modification detected for SKU ${variant.sku}. Please retry.`,
          );
        }

        await tx.inventoryReservation.create({
          data: {
            orderId,
            variantId: item.variantId,
            quantity: item.quantity,
            status: ReservationStatus.ACTIVE,
            expiresAt,
          },
        });
      }
    });
  }

  /**
   * Called when payment is CAPTURED. Converts active reservations into
   * permanent stock deductions. Idempotent if already committed.
   */
  async commitReservations(orderId: string): Promise<void> {
    await this.prisma.$transaction(async (tx) => {
      const reservations = await tx.inventoryReservation.findMany({
        where: { orderId, status: ReservationStatus.ACTIVE },
      });

      for (const res of reservations) {
        const transitioned = await tx.inventoryReservation.updateMany({
          where: { id: res.id, status: ReservationStatus.ACTIVE },
          data: { status: ReservationStatus.COMMITTED },
        });

        if (transitioned.count === 0) continue;

        await tx.productVariant.update({
          where: { id: res.variantId },
          data: {
            stockOnHand: { decrement: res.quantity },
            reservedStock: { decrement: res.quantity },
            version: { increment: 1 },
          },
        });
      }
    });
  }

  /**
   * Releases active reservations on payment failure, cancellation, or expiration.
   */
  async releaseReservations(
    orderId: string,
    targetStatus: 'RELEASED' | 'EXPIRED' = 'RELEASED',
  ): Promise<void> {
    await this.prisma.$transaction(async (tx) => {
      const reservations = await tx.inventoryReservation.findMany({
        where: { orderId, status: ReservationStatus.ACTIVE },
      });

      for (const res of reservations) {
        const transitioned = await tx.inventoryReservation.updateMany({
          where: { id: res.id, status: ReservationStatus.ACTIVE },
          data: { status: targetStatus },
        });

        if (transitioned.count === 0) continue;

        await tx.productVariant.update({
          where: { id: res.variantId },
          data: {
            reservedStock: { decrement: res.quantity },
            version: { increment: 1 },
          },
        });
      }
    });
    this.logger.log(`Released reservations for order ${orderId} -> ${targetStatus}`);
  }
}
```

If two checkout requests collide on the same `ProductVariant`, MongoDB's wiredTiger write-conflict detection or the `version` check causes one of them to fail cleanly with `ConflictException` (which can be wrapped in an exponential-backoff retry of 2–3 attempts for transient version conflicts, or surfaced as "Out of Stock" when `available < item.quantity`).

---

## 2. Dual-Gateway Abstraction Layer in NestJS

Supporting both Stripe and Razorpay introduces architectural friction because their API models, client-side handoffs, and regional payment methods differ fundamentally.

| Dimension | Stripe | Razorpay |
| :--- | :--- | :--- |
| **Primary Checkout Object** | `PaymentIntent` (`pi_...`) | `Order` (`order_...`) |
| **Client Handoff Token** | `client_secret` passed to Stripe Elements / Payment Element | `order_id` + `key_id` passed to Razorpay Checkout JS |
| **Synchronous Client Verification** | Optional; `PaymentIntent` status polled or confirmed via webhook | Returns `razorpay_order_id`, `razorpay_payment_id`, `razorpay_signature` to frontend for server verification |
| **Currency Support** | 135+ currencies; strong multi-currency settlement | INR-native; international currencies require explicit activation |
| **Regional Payment Methods** | Cards, Apple/Google Pay, SEPA, Klarna, ACH | UPI (Intent & Collect), RuPay, Netbanking, Wallets, EMI, Cards |
| **Webhook Signature Header** | `Stripe-Signature` (timestamp `t=` + HMAC `v1=`) | `X-Razorpay-Signature` (hex HMAC-SHA256 of raw body) |
| **Webhook Event ID Header/Field** | `event.id` (`evt_...`) in JSON body | `x-razorpay-event-id` HTTP header (and `payload.payment.entity.id` + `event`) |
| **Outbound Idempotency** | `Idempotency-Key` HTTP header (24h TTL) | `receipt` field + internal `PaymentAttempt.idempotencyKey` |

If `OrdersService` imports `Stripe` or `Razorpay` SDK types directly, your business logic becomes tightly coupled to gateway quirks. Instead, we isolate both behind a **Strategy + Factory** abstraction in a dedicated `PaymentsModule`.

### 2.1 Defining the `PaymentProvider` Interface & Canonical Types

Every gateway adapter must translate provider-specific concepts into canonical domain types understood by `OrdersService`.

```typescript
// src/payments/interfaces/payment-provider.interface.ts
import { Currency, OrderStatus, PaymentGateway } from '@prisma/client';

export interface CreatePaymentSessionInput {
  orderId: string;
  orderNumber: string;
  amount: number; // Integer minor units
  currency: Currency;
  customerEmail: string;
  idempotencyKey: string;
  metadata?: Record<string, string>;
}

export interface NormalizedPaymentSession {
  gateway: PaymentGateway;
  gatewayOrderId: string; // Stripe pi_... or Razorpay order_...
  clientToken: string;    // Stripe client_secret or Razorpay order_id
  publicKey: string;      // Publishable key for frontend SDK initialization
  amount: number;
  currency: Currency;
  expiresAt?: Date;
}

export interface NormalizedWebhookEvent {
  gateway: PaymentGateway;
  eventId: string;
  eventType: string;
  gatewayOrderId?: string;
  gatewayPaymentId?: string;
  internalOrderId?: string;
  targetStatus?: OrderStatus;
  amount?: number;
  currency?: Currency;
  failureReason?: string;
  rawPayload: unknown;
}

export interface RefundInput {
  gatewayOrderId: string;
  gatewayPaymentId: string;
  amount: number; // Minor units (supports partial refunds)
  reason?: string;
  idempotencyKey: string;
}

export interface NormalizedRefundResult {
  gatewayRefundId: string;
  status: 'PENDING' | 'SUCCEEDED' | 'FAILED';
  amount: number;
}

export interface GatewayPaymentSnapshot {
  gatewayOrderId: string;
  gatewayPaymentId?: string;
  mappedStatus: OrderStatus;
  amountCaptured: number;
  amountRefunded: number;
}

export interface PaymentProvider {
  readonly gateway: PaymentGateway;

  createPaymentSession(
    input: CreatePaymentSessionInput,
  ): Promise<NormalizedPaymentSession>;

  verifyAndParseWebhook(
    rawBody: Buffer,
    headers: Record<string, string | string[] | undefined>,
  ): NormalizedWebhookEvent;

  verifyClientCallback?(payload: Record<string, string>): boolean;

  refund(input: RefundInput): Promise<NormalizedRefundResult>;

  fetchRemoteStatus(gatewayOrderId: string): Promise<GatewayPaymentSnapshot>;
}
```

### 2.2 Implementing the Stripe and Razorpay Strategies

#### Stripe Strategy (`StripePaymentProvider`)

Stripe's `PaymentIntent` maps cleanly to our session model. Passing `automatic_payment_methods: { enabled: true }` lets Stripe dynamically present cards, Apple Pay, or regional European methods, while `metadata.internalOrderId` ensures every webhook carries a back-reference to our MongoDB `Order._id`.

```typescript
// src/payments/providers/stripe.provider.ts
import { Injectable, UnauthorizedException } from '@nestjs/common';
import { ConfigService } from '@nestjs/config';
import { Currency, OrderStatus, PaymentGateway } from '@prisma/client';
import Stripe from 'stripe';
import {
  CreatePaymentSessionInput,
  GatewayPaymentSnapshot,
  NormalizedPaymentSession,
  NormalizedRefundResult,
  NormalizedWebhookEvent,
  PaymentProvider,
  RefundInput,
} from '../interfaces/payment-provider.interface';

@Injectable()
export class StripePaymentProvider implements PaymentProvider {
  readonly gateway = PaymentGateway.STRIPE;
  private readonly stripe: Stripe;
  private readonly webhookSecrets: string[];
  private readonly publicKey: string;

  constructor(private readonly config: ConfigService) {
    this.stripe = new Stripe(this.config.getOrThrow<string>('STRIPE_SECRET_KEY'), {
      apiVersion: '2025-02-24.acacia',
      maxNetworkRetries: 2,
    });
    // Support comma-separated secrets for zero-downtime secret rotation
    this.webhookSecrets = this.config
      .getOrThrow<string>('STRIPE_WEBHOOK_SECRET')
      .split(',')
      .map((s) => s.trim())
      .filter(Boolean);
    this.publicKey = this.config.getOrThrow<string>('STRIPE_PUBLISHABLE_KEY');
  }

  async createPaymentSession(
    input: CreatePaymentSessionInput,
  ): Promise<NormalizedPaymentSession> {
    const intent = await this.stripe.paymentIntents.create(
      {
        amount: input.amount,
        currency: input.currency.toLowerCase(),
        receipt_email: input.customerEmail,
        automatic_payment_methods: { enabled: true },
        metadata: {
          internalOrderId: input.orderId,
          orderNumber: input.orderNumber,
          ...input.metadata,
        },
      },
      {
        idempotencyKey: input.idempotencyKey,
      },
    );

    if (!intent.client_secret) {
      throw new Error(`Stripe PaymentIntent ${intent.id} missing client_secret`);
    }

    return {
      gateway: this.gateway,
      gatewayOrderId: intent.id,
      clientToken: intent.client_secret,
      publicKey: this.publicKey,
      amount: input.amount,
      currency: input.currency,
    };
  }

  verifyAndParseWebhook(
    rawBody: Buffer,
    headers: Record<string, string | string[] | undefined>,
  ): NormalizedWebhookEvent {
    const signatureHeader = headers['stripe-signature'];
    const signature = Array.isArray(signatureHeader)
      ? signatureHeader[0]
      : signatureHeader;

    if (!signature) {
      throw new UnauthorizedException('Missing Stripe-Signature header');
    }

    let event: Stripe.Event | undefined;
    for (const secret of this.webhookSecrets) {
      try {
        event = this.stripe.webhooks.constructEvent(rawBody, signature, secret);
        break;
      } catch {
        // Try next secret during rotation window
      }
    }

    if (!event) {
      throw new UnauthorizedException('Invalid Stripe webhook signature');
    }

    return this.normalizeEvent(event);
  }

  private normalizeEvent(event: Stripe.Event): NormalizedWebhookEvent {
    const base: NormalizedWebhookEvent = {
      gateway: this.gateway,
      eventId: event.id,
      eventType: event.type,
      rawPayload: event,
    };

    switch (event.type) {
      case 'payment_intent.succeeded': {
        const pi = event.data.object as Stripe.PaymentIntent;
        return {
          ...base,
          gatewayOrderId: pi.id,
          gatewayPaymentId:
            typeof pi.latest_charge === 'string' ? pi.latest_charge : pi.latest_charge?.id,
          internalOrderId: pi.metadata?.internalOrderId,
          targetStatus: OrderStatus.CAPTURED,
          amount: pi.amount_received,
          currency: pi.currency.toUpperCase() as Currency,
        };
      }
      case 'payment_intent.requires_action': {
        const pi = event.data.object as Stripe.PaymentIntent;
        return {
          ...base,
          gatewayOrderId: pi.id,
          internalOrderId: pi.metadata?.internalOrderId,
          targetStatus: OrderStatus.REQUIRES_ACTION,
        };
      }
      case 'payment_intent.payment_failed': {
        const pi = event.data.object as Stripe.PaymentIntent;
        return {
          ...base,
          gatewayOrderId: pi.id,
          internalOrderId: pi.metadata?.internalOrderId,
          targetStatus: OrderStatus.FAILED,
          failureReason: pi.last_payment_error?.message ?? 'Payment failed',
        };
      }
      case 'charge.refunded': {
        const charge = event.data.object as Stripe.Charge;
        const isFullRefund = charge.amount_refunded >= charge.amount;
        return {
          ...base,
          gatewayOrderId:
            typeof charge.payment_intent === 'string'
              ? charge.payment_intent
              : charge.payment_intent?.id,
          gatewayPaymentId: charge.id,
          internalOrderId: charge.metadata?.internalOrderId,
          targetStatus: isFullRefund
            ? OrderStatus.REFUNDED
            : OrderStatus.PARTIALLY_REFUNDED,
          amount: charge.amount_refunded,
        };
      }
      case 'charge.dispute.created': {
        const dispute = event.data.object as Stripe.Dispute;
        return {
          ...base,
          gatewayOrderId:
            typeof dispute.payment_intent === 'string'
              ? dispute.payment_intent
              : dispute.payment_intent?.id,
          gatewayPaymentId:
            typeof dispute.charge === 'string' ? dispute.charge : dispute.charge?.id,
          targetStatus: OrderStatus.DISPUTED,
          amount: dispute.amount,
        };
      }
      default:
        return base;
    }
  }

  async refund(input: RefundInput): Promise<NormalizedRefundResult> {
    const refund = await this.stripe.refunds.create(
      {
        payment_intent: input.gatewayOrderId,
        amount: input.amount,
        reason: 'requested_by_customer',
      },
      { idempotencyKey: input.idempotencyKey },
    );

    return {
      gatewayRefundId: refund.id,
      status: refund.status === 'succeeded' ? 'SUCCEEDED' : 'PENDING',
      amount: refund.amount,
    };
  }

  async fetchRemoteStatus(gatewayOrderId: string): Promise<GatewayPaymentSnapshot> {
    const pi = await this.stripe.paymentIntents.retrieve(gatewayOrderId, {
      expand: ['latest_charge'],
    });
    const charge =
      typeof pi.latest_charge === 'object' ? pi.latest_charge : undefined;

    let mappedStatus: OrderStatus = OrderStatus.PENDING;
    if (pi.status === 'succeeded') {
      const refunded = charge?.amount_refunded ?? 0;
      if (refunded > 0 && refunded >= pi.amount) mappedStatus = OrderStatus.REFUNDED;
      else if (refunded > 0) mappedStatus = OrderStatus.PARTIALLY_REFUNDED;
      else mappedStatus = OrderStatus.CAPTURED;
    } else if (pi.status === 'requires_action') {
      mappedStatus = OrderStatus.REQUIRES_ACTION;
    } else if (pi.status === 'requires_capture') {
      mappedStatus = OrderStatus.AUTHORIZED;
    } else if (pi.status === 'canceled') {
      mappedStatus = OrderStatus.CANCELLED;
    }

    return {
      gatewayOrderId: pi.id,
      gatewayPaymentId: charge?.id,
      mappedStatus,
      amountCaptured: pi.amount_received,
      amountRefunded: charge?.amount_refunded ?? 0,
    };
  }
}
```

#### Razorpay Strategy (`RazorpayPaymentProvider`)

Razorpay requires creating an `Order` first (`orders.create`), passing `payment_capture: 1` (or `true`) for auto-capture—or `0` if you explicitly want a two-step authorize-then-capture flow. Note that Razorpay's `notes` object is returned inside webhook entities, which we use to carry `internalOrderId`.

```typescript
// src/payments/providers/razorpay.provider.ts
import { Injectable, UnauthorizedException } from '@nestjs/common';
import { ConfigService } from '@nestjs/config';
import { Currency, OrderStatus, PaymentGateway } from '@prisma/client';
import * as crypto from 'crypto';
import Razorpay from 'razorpay';
import {
  CreatePaymentSessionInput,
  GatewayPaymentSnapshot,
  NormalizedPaymentSession,
  NormalizedRefundResult,
  NormalizedWebhookEvent,
  PaymentProvider,
  RefundInput,
} from '../interfaces/payment-provider.interface';

@Injectable()
export class RazorpayPaymentProvider implements PaymentProvider {
  readonly gateway = PaymentGateway.RAZORPAY;
  private readonly client: Razorpay;
  private readonly keyId: string;
  private readonly keySecret: string;
  private readonly webhookSecret: string;

  constructor(private readonly config: ConfigService) {
    this.keyId = this.config.getOrThrow<string>('RAZORPAY_KEY_ID');
    this.keySecret = this.config.getOrThrow<string>('RAZORPAY_KEY_SECRET');
    this.webhookSecret = this.config.getOrThrow<string>('RAZORPAY_WEBHOOK_SECRET');
    this.client = new Razorpay({
      key_id: this.keyId,
      key_secret: this.keySecret,
    });
  }

  async createPaymentSession(
    input: CreatePaymentSessionInput,
  ): Promise<NormalizedPaymentSession> {
    const rzpOrder = await this.client.orders.create({
      amount: input.amount, // Minor units (paise for INR)
      currency: input.currency,
      receipt: input.orderNumber,
      notes: {
        internalOrderId: input.orderId,
        orderNumber: input.orderNumber,
        idempotencyKey: input.idempotencyKey,
      },
    });

    return {
      gateway: this.gateway,
      gatewayOrderId: rzpOrder.id,
      clientToken: rzpOrder.id, // Frontend opens Razorpay modal with this order_id
      publicKey: this.keyId,
      amount: Number(rzpOrder.amount),
      currency: input.currency,
    };
  }

  verifyAndParseWebhook(
    rawBody: Buffer,
    headers: Record<string, string | string[] | undefined>,
  ): NormalizedWebhookEvent {
    const sigHeader = headers['x-razorpay-signature'];
    const signature = Array.isArray(sigHeader) ? sigHeader[0] : sigHeader;

    if (!signature) {
      throw new UnauthorizedException('Missing X-Razorpay-Signature header');
    }

    const expected = crypto
      .createHmac('sha256', this.webhookSecret)
      .update(rawBody)
      .digest('hex');

    if (!this.timingSafeHexEqual(expected, signature)) {
      throw new UnauthorizedException('Invalid Razorpay webhook signature');
    }

    const payload = JSON.parse(rawBody.toString('utf8'));
    const eventIdHeader = headers['x-razorpay-event-id'];
    const headerEventId = Array.isArray(eventIdHeader)
      ? eventIdHeader[0]
      : eventIdHeader;

    // Fallback deterministic ID if x-razorpay-event-id is absent in older test payloads
    const paymentEntity = payload?.payload?.payment?.entity;
    const refundEntity = payload?.payload?.refund?.entity;
    const disputeEntity = payload?.payload?.dispute?.entity;
    const entityId =
      paymentEntity?.id ?? refundEntity?.id ?? disputeEntity?.id ?? 'unknown';

    const eventId = headerEventId ?? `${payload.event}:${entityId}:${payload.created_at}`;

    return this.normalizeEvent(eventId, payload);
  }

  /**
   * Verifies the synchronous callback signature returned to the browser
   * after UPI/Card completion before webhook arrival.
   */
  verifyClientCallback(payload: Record<string, string>): boolean {
    const { razorpay_order_id, razorpay_payment_id, razorpay_signature } = payload;
    if (!razorpay_order_id || !razorpay_payment_id || !razorpay_signature) {
      return false;
    }

    const expected = crypto
      .createHmac('sha256', this.keySecret)
      .update(`${razorpay_order_id}|${razorpay_payment_id}`)
      .digest('hex');

    return this.timingSafeHexEqual(expected, razorpay_signature);
  }

  private normalizeEvent(eventId: string, payload: any): NormalizedWebhookEvent {
    const eventType: string = payload.event;
    const payment = payload?.payload?.payment?.entity;
    const refund = payload?.payload?.refund?.entity;
    const dispute = payload?.payload?.dispute?.entity;

    const base: NormalizedWebhookEvent = {
      gateway: this.gateway,
      eventId,
      eventType,
      rawPayload: payload,
    };

    switch (eventType) {
      case 'payment.authorized':
        return {
          ...base,
          gatewayOrderId: payment?.order_id,
          gatewayPaymentId: payment?.id,
          internalOrderId: payment?.notes?.internalOrderId,
          targetStatus: OrderStatus.AUTHORIZED,
          amount: payment?.amount,
          currency: payment?.currency as Currency,
        };
      case 'payment.captured':
      case 'order.paid':
        return {
          ...base,
          gatewayOrderId: payment?.order_id ?? payload?.payload?.order?.entity?.id,
          gatewayPaymentId: payment?.id,
          internalOrderId:
            payment?.notes?.internalOrderId ??
            payload?.payload?.order?.entity?.notes?.internalOrderId,
          targetStatus: OrderStatus.CAPTURED,
          amount: payment?.amount,
          currency: payment?.currency as Currency,
        };
      case 'payment.failed':
        return {
          ...base,
          gatewayOrderId: payment?.order_id,
          gatewayPaymentId: payment?.id,
          internalOrderId: payment?.notes?.internalOrderId,
          targetStatus: OrderStatus.FAILED,
          failureReason: payment?.error_description ?? payment?.error_reason ?? 'Payment failed',
        };
      case 'refund.processed':
        return {
          ...base,
          gatewayPaymentId: refund?.payment_id,
          targetStatus: OrderStatus.REFUNDED, // Refined in OrderStateService by comparing refundedAmount
          amount: refund?.amount,
        };
      case 'payment.dispute.created':
        return {
          ...base,
          gatewayPaymentId: dispute?.payment_id,
          targetStatus: OrderStatus.DISPUTED,
          amount: dispute?.amount,
        };
      default:
        return base;
    }
  }

  async refund(input: RefundInput): Promise<NormalizedRefundResult> {
    const refund = await this.client.payments.refund(input.gatewayPaymentId, {
      amount: input.amount,
      notes: {
        reason: input.reason ?? 'Customer requested refund',
        idempotencyKey: input.idempotencyKey,
      },
    });

    return {
      gatewayRefundId: refund.id,
      status: refund.status === 'processed' ? 'SUCCEEDED' : 'PENDING',
      amount: Number(refund.amount ?? input.amount),
    };
  }

  async fetchRemoteStatus(gatewayOrderId: string): Promise<GatewayPaymentSnapshot> {
    const order = await this.client.orders.fetch(gatewayOrderId);
    const payments = await this.client.orders.fetchPayments(gatewayOrderId);
    const captured = payments.items.find((p: any) => p.status === 'captured');
    const authorized = payments.items.find((p: any) => p.status === 'authorized');

    let mappedStatus: OrderStatus = OrderStatus.PENDING;
    if (order.status === 'paid' || captured) {
      const refunded = Number(captured?.amount_refunded ?? 0);
      const paid = Number(captured?.amount ?? order.amount_paid ?? 0);
      if (refunded > 0 && refunded >= paid) mappedStatus = OrderStatus.REFUNDED;
      else if (refunded > 0) mappedStatus = OrderStatus.PARTIALLY_REFUNDED;
      else mappedStatus = OrderStatus.CAPTURED;
    } else if (authorized) {
      mappedStatus = OrderStatus.AUTHORIZED;
    }

    return {
      gatewayOrderId: order.id,
      gatewayPaymentId: captured?.id ?? authorized?.id,
      mappedStatus,
      amountCaptured: Number(order.amount_paid ?? 0),
      amountRefunded: Number(captured?.amount_refunded ?? 0),
    };
  }

  private timingSafeHexEqual(a: string, b: string): boolean {
    const bufA = Buffer.from(a, 'utf8');
    const bufB = Buffer.from(b, 'utf8');
    if (bufA.length !== bufB.length) return false;
    return crypto.timingSafeEqual(bufA, bufB);
  }
}
```

### 2.3 Factory & Regional Gateway Routing

A `PaymentProviderFactory` resolves the right strategy at runtime. Routing rules typically consider **currency**, **billing country**, and **user-selected method** (e.g., UPI is exclusively Razorpay; USD/EUR/GBP cards route to Stripe).

```typescript
// src/payments/payment-provider.factory.ts
import { BadRequestException, Injectable } from '@nestjs/common';
import { Currency, PaymentGateway } from '@prisma/client';
import { PaymentProvider } from './interfaces/payment-provider.interface';
import { StripePaymentProvider } from './providers/stripe.provider';
import { RazorpayPaymentProvider } from './providers/razorpay.provider';

@Injectable()
export class PaymentProviderFactory {
  private readonly providers: Map<PaymentGateway, PaymentProvider>;

  constructor(
    stripeProvider: StripePaymentProvider,
    razorpayProvider: RazorpayPaymentProvider,
  ) {
    this.providers = new Map<PaymentGateway, PaymentProvider>([
      [PaymentGateway.STRIPE, stripeProvider],
      [PaymentGateway.RAZORPAY, razorpayProvider],
    ]);
  }

  getProvider(gateway: PaymentGateway): PaymentProvider {
    const provider = this.providers.get(gateway);
    if (!provider) {
      throw new BadRequestException(`Unsupported payment gateway: ${gateway}`);
    }
    return provider;
  }

  /**
   * Deterministic routing: INR transactions default to Razorpay (UPI/local cards),
   * while international currencies route to Stripe unless overridden.
   */
  selectGateway(currency: Currency, preferredGateway?: PaymentGateway): PaymentGateway {
    if (preferredGateway) {
      if (currency === Currency.INR && preferredGateway === PaymentGateway.RAZORPAY) {
        return PaymentGateway.RAZORPAY;
      }
      if (currency !== Currency.INR && preferredGateway === PaymentGateway.STRIPE) {
        return PaymentGateway.STRIPE;
      }
    }

    return currency === Currency.INR
      ? PaymentGateway.RAZORPAY
      : PaymentGateway.STRIPE;
  }
}
```

Notice how clean `CheckoutService` becomes: it calls `selectGateway`, persists a `PaymentAttempt` with a deterministic `idempotencyKey` (such as `checkout:${orderId}:attempt:${attemptNumber}`), and invokes `provider.createPaymentSession(...)`. If the network drops between our server and Stripe, retrying with the same `idempotencyKey` returns the exact same `PaymentIntent` without double-charging or creating orphan intents.

---

## 3. Cryptographic Webhook Verification & Idempotency

Webhooks are the source of truth in payment systems. A customer's browser can close, lose Wi-Fi, or crash immediately after completing a 3D Secure challenge or UPI PIN entry—meaning the frontend callback URL may never fire. Conversely, payment gateways guarantee **at-least-once** webhook delivery: if your server takes longer than 3–5 seconds to respond or returns a `500`, Stripe and Razorpay will retry the same event repeatedly over hours or days.

### 3.1 The Raw Body Trap in NestJS

By default, NestJS (via Express) registers `express.json()`, which parses the incoming JSON stream into `req.body` and discards the raw byte buffer. If you re-serialize `JSON.stringify(req.body)` to verify a webhook signature, **verification will fail** whenever key ordering, whitespace, or Unicode escaping differs from the exact bytes signed by Stripe or Razorpay.

Starting in NestJS 9+, you can preserve `req.rawBody` natively in `main.ts` without breaking JSON parsing for other routes:

```typescript
// src/main.ts
import { NestFactory } from '@nestjs/core';
import { AppModule } from './app.module';

async function bootstrap() {
  const app = await NestFactory.create(AppModule, {
    rawBody: true, // Populates req.rawBody as a Buffer on JSON requests
  });

  app.enableShutdownHooks();
  await app.listen(process.env.PORT || 3000);
}
bootstrap();
```

In your webhook controller, use `RawBodyRequest<Request>` from `@nestjs/common` and `express` `Request` to access `req.rawBody` safely. Note that webhook endpoints must **bypass** user-facing JWT authentication guards (since Stripe and Razorpay do not send user JWTs) and instead rely exclusively on cryptographic signature verification.

```typescript
// src/payments/webhooks.controller.ts
import {
  BadRequestException,
  Controller,
  Headers,
  HttpCode,
  HttpStatus,
  Param,
  Post,
  RawBodyRequest,
  Req,
} from '@nestjs/common';
import { PaymentGateway } from '@prisma/client';
import { Request } from 'express';
import { WebhookProcessorService } from './webhook-processor.service';

@Controller('webhooks/payments')
export class WebhooksController {
  constructor(private readonly webhookProcessor: WebhookProcessorService) {}

  @Post(':gateway')
  @HttpCode(HttpStatus.OK)
  async handleWebhook(
    @Param('gateway') gatewayParam: string,
    @Req() req: RawBodyRequest<Request>,
    @Headers() headers: Record<string, string | string[] | undefined>,
  ) {
    if (!req.rawBody) {
      throw new BadRequestException('Raw request body is required for signature verification');
    }

    const gateway = this.parseGateway(gatewayParam);
    await this.webhookProcessor.ingest(gateway, req.rawBody, headers);
    return { received: true };
  }

  private parseGateway(param: string): PaymentGateway {
    const normalized = param.toUpperCase();
    if (normalized === PaymentGateway.STRIPE) return PaymentGateway.STRIPE;
    if (normalized === PaymentGateway.RAZORPAY) return PaymentGateway.RAZORPAY;
    throw new BadRequestException(`Unknown webhook gateway: ${param}`);
  }
}
```

### 3.2 Deduplication with MongoDB Unique Indexes

Once `provider.verifyAndParseWebhook(rawBody, headers)` succeeds, we compute a SHA-256 hash of `rawBody` and attempt to insert a `WebhookEvent` document into MongoDB. Because `WebhookEvent` has `@@unique([gateway, eventId])`, MongoDB enforces **exactly-once ingestion** at the database level:

- If the insert succeeds, this worker owns processing for `(gateway, eventId)`.
- If MongoDB throws Prisma error `P2002` (unique constraint violation), another request already inserted this event:
  - If the existing record is `PROCESSED` or currently `PROCESSING`, we immediately return `200 OK` (idempotent ACK) so the gateway stops retrying.
  - If the existing record is `FAILED` (e.g., a transient database timeout occurred during an earlier attempt), we atomically claim it for retry by updating `status` from `FAILED` to `PROCESSING` and incrementing `attempts`.

```typescript
// src/payments/webhook-processor.service.ts
import { Injectable, Logger } from '@nestjs/common';
import { PaymentGateway, Prisma, WebhookStatus } from '@prisma/client';
import * as crypto from 'crypto';
import { PrismaService } from '../prisma/prisma.service';
import { PaymentProviderFactory } from './payment-provider.factory';
import { OrderStateService } from '../orders/order-state.service';

@Injectable()
export class WebhookProcessorService {
  private readonly logger = new Logger(WebhookProcessorService.name);

  constructor(
    private readonly prisma: PrismaService,
    private readonly providerFactory: PaymentProviderFactory,
    private readonly orderState: OrderStateService,
  ) {}

  async ingest(
    gateway: PaymentGateway,
    rawBody: Buffer,
    headers: Record<string, string | string[] | undefined>,
  ): Promise<void> {
    const provider = this.providerFactory.getProvider(gateway);
    const event = provider.verifyAndParseWebhook(rawBody, headers);
    const payloadHash = crypto.createHash('sha256').update(rawBody).digest('hex');

    const acquired = await this.acquireEventLock(
      gateway,
      event.eventId,
      event.eventType,
      payloadHash,
    );

    if (!acquired) {
      this.logger.debug(`Duplicate webhook ignored: ${gateway}:${event.eventId}`);
      return;
    }

    try {
      await this.orderState.applyWebhookEvent(event);

      await this.prisma.webhookEvent.update({
        where: { gateway_eventId: { gateway, eventId: event.eventId } },
        data: {
          status: WebhookStatus.PROCESSED,
          processedAt: new Date(),
          lastError: null,
        },
      });
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      this.logger.error(
        `Failed processing webhook ${gateway}:${event.eventId}: ${message}`,
      );

      await this.prisma.webhookEvent.update({
        where: { gateway_eventId: { gateway, eventId: event.eventId } },
        data: {
          status: WebhookStatus.FAILED,
          lastError: message.slice(0, 1000),
        },
      });

      // Re-throw so HTTP 500 is returned and gateway retries later
      throw error;
    }
  }

  private async acquireEventLock(
    gateway: PaymentGateway,
    eventId: string,
    eventType: string,
    payloadHash: string,
  ): Promise<boolean> {
    try {
      await this.prisma.webhookEvent.create({
        data: {
          gateway,
          eventId,
          eventType,
          payloadHash,
          status: WebhookStatus.PROCESSING,
        },
      });
      return true;
    } catch (err) {
      if (
        err instanceof Prisma.PrismaClientKnownRequestError &&
        err.code === 'P2002'
      ) {
        // Claim only if a previous attempt FAILED
        const reclaimed = await this.prisma.webhookEvent.updateMany({
          where: {
            gateway,
            eventId,
            status: WebhookStatus.FAILED,
          },
          data: {
            status: WebhookStatus.PROCESSING,
            attempts: { increment: 1 },
          },
        });
        return reclaimed.count > 0;
      }
      throw err;
    }
  }
}
```

This pattern eliminates race conditions when two identical webhooks arrive within milliseconds of each other: MongoDB's unique index guarantees only one `create` call succeeds, while the second hits `P2002`, sees `PROCESSING`, and exits cleanly with `200 OK`.

---

## 4. Order State Machine & Edge Cases

A payment lifecycle is not a simple `PENDING -> PAID` boolean toggle. Out-of-order webhooks (`payment.captured` arriving before `payment.authorized`), partial refunds, chargeback disputes, and expired checkouts require an explicit **finite state machine (FSM)** enforced in MongoDB.

### 4.1 Canonical State Transition Matrix

| Current State | Trigger / Event | Next State | Inventory & Financial Side Effects |
| :--- | :--- | :--- | :--- |
| `PENDING` | `requires_action` (3DS / UPI) | `REQUIRES_ACTION` | Keep reservation active; await user authentication |
| `PENDING` / `REQUIRES_ACTION` | `payment.authorized` | `AUTHORIZED` | Keep reservation active; ready for capture |
| `PENDING` / `REQUIRES_ACTION` / `AUTHORIZED` | `payment_intent.succeeded` / `payment.captured` | `CAPTURED` | Commit reservation (`stockOnHand -= qty`, `reservedStock -= qty`), enqueue invoice & email |
| `PENDING` / `REQUIRES_ACTION` / `AUTHORIZED` | `payment.failed` | `FAILED` | Release reservation (`reservedStock -= qty`) |
| `PENDING` / `REQUIRES_ACTION` | Checkout TTL exceeded (cron) | `EXPIRED` | Release reservation (`reservedStock -= qty`) |
| `CAPTURED` / `PARTIALLY_REFUNDED` | `refund` where `totalRefunded < totalAmount` | `PARTIALLY_REFUNDED` | Update `refundedAmount`; optionally trigger credit-note email |
| `CAPTURED` / `PARTIALLY_REFUNDED` | `refund` where `totalRefunded >= totalAmount` | `REFUNDED` | Update `refundedAmount`; trigger full-refund email |
| `CAPTURED` / `PARTIALLY_REFUNDED` | `dispute.created` | `DISPUTED` | Freeze fulfillment if unshipped; log evidence alert (do **not** auto-restore stock) |
| `DISPUTED` | `dispute.closed` (won) | `CHARGEBACK_WON` | Unfreeze financial hold; close audit case |
| `DISPUTED` | `dispute.closed` (lost) | `CHARGEBACK_LOST` | Record permanent loss in financial ledger |

### 4.2 Atomic State Transitions in MongoDB

Never read `order.status`, check it in JavaScript, and then call `prisma.order.update({ where: { id } })`. If two events arrive concurrently (for example, a reconciliation cron job and a delayed webhook), the second write could clobber a terminal state like `CAPTURED` back to `EXPIRED`.

Instead, enforce the transition **inside the MongoDB `where` predicate** using `updateMany` inside a `$transaction`:

```typescript
// src/orders/order-state.service.ts
import { Injectable, Logger } from '@nestjs/common';
import { Order, OrderStatus, OutboxStatus } from '@prisma/client';
import { PrismaService } from '../prisma/prisma.service';
import { InventoryService } from '../inventory/inventory.service';
import { NormalizedWebhookEvent } from '../payments/interfaces/payment-provider.interface';

const ALLOWED_TRANSITIONS: Record<OrderStatus, OrderStatus[]> = {
  PENDING: [
    OrderStatus.REQUIRES_ACTION,
    OrderStatus.AUTHORIZED,
    OrderStatus.CAPTURED,
    OrderStatus.FAILED,
    OrderStatus.EXPIRED,
    OrderStatus.CANCELLED,
  ],
  REQUIRES_ACTION: [
    OrderStatus.AUTHORIZED,
    OrderStatus.CAPTURED,
    OrderStatus.FAILED,
    OrderStatus.EXPIRED,
  ],
  AUTHORIZED: [OrderStatus.CAPTURED, OrderStatus.FAILED, OrderStatus.CANCELLED],
  CAPTURED: [
    OrderStatus.PARTIALLY_REFUNDED,
    OrderStatus.REFUNDED,
    OrderStatus.DISPUTED,
  ],
  PARTIALLY_REFUNDED: [
    OrderStatus.PARTIALLY_REFUNDED,
    OrderStatus.REFUNDED,
    OrderStatus.DISPUTED,
  ],
  DISPUTED: [OrderStatus.CHARGEBACK_WON, OrderStatus.CHARGEBACK_LOST],
  REFUNDED: [],
  CHARGEBACK_WON: [],
  CHARGEBACK_LOST: [],
  FAILED: [OrderStatus.CAPTURED], // Late capture recovery if user retried via gateway link
  EXPIRED: [OrderStatus.CAPTURED], // Late capture requires manual/automated review or fulfillment
  CANCELLED: [],
};

@Injectable()
export class OrderStateService {
  private readonly logger = new Logger(OrderStateService.name);

  constructor(
    private readonly prisma: PrismaService,
    private readonly inventory: InventoryService,
  ) {}

  async applyWebhookEvent(event: NormalizedWebhookEvent): Promise<void> {
    if (!event.targetStatus) {
      this.logger.debug(`Ignoring unhandled event type: ${event.eventType}`);
      return;
    }

    const order = await this.resolveOrder(event);
    if (!order) {
      this.logger.warn(
        `No matching order found for ${event.gateway} event ${event.eventId}`,
      );
      return;
    }

    // Refine refund target state for partial vs. full refunds
    let nextStatus = event.targetStatus;
    let nextRefundedAmount = order.refundedAmount;

    if (
      nextStatus === OrderStatus.REFUNDED ||
      nextStatus === OrderStatus.PARTIALLY_REFUNDED
    ) {
      const incomingRefund = event.amount ?? order.totalAmount;
      // Stripe sends cumulative amount_refunded; Razorpay sends individual refund amount
      nextRefundedAmount =
        event.gateway === 'STRIPE'
          ? incomingRefund
          : Math.min(order.totalAmount, order.refundedAmount + incomingRefund);

      nextStatus =
        nextRefundedAmount >= order.totalAmount
          ? OrderStatus.REFUNDED
          : OrderStatus.PARTIALLY_REFUNDED;
    }

    const allowedFrom = this.getAllowedSourceStates(nextStatus);
    if (allowedFrom.length === 0) return;

    // Perform atomic state transition + outbox enqueue in one transaction
    const transitioned = await this.prisma.$transaction(async (tx) => {
      const res = await tx.order.updateMany({
        where: {
          id: order.id,
          status: { in: allowedFrom },
        },
        data: {
          status: nextStatus,
          gatewayPaymentId: event.gatewayPaymentId ?? order.gatewayPaymentId,
          refundedAmount: nextRefundedAmount,
          paidAt: nextStatus === OrderStatus.CAPTURED ? new Date() : order.paidAt,
        },
      });

      if (res.count === 0) return false;

      if (nextStatus === OrderStatus.CAPTURED) {
        await tx.emailOutbox.upsert({
          where: {
            orderId_template: {
              orderId: order.id,
              template: 'ORDER_CONFIRMED_WITH_INVOICE',
            },
          },
          create: {
            orderId: order.id,
            recipient: order.customerEmail,
            template: 'ORDER_CONFIRMED_WITH_INVOICE',
            payload: { orderNumber: order.orderNumber },
            status: OutboxStatus.PENDING,
          },
          update: {}, // Already queued; no-op
        });
      }

      return true;
    });

    if (!transitioned) {
      this.logger.warn(
        `Ignored invalid/stale transition for order ${order.orderNumber}: ${order.status} -> ${nextStatus}`,
      );
      return;
    }

    // Inventory side effects
    if (nextStatus === OrderStatus.CAPTURED) {
      await this.inventory.commitReservations(order.id);
    } else if (nextStatus === OrderStatus.FAILED) {
      await this.inventory.releaseReservations(order.id, 'RELEASED');
    }
  }

  private async resolveOrder(event: NormalizedWebhookEvent): Promise<Order | null> {
    if (event.internalOrderId) {
      const byId = await this.prisma.order.findUnique({
        where: { id: event.internalOrderId },
      });
      if (byId) return byId;
    }

    if (event.gatewayOrderId) {
      const byGatewayOrder = await this.prisma.order.findFirst({
        where: { gateway: event.gateway, gatewayOrderId: event.gatewayOrderId },
      });
      if (byGatewayOrder) return byGatewayOrder;
    }

    if (event.gatewayPaymentId) {
      return this.prisma.order.findFirst({
        where: { gateway: event.gateway, gatewayPaymentId: event.gatewayPaymentId },
      });
    }

    return null;
  }

  private getAllowedSourceStates(target: OrderStatus): OrderStatus[] {
    return (Object.keys(ALLOWED_TRANSITIONS) as OrderStatus[]).filter((from) =>
      ALLOWED_TRANSITIONS[from].includes(target),
    );
  }
}
```

### 4.3 Handling Edge Cases: Partial Refunds, Disputes, and Reconciliation Crons

1. **Late Captures on `EXPIRED` Orders**: Suppose a user opens a Razorpay UPI intent or Stripe 3DS prompt, walks away for 20 minutes (our 15-minute expiration cron marks the order `EXPIRED` and releases `reservedStock`), and then completes the payment. Notice `EXPIRED -> CAPTURED` is permitted in `ALLOWED_TRANSITIONS` so we never silently lose track of real money collected! However, if `commitReservations` finds no `ACTIVE` reservation, your fulfillment pipeline should flag the order for stock re-verification or automatic refund if inventory is now zero.
2. **Disputes and Chargebacks**: When `charge.dispute.created` or `payment.dispute.created` arrives, **do not** restore inventory automatically—the customer still physically possesses the item (or it is in transit). Instead, transition the order to `DISPUTED`, halt shipment if `LABEL_PENDING`, and notify operations so they can upload tracking proof and the generated PDF invoice as chargeback evidence.
3. **Reconciliation Cron Jobs for Missed Webhooks**: Even with 99.99% webhook reliability, deployments, DNS blips, or misconfigured secrets can cause missed events. A scheduled reconciliation job using `@nestjs/schedule` polls Stripe/Razorpay for any `PENDING`, `REQUIRES_ACTION`, or `AUTHORIZED` order older than 5 minutes, and expires stale orders whose `expiresAt` has passed without remote payment.

```typescript
// src/orders/reconciliation.cron.ts
import { Injectable, Logger } from '@nestjs/common';
import { Cron, CronExpression } from '@nestjs/schedule';
import { OrderStatus } from '@prisma/client';
import { PrismaService } from '../prisma/prisma.service';
import { PaymentProviderFactory } from '../payments/payment-provider.factory';
import { OrderStateService } from './order-state.service';
import { InventoryService } from '../inventory/inventory.service';

@Injectable()
export class ReconciliationCron {
  private readonly logger = new Logger(ReconciliationCron.name);

  constructor(
    private readonly prisma: PrismaService,
    private readonly providerFactory: PaymentProviderFactory,
    private readonly orderState: OrderStateService,
    private readonly inventory: InventoryService,
  ) {}

  @Cron(CronExpression.EVERY_5_MINUTES)
  async reconcileStuckOrders(): Promise<void> {
    const fiveMinutesAgo = new Date(Date.now() - 5 * 60_000);

    const candidates = await this.prisma.order.findMany({
      where: {
        status: {
          in: [OrderStatus.PENDING, OrderStatus.REQUIRES_ACTION, OrderStatus.AUTHORIZED],
        },
        updatedAt: { lt: fiveMinutesAgo },
        gateway: { not: null },
        gatewayOrderId: { not: null },
      },
      take: 50,
      orderBy: { updatedAt: 'asc' },
    });

    for (const order of candidates) {
      if (!order.gateway || !order.gatewayOrderId) continue;

      try {
        const provider = this.providerFactory.getProvider(order.gateway);
        const remote = await provider.fetchRemoteStatus(order.gatewayOrderId);

        if (remote.mappedStatus !== order.status) {
          this.logger.warn(
            `Reconciling order ${order.orderNumber}: local=${order.status} remote=${remote.mappedStatus}`,
          );
          await this.orderState.applyWebhookEvent({
            gateway: order.gateway,
            eventId: `reconcile:${order.gatewayOrderId}:${remote.mappedStatus}`,
            eventType: 'reconciliation.sync',
            gatewayOrderId: order.gatewayOrderId,
            gatewayPaymentId: remote.gatewayPaymentId,
            internalOrderId: order.id,
            targetStatus: remote.mappedStatus,
            amount: remote.amountCaptured,
            rawPayload: remote,
          });
          continue;
        }

        // If still unpaid past expiration, expire order and release stock
        if (order.expiresAt < new Date() && order.status !== OrderStatus.AUTHORIZED) {
          const expired = await this.prisma.order.updateMany({
            where: {
              id: order.id,
              status: { in: [OrderStatus.PENDING, OrderStatus.REQUIRES_ACTION] },
            },
            data: { status: OrderStatus.EXPIRED },
          });
          if (expired.count > 0) {
            await this.inventory.releaseReservations(order.id, 'EXPIRED');
          }
        }
      } catch (err) {
        this.logger.error(
          `Reconciliation failed for order ${order.orderNumber}: ${
            err instanceof Error ? err.message : String(err)
          }`,
        );
      }
    }
  }
}
```

If you run multiple NestJS replicas in production, guard `reconcileStuckOrders()` with a distributed lease (e.g., a MongoDB `CronLock` document with `{ _id: 'reconcile_orders', lockedUntil: Date }` updated via `findOneAndUpdate`) so two instances never poll the same orders simultaneously.

---

## 5. Post-Payment Automation Pipeline

Once an order transitions to `CAPTURED`, a cascade of slow, failure-prone I/O tasks needs to happen:

1. Creating a `Shipment` record with a verifiable tracking QR token.
2. Rendering a tax-compliant PDF invoice with line-item snapshots, gateway transaction IDs, and the embedded QR code.
3. Uploading the PDF to S3-compatible object storage (e.g., Cloudflare R2 or AWS S3).
4. Sending a transactional confirmation email with the invoice attached or linked via a short-lived pre-signed URL.

**Never execute these steps inside the webhook HTTP handler.** Rendering PDFs and talking to SMTP/SES APIs can easily take 1–4 seconds—pushing you dangerously close to Stripe's and Razorpay's webhook timeout thresholds. Instead, notice how `OrderStateService` atomically wrote an `EmailOutbox` record inside the same MongoDB transaction that marked the order `CAPTURED`. This is the **Transactional Outbox Pattern**.

### 5.1 Generating PDF Invoices with Embedded Tracking QR Codes

For server-side PDF generation in Node.js/NestJS, you have two main choices: **Puppeteer/Playwright** (HTML-to-PDF) or **PDFKit** (programmatic vector drawing). While HTML templates are convenient, running headless Chromium inside a container consumes 300–600 MB of RAM per worker and introduces cold-start latency. **PDFKit** streams directly to a `Buffer` in ~15–30 milliseconds with negligible memory overhead, making it ideal for high-throughput e-commerce pipelines.

Before rendering the PDF, we generate a **verifiable QR code** using the `qrcode` library. Rather than encoding just a guessable order number (`ORD-2026-000142`), we sign a tracking token with HMAC-SHA256 (or generate a 128-bit random `qrToken` stored in `Shipment`) and encode a verification URL:

`https://store.example.com/track/ORD-2026-000142?token=<hmac_or_random_token>`

Warehouse scanners and customers scanning the printed or digital invoice QR code can verify shipment authenticity without exposing sequential order IDs to enumeration attacks.

```typescript
// src/invoices/invoice-generator.service.ts
import { Injectable } from '@nestjs/common';
import { Order, Shipment } from '@prisma/client';
import * as crypto from 'crypto';
import PDFDocument from 'pdfkit';
import * as QRCode from 'qrcode';
import { formatMinorUnits } from '../common/money.util';

export interface GeneratedInvoicePdf {
  buffer: Buffer;
  sha256: string;
  invoiceNumber: string;
}

@Injectable()
export class InvoiceGeneratorService {
  async generate(
    order: Order,
    shipment: Shipment,
  ): Promise<GeneratedInvoicePdf> {
    const invoiceNumber = order.orderNumber.replace(/^ORD-/, 'INV-');
    const qrBuffer = await QRCode.toBuffer(shipment.trackingUrl, {
      errorCorrectionLevel: 'M',
      margin: 1,
      width: 140,
    });

    const buffer = await this.renderPdf(order, shipment, invoiceNumber, qrBuffer);
    const sha256 = crypto.createHash('sha256').update(buffer).digest('hex');

    return { buffer, sha256, invoiceNumber };
  }

  private renderPdf(
    order: Order,
    shipment: Shipment,
    invoiceNumber: string,
    qrBuffer: Buffer,
  ): Promise<Buffer> {
    return new Promise((resolve, reject) => {
      const doc = new PDFDocument({ size: 'A4', margin: 48 });
      const chunks: Buffer[] = [];

      doc.on('data', (chunk: Buffer) => chunks.push(chunk));
      doc.on('end', () => resolve(Buffer.concat(chunks)));
      doc.on('error', reject);

      // Header
      doc
        .fontSize(20)
        .font('Helvetica-Bold')
        .text('TAX INVOICE', 48, 48)
        .fontSize(10)
        .font('Helvetica')
        .text(`Invoice #: ${invoiceNumber}`, 48, 76)
        .text(`Order #: ${order.orderNumber}`, 48, 90)
        .text(
          `Paid At: ${(order.paidAt ?? order.createdAt).toISOString().slice(0, 10)}`,
          48,
          104,
        )
        .text(
          `Gateway: ${order.gateway ?? 'N/A'} (${order.gatewayPaymentId ?? order.gatewayOrderId ?? '-'})`,
          48,
          118,
        );

      // Embed Tracking QR Code in top-right corner
      doc.image(qrBuffer, 430, 48, { width: 110, height: 110 });
      doc
        .fontSize(8)
        .text(`Track: ${shipment.trackingNumber}`, 430, 162, {
          width: 110,
          align: 'center',
        });

      // Billing & Shipping Addresses
      doc
        .fontSize(10)
        .font('Helvetica-Bold')
        .text('Bill To:', 48, 160)
        .font('Helvetica')
        .text(order.billingAddress.fullName, 48, 175)
        .text(order.billingAddress.line1, 48, 189)
        .text(
          `${order.billingAddress.city}, ${order.billingAddress.state} ${order.billingAddress.postalCode}`,
          48,
          203,
        )
        .text(order.billingAddress.country, 48, 217);

      // Line Items Table Header
      let y = 260;
      doc
        .font('Helvetica-Bold')
        .text('SKU / Item', 48, y)
        .text('Qty', 300, y, { width: 40, align: 'right' })
        .text('Unit Price', 350, y, { width: 85, align: 'right' })
        .text('Line Total', 445, y, { width: 100, align: 'right' });

      y += 18;
      doc.moveTo(48, y).lineTo(545, y).stroke();
      y += 10;

      doc.font('Helvetica');
      for (const item of order.items) {
        doc
          .text(`${item.name} (${item.variantTitle})`, 48, y, { width: 245 })
          .text(String(item.quantity), 300, y, { width: 40, align: 'right' })
          .text(formatMinorUnits(item.unitAmount, order.currency), 350, y, {
            width: 85,
            align: 'right',
          })
          .text(formatMinorUnits(item.lineTotal, order.currency), 445, y, {
            width: 100,
            align: 'right',
          });
        y += 24;
      }

      // Totals Summary
      y += 12;
      doc.moveTo(330, y).lineTo(545, y).stroke();
      y += 12;

      const summaryRows: Array<[string, number]> = [
        ['Subtotal', order.subtotalAmount],
        ['Tax', order.taxAmount],
        ['Shipping', order.shippingAmount],
        ['Discount', -order.discountAmount],
      ];

      for (const [label, amount] of summaryRows) {
        doc
          .text(label, 350, y, { width: 90, align: 'right' })
          .text(formatMinorUnits(amount, order.currency), 445, y, {
            width: 100,
            align: 'right',
          });
        y += 16;
      }

      doc
        .font('Helvetica-Bold')
        .fontSize(12)
        .text('Total Paid', 350, y + 4, { width: 90, align: 'right' })
        .text(formatMinorUnits(order.totalAmount, order.currency), 445, y + 4, {
          width: 100,
          align: 'right',
        });

      doc.end();
    });
  }
}
```

### 5.2 Uploading to Object Storage & Dispatching Outbox Emails

Once the PDF buffer is generated, upload it to private S3/R2 storage under a deterministic key such as `invoices/2026/ORD-2026-000142.pdf`, persist the `Invoice` document (recording its `sha256` checksum), and dispatch the email.

Using a scheduled outbox worker (`@Cron(CronExpression.EVERY_10_SECONDS)`)—or a Redis-backed BullMQ queue triggered by the outbox—ensures that even if your email provider (SES, Postmark, Resend) experiences a 10-minute outage, emails are retried with exponential backoff and **never lost**.

```typescript
// src/notifications/outbox-worker.cron.ts
import { Injectable, Logger } from '@nestjs/common';
import { Cron, CronExpression } from '@nestjs/schedule';
import { OutboxStatus } from '@prisma/client';
import * as crypto from 'crypto';
import { PrismaService } from '../prisma/prisma.service';
import { InvoiceGeneratorService } from '../invoices/invoice-generator.service';
import { StorageService } from '../storage/storage.service';
import { MailerService } from './mailer.service';

@Injectable()
export class OutboxWorkerCron {
  private readonly logger = new Logger(OutboxWorkerCron.name);

  constructor(
    private readonly prisma: PrismaService,
    private readonly invoiceGenerator: InvoiceGeneratorService,
    private readonly storage: StorageService,
    private readonly mailer: MailerService,
  ) {}

  @Cron(CronExpression.EVERY_10_SECONDS)
  async processOutbox(): Promise<void> {
    const now = new Date();
    const pendingJobs = await this.prisma.emailOutbox.findMany({
      where: {
        status: { in: [OutboxStatus.PENDING, OutboxStatus.FAILED] },
        attempts: { lt: 5 },
        nextRetryAt: { lte: now },
      },
      take: 20,
      orderBy: { createdAt: 'asc' },
    });

    for (const job of pendingJobs) {
      // Optimistically claim job so concurrent workers skip it
      const claimed = await this.prisma.emailOutbox.updateMany({
        where: {
          id: job.id,
          status: { in: [OutboxStatus.PENDING, OutboxStatus.FAILED] },
        },
        data: {
          status: OutboxStatus.PROCESSING,
          attempts: { increment: 1 },
        },
      });

      if (claimed.count === 0) continue;

      try {
        await this.executeJob(job.orderId, job.recipient, job.template);

        await this.prisma.emailOutbox.update({
          where: { id: job.id },
          data: {
            status: OutboxStatus.SENT,
            sentAt: new Date(),
            lastError: null,
          },
        });
      } catch (err) {
        const message = err instanceof Error ? err.message : String(err);
        const backoffSeconds = Math.pow(2, job.attempts + 1) * 30; // 1m, 2m, 4m, 8m...
        this.logger.error(`Outbox job ${job.id} failed: ${message}`);

        await this.prisma.emailOutbox.update({
          where: { id: job.id },
          data: {
            status: OutboxStatus.FAILED,
            lastError: message.slice(0, 1000),
            nextRetryAt: new Date(Date.now() + backoffSeconds * 1000),
          },
        });
      }
    }
  }

  private async executeJob(
    orderId: string,
    recipient: string,
    template: string,
  ): Promise<void> {
    if (template !== 'ORDER_CONFIRMED_WITH_INVOICE') return;

    const order = await this.prisma.order.findUniqueOrThrow({
      where: { id: orderId },
      include: { shipment: true, invoice: true },
    });

    // 1. Ensure Shipment exists (idempotent)
    const shipment =
      order.shipment ??
      (await this.prisma.shipment.create({
        data: {
          orderId: order.id,
          trackingNumber: `TRK-${order.orderNumber.replace(/^ORD-/, '')}`,
          carrier: 'PENDING_ASSIGNMENT',
          qrToken: crypto.randomBytes(16).toString('hex'),
          trackingUrl: `https://store.example.com/track/${order.orderNumber}`,
        },
      }));

    // 2. Generate & upload PDF invoice if not already persisted
    let pdfBuffer: Buffer;
    let invoiceNumber: string;

    if (order.invoice) {
      invoiceNumber = order.invoice.invoiceNumber;
      pdfBuffer = await this.storage.getObjectBuffer(order.invoice.storageKey);
    } else {
      const generated = await this.invoiceGenerator.generate(order, shipment);
      invoiceNumber = generated.invoiceNumber;
      pdfBuffer = generated.buffer;

      const storageKey = `invoices/${new Date().getUTCFullYear()}/${invoiceNumber}.pdf`;
      await this.storage.putObject({
        key: storageKey,
        body: pdfBuffer,
        contentType: 'application/pdf',
      });

      await this.prisma.invoice.create({
        data: {
          orderId: order.id,
          invoiceNumber,
          storageKey,
          sha256: generated.sha256,
        },
      });
    }

    // 3. Dispatch email with PDF attachment
    await this.mailer.send({
      to: recipient,
      subject: `Order Confirmed: ${order.orderNumber} (Invoice ${invoiceNumber})`,
      text: `Thank you for your order ${order.orderNumber}. Track your shipment at ${shipment.trackingUrl}`,
      attachments: [
        {
          filename: `${invoiceNumber}.pdf`,
          content: pdfBuffer,
          contentType: 'application/pdf',
        },
      ],
    });
  }
}
```

Notice how every step inside `executeJob` is **idempotent**: if `storage.putObject` succeeds but `mailer.send` fails on attempt 1, attempt 2 reuses the existing `Shipment` and `Invoice` records without creating duplicate tracking numbers or regenerating differing PDFs.

---

## 6. Security, PCI-DSS Scope Minimization, Testing & Auditing

### 6.1 PCI-DSS SAQ A Scope Minimization

If your NestJS backend ever receives raw credit card numbers (PAN), CVVs, or expiration dates in an HTTP payload—even if you forward them immediately to Stripe or Razorpay without logging them—your entire infrastructure falls into **PCI-DSS SAQ D** compliance, requiring quarterly network scans, strict segmentation, and annual audits.

To stay within the lightweight **PCI-DSS SAQ A** scope:

- **Tokenize on the Client**: Use Stripe Payment Element / Checkout and Razorpay Standard Checkout JS so card data flows directly from the shopper's browser to the gateway's PCI-certified vault.
- **Never Trust Client-Supplied Totals**: Your `POST /checkout` endpoint should accept only `cartId` (or `items: [{ variantId, quantity }]`) and `shippingAddress`. Always compute prices, taxes, and shipping totals server-side from `ProductVariant` and `Product` records in MongoDB.
- **Enforce Strict Content Security Policy (CSP)**: Restrict `script-src` and `frame-src` headers to `js.stripe.com` and `checkout.razorpay.com` so a compromised third-party analytics script cannot skim payment UIs.
- **Zero-Downtime Secret Rotation**: Both `StripePaymentProvider` (via comma-separated `STRIPE_WEBHOOK_SECRET`) and `RazorpayPaymentProvider` can validate against a primary and secondary webhook secret during key rotation windows, allowing you to roll secrets in production without dropping live webhooks.

### 6.2 Testing Webhooks & Concurrency Locally and in CI

Testing payment pipelines requires verifying both **cryptographic webhook handling** and **database-level race conditions**:

1. **Local Webhook Tunneling with Stripe CLI**:
   ```bash
   stripe listen --forward-to localhost:3000/webhooks/payments/stripe
   stripe trigger payment_intent.succeeded
   ```
   For Razorpay, configure a local tunnel (such as `cloudflared tunnel --url http://localhost:3000`) or generate signed test payloads in an integration test script using `crypto.createHmac('sha256', process.env.RAZORPAY_WEBHOOK_SECRET)`.

2. **Integration Testing with `mongodb-memory-server` (Replica Set Mode)**:
   Because our `InventoryService` and `OrderStateService` rely on Prisma `$transaction`, unit-mocking Prisma hides concurrency bugs and transaction rollbacks. Spin up an in-memory MongoDB replica set in Jest (`MongoMemoryReplSet.create({ replSet: { count: 1 } })`) and test:
   - **Concurrent Checkout Overselling**: Fire `Promise.all` with 10 simultaneous checkout requests against a variant with `stockOnHand = 3`; assert that exactly 3 succeed and 7 fail with `ConflictException`, leaving `reservedStock === 3`.
   - **Duplicate & Out-of-Order Webhooks**: Replay the exact same signed `payment_intent.succeeded` payload 5 times concurrently; assert that `WebhookEvent` has 1 row, `Order.status === 'CAPTURED'`, `stockOnHand` decremented once, and `EmailOutbox` has exactly 1 queued email.

### 6.3 Immutable Financial Auditing

Finally, payment systems inevitably face finance reconciliation questions ("Why was order `ORD-2026-000142` refunded ₹500 on Tuesday?") and chargeback disputes. Alongside `WebhookEvent` (which stores the `payloadHash` of every incoming gateway notification), maintain an append-only `AuditLog` collection capturing:

- `correlationId` (propagated from HTTP request or webhook `eventId`)
- `actorType` (`CUSTOMER`, `ADMIN`, `WEBHOOK`, `CRON`) and `actorId`
- `entityType` (`ORDER`, `INVENTORY`, `INVOICE`) and `entityId`
- `previousState` and `nextState` snapshots
- `timestamp` (UTC)

Never `DELETE` from `WebhookEvent`, `PaymentAttempt`, or `AuditLog`. Treat financial records as append-only ledgers; corrections should always be modeled as compensating events (such as a refund or manual adjustment entry) rather than mutating historical rows.

---

## Summary

Building a reliable dual-gateway e-commerce backend with Stripe, Razorpay, and MongoDB comes down to enforcing clear invariants at every boundary:

| Layer | Core Invariant | Mechanism |
| :--- | :--- | :--- |
| **Catalog & Money** | Zero floating-point drift; immutable order history | Integer minor units (`Int`), basis-point tax math, embedded `OrderItemSnapshot` |
| **Inventory** | Zero overselling under concurrent load | Two-phase `reservedStock` + optimistic `version` check inside MongoDB `$transaction` |
| **Gateway Abstraction** | Business logic decoupled from Stripe/Razorpay SDKs | `PaymentProvider` interface + Strategy/Factory routing by currency |
| **Webhook Ingestion** | Authentic, exactly-once processing | NestJS `rawBody: true`, timing-safe HMAC/Stripe verification, `@@unique([gateway, eventId])` |
| **Order State Machine** | Monotonic, race-free state transitions | Conditional `updateMany` with `status: { in: allowedFrom }` + reconciliation cron |
| **Post-Payment Pipeline** | Fast webhook ACKs; guaranteed invoice & email delivery | Transactional `EmailOutbox`, `PDFKit` + QR code generation, S3/R2 storage, exponential backoff |

By combining MongoDB's atomic conditional updates and unique indexes with NestJS's dependency injection and scheduled outbox workers, your payment pipeline remains resilient to duplicate webhooks, network timeouts, concurrent flash-sale traffic, and regional gateway differences.
