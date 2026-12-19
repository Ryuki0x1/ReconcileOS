# Agent access and INR rollout

## Choose the integration surface

The FastAPI service is the system of record. A client that can make authenticated HTTP requests can call it directly. The local MCP server is an optional adapter for clients that discover and invoke MCP tools. It offers fixed, bounded case summaries and keeps raw evidence and write operations out of the tool surface.

| Workflow | Existing interface | Intended use |
| --- | --- | --- |
| List and inspect cases | `GET /api/v1/cases`, `GET /api/v1/cases/{case_id}` | Direct REST clients on an approved network with tenant-scoped credentials |
| Inspect audit history | `GET /api/v1/cases/{case_id}/audit` | Authorized internal clients. Review response fields before sending them to an AI provider |
| Submit an invoice | `POST /api/v1/webhooks/erp/invoice` | An authenticated connector or n8n workflow with a stable delivery key. See [custom invoice intake](SELF_HOSTING.md#bring-your-own-invoice-data) |
| Read cases through MCP | `list_cases`, `get_case_summary`, and opt-in `get_audit_summary` | A local MCP client with a tenant-bound auditor credential. See the [MCP setup](../mcp-server/README.md) |

For direct agent reads, start with a dedicated tenant-bound auditor identity. The existing REST case detail and audit responses can contain more data than the MCP projections. Before offering direct REST to third-party agents, add a minimized, versioned read surface and reuse the MCP projection contracts as acceptance criteria. Test equivalent outputs and tenant denials through both interfaces. Keep human decisions in the workbench and intake in an authenticated connector. Production credential issuance and rotation are part of tenant onboarding.

## INR and multi-currency plan

The API accepts an uppercase three-letter currency code such as `INR`. The seeded simulator, ERP fixtures, and evaluation examples are primarily USD. The matcher already treats inconsistent currencies across evidence as an exception. Changing a symbol in the UI cannot turn USD evidence or USD policy amounts into INR.

| Stage | Work | Release check |
| --- | --- | --- |
| 1 · INR pilot | Add a dedicated INR tenant fixture with invoice, PO, receipt, and contract amounts all denominated in INR. Configure a reviewed INR policy for variance limits and dual approval. Retain the existing USD fixtures. | A synthetic partial delivery of 100 ordered and 75 received at ₹80 yields ₹8,000 invoiced, ₹6,000 matched, and ₹2,000 variance. Approver and audit records retain INR. |
| 2 · Currency-aware policy | Store an explicit default and allowed currencies per tenant. A default preselects new entry only. Use versioned per-currency thresholds for absolute limits and dual approval. Require manual review when a currency has no applicable policy. Apply explicit currency precision rules at the ERP boundary while retaining decimal strings and exact internal arithmetic. | USD and INR have separate limits. An old decision retains its currency and policy version. Cross-currency evidence stays blocked, with no implicit conversion or duplicate posting on retry. |
| 3 · Locale and switching | Default the India pilot to `en-IN`. Display ₹, INR, and Indian digit grouping such as ₹1,25,000.00. Add a queue currency filter and a tenant default control where appropriate. Preserve the currency of existing cases and show totals grouped by currency. | Formatting does not round away meaningful quantity or price precision. The same INR amounts survive intake, UI, REST, audit, and MCP. Existing USD cases remain unchanged. |
| 4 · FX, if required | Define rate source, timestamp, rate type, rounding rules, and accounting treatment before enabling conversion. Store both original and converted amounts with provenance. | Reconciliation and reports are reproducible from the recorded rate. Approvals and audit clearly show the original transaction currency. |

For the first n8n pilot, validate upstream currency against the customer's tenant configuration and send it with each invoice. Carry the returned case ID and currency into the review notification. Keep sorting and aggregation currency-scoped. Release the INR pilot after same-currency matching, policy mismatch, posting precision, tenant isolation, and replay tests pass on both USD and INR fixtures.
