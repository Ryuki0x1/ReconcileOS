# Supplier attestation for signed webhooks

`WEBHOOK_SUPPLIER_ATTESTING_TENANT_IDS` is a JSON array of canonical tenant UUIDs; it defaults to `[]`. Each tenant must also have a configured `WEBHOOK_TENANT_SECRETS` entry. Enable a tenant only when its authenticated ERP connector obtains the invoice supplier code from an authoritative source and vouches for its association with that invoice. Possession of a signing secret alone does not establish that obligation. Bearer and ordinary signed submissions remain reviewable but cannot authorize financial posting based on supplier identity. Historical evidence without provenance requires reconciliation.

For Docker Compose, set both JSON values in the project .env or the shell environment before starting the backend. Without configuration, both settings default to empty and signed attestation stays disabled.
