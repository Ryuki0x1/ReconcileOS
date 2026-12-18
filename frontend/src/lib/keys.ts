/**
 * Create a printable ASCII idempotency key with a stable human-readable prefix.
 */
export function createIdempotencyKey(prefix: string): string {
  const safePrefix =
    prefix
      .replace(/[^A-Za-z0-9._:-]/g, "-")
      .replace(/^-+|-+$/g, "")
      .slice(0, 32) || "reconcileos";
  return `${safePrefix}-${crypto.randomUUID()}`;
}

/**
 * Generate a bare RFC 4122 UUID for decision idempotency headers.
 */
export function createDecisionIdempotencyKey(): string {
  return crypto.randomUUID();
}
