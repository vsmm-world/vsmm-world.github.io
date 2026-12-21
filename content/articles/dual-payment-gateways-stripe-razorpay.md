E-commerce backends often need to support more than one payment gateway—for example, **Stripe** for international cards and **Razorpay** for regional UPI, netbanking, and local cards. Without a clean abstraction, payment logic quickly leaks into order management.

## Abstracting the Payment Provider

Define a common payment interface in NestJS that both gateway services implement:

- `createPaymentIntent(order)` — initializes the checkout session or order token.
- `verifySignature(payload, signature)` — validates incoming webhooks.
- `handleWebhookEvent(event)` — normalizes provider-specific statuses into internal order states (`PENDING`, `PAID`, `FAILED`, `REFUNDED`).

This keeps the `OrdersModule` agnostic to which gateway processed the transaction.

## Webhook Idempotency

Payment gateways retry webhooks if your server times out or returns a non-2xx response. Processing the same `payment_intent.succeeded` or `payment.captured` event twice can trigger duplicate invoices or shipment requests.

To prevent this:

1. Record the provider's unique event ID in MongoDB with a unique index.
2. Check and transition order state atomically so only the first valid webhook triggers downstream side effects.

## Post-Payment Automation

Once an order is confirmed, downstream tasks—such as generating a PDF invoice, embedding a tracking QR code, and dispatching confirmation emails—run asynchronously via scheduled or queued jobs, keeping checkout fast and resilient.
