# ReconcileOS design lock

Status: v1 remains the shipped baseline. The Phase 4 proposal below is for comparison before rollout.
Scope: HITL finance operations workbench.

## Phase 4 · Decide from evidence

An analyst opening a case should immediately see what differs, how much is supported and who can act. An approver should be able to trace the amount to a receipt and a clause, decide once and find the outcome again. Keep the selected invoice in view throughout.

### Desktop visual direction

The light workbench is the next desktop candidate. Use warm off-white around white work surfaces, ink text, quiet warm-gray dividers, and forest accents for primary actions and selected items. Keep amber and red for actual review and blocked states. Give the exception queue, evidence workspace, and decision rail distinct surfaces with a consistent spacing rhythm.

Use the supplied dashboard references for visual hierarchy. Keep navigation quiet, make the case title and variance easy to find, and give the supported amount and invoice total comparable typography. Put the decision action near its confirmation details. Use the shared Button component for primary, secondary, and quiet actions with restrained hover and press feedback.

Keep ReconcileOS's existing mark, finance workflow, case data, ledger table and evidence. Use one populated desktop view at 1440 px to judge the candidate. Preserve existing narrow layout behavior and avoid a separate phone design pass. This direction supersedes the dark palette for the desktop candidate below.

### Reference case and hierarchy

Use the [product film](docs/media/reconcileos-promo-22s.mp4) for sequence and the [three-way match](docs/media/feature-3way-match.png) for emphasis. The live source is the Forge Supply partial-delivery fixture in `backend/app/services/simulator_service.py` and its HTTP assertions in `backend/tests/test_api_e2e.py`. Treat the following numbers as test data only.

| Document | Units | Amount at USD 8.00 | Operator question |
| --- | ---: | ---: | --- |
| Purchase order | 100 | 800.00 | What did we order? |
| Invoice | 100 | 800.00 | What did the supplier bill? |
| Goods receipt | 75 | 600.00 | What arrived? |
| Difference | 25 | 200.00 | What needs review? |

1. **Orient.** Keep tenant, role, case ID, supplier, currency and workflow status visible. Start the queue with the exception reason, variance and SLA. Preserve filters, scroll and selection on return.
2. **Compare.** Put “25 units missing” beside the USD 200.00 variance. Align document amounts by decimal, label the USD 600.00 matched amount separately from any posted amount. A missing receipt reads “Unavailable”, never zero. Show the comparison before generated prose.
3. **Explain.** Selecting a line highlights its three linked values. A clause link opens the exact evidence with a return action restoring line focus. Clearly identify supplier text, model suggestion, deterministic policy and human decision. Keep the [quarantined email](docs/media/feature-injection-shield.png) in a separate case.
4. **Decide.** Render only server-authorized actions. Include amount, currency, scope and rationale in confirmation. Keep submission pending until acknowledged. On conflict refresh the case and require a new review. An unknown ERP result stays visibly unresolved with a reference to the audit record, never a green receipt or a new posting prompt.
5. **Verify.** Keep the [audit trail](docs/media/feature-guarantees.png) reachable from the decision. Policy and eval views reuse the same table, timestamps and status vocabulary. Distinguish an old evaluation from a current run.

### Brand and layout contract

Use the [dark](docs/media/reconcileos-dark.svg) and [light](docs/media/reconcileos-light.svg) three-layer marks from the revised Demo. No yellow stroke. Keep illustrations in onboarding and documentation. Use the film's cream and forest tones for orientation, with quiet neutral space behind numeric data.

| Proposed semantic pair | Foreground / background | Use |
| --- | --- | --- |
| shell | `#FFF3E7` / `#101C17` | Tenant header and navigation |
| primary | `#FFF3E7` / `#00643E` | One principal action in the current region |
| selected | `#101C17` / `#99F1C1` | Small active marker, also show a rule or text |
| attention | `#101C17` / `#FFBC41` | Variance count with explicit label |

Keep existing dark ledger surfaces, blocked state and citation focus color for the pilot. Use the current font stack with tabular figures, 14/20 body, 12/16 metadata, 18/24 section headings and 24/32 variance. Use a 4 px rhythm, 40 px rows and 44 px touch controls. Test localized long labels, negatives and four-decimal values. Allow wrapping before truncating identity or money.

| Width | Composition and focus |
| --- | --- |
| 1440 px and up | 288 px queue, flexible ledger, 320 px decision rail. Keep header and column labels visible while scrolling. |
| 1025–1439 px | Queue and ledger. Open actions in the existing modal with the selected case summary. |
| 320–1024 px | One case surface. Queue and actions open separately. Stack labeled document values at phone widths. Only the comparison region may scroll horizontally. |

### Implementation boundaries

- `frontend/src/index.css` owns semantic variables and density. `Shell` owns navigation. Keep `App.tsx`, session resets, transport and decimal helpers outside the visual pilot.
- `WorkbenchView` coordinates selected line, evidence tab, return focus and responsive mode. `QueuePanel`, `MatchLedger`, `EvidencePanel`, `Timeline` and `ActionsAside` render existing typed props. Keep a single mounted decision form. Preserve the existing decision identity on retry.
- Preserve native [table semantics](https://www.w3.org/WAI/ARIA/apg/patterns/table/) and named row buttons. Follow the [modal keyboard pattern](https://www.w3.org/WAI/ARIA/apg/patterns/dialog-modal/). Pause queue shortcuts inside controls and dialogs. Escape returns to the opener. One polite status announcement per refresh. Suppress nonessential motion with reduced motion enabled.
- Exercise initial load, refresh with stale detail, empty queue, filtered zero results, missing evidence, denied access, expired session, failed fetch, pending decision, conflict, unknown outcome and success. Session changes clear old data immediately. No stale action may submit.
- Capture 390, 1024, 1280 and 1440 px plus boundary checks at 320, 1025 and 1439 px. Verify keyboard-only completion, 200% zoom, visible focus, 4.5:1 body text and 3:1 essential controls. Check computed styles and real screenshots before accepting. See [delivery plan](docs/PHASE_4.md).

### Regression tasks for the integrated workbench

- Focus queue row four, filter down to two rows, then use J and K. Focus stays on an available row. Refresh once and check for a single announcement.
- Open a citation with Enter and return to its originating control. If a refresh removes that line, move focus to the ledger heading and explain the change.
- Distinguish unavailable receipt data from an inapplicable calculation. Use missing-unit labels only when the data supports them. Check that long invoice IDs remain readable and sticky headers do not obscure focus.

## Shipped v1 baseline

## Visual direction
Institutional obsidian ledger: quiet slate planes, exact ruled comparisons, restrained rectangular controls. Analysts work extended sessions on desktop displays; dark planes limit glare while high-contrast figures stay readable. Signature interaction: selecting a variance links its Invoice, PO, Receipt cells and cited clause. No purple-pink gradients, neon glow, glass, marketing hero badge pills, decorative charts or three-card SaaS grids. Dark-only v1.

## Color tokens
Use names directly as CSS custom properties or equivalent Tailwind tokens. Never reduce opacity for required text, icons or focus.

| Token | Hex | Use |
| --- | --- | --- |
| `--bg` | `#0F141B` | Application canvas |
| `--surface` | `#161D27` | Header, queue, workspace |
| `--surface-raised` | `#1E2936` | Drawers, menus, hover, selected rows |
| `--text` | `#E8EDF3` | Primary labels and figures |
| `--text-muted` | `#A7B4C4` | Secondary copy |
| `--border` | `#3B4B60` | Decorative hairlines only |
| `--control-border` | `#718399` | Required control outlines/icons |
| `--verified` | `#5CD6A1` | Verified / auto-approved; check + label |
| `--review` | `#F3C56B` | HITL variance / SLA attention; pause + label |
| `--blocked` | `#FF8D96` | Policy block / injection; stop + label |
| `--citation` | `#91BAEA` | Clause citations, links, selection edge, focus |
| `--on-accent` | `#0F141B` | Text on solid semantic buttons |

Semantic foregrounds sit only on these three neutral planes. Warning banners use raised backgrounds with semantic rules; no untested translucent tints. Primary posting button: verified fill/on-accent text. Other controls: surface/text with control-border. Selection: raised fill, 2px citation edge and selected label. Hover: raised fill and control outline. Required text >=4.5:1; icons/outlines >=3:1. Decorative border alone cannot define a control or state.

## Typography and numbers
- UI: `"Source Sans 3", "Segoe UI", sans-serif`, weights 400/600; headings 600. Ledger, IDs, timings: `"Source Code Pro", Consolas, monospace`, 400/600. Self-host WOFF2 with `font-display: swap` when available; no remote font dependency.
- Type scale, px size/line-height: micro `12/16` (metadata), label `13/18`, body `14/20`, section `16/24`, page `20/28`, exceptional total `24/32`. Sentence-case headings; preserve exact enum labels. No long uppercase text or tracked monetary figures.
- Money, quantities, percentages, durations, timestamps and count comparisons: `font-variant-numeric: tabular-nums lining-nums`. Financial columns use mono, right alignment, explicit currency and consistent currency precision. Preserve server Decimal strings: never calculate via JS floating point or coerce them to Number. Format losslessly; expose exact raw values on request. Negative values have a minus sign. Never aggregate mixed currencies.
- Descriptions wrap; detail IDs can break anywhere. Queue truncation exposes accessible full text. Never truncate money.

## Geometry and motion
- Spacing, px: `--space-1:4`, `--space-2:8`, `--space-3:12`, `--space-4:16`, `--space-5:24`, `--space-6:32`, `--space-7:48`.
- Border: `1px solid var(--border)`; interactive boundaries use control-border. Radii: `--radius-sm:2px`, `--radius-md:4px`, `--radius-dialog:6px`. No pill controls. Focus: `2px solid var(--citation)`, 2px offset.
- Header 64px desktop; view navigation 40px; queue rows >=72px; ledger rows >=40px; controls >=36px; coarse-pointer targets >=44px. Overlay-only shadow: `0 12px 32px #00000066`.
- Explicit opacity transition 120ms ease-out; drawer transform 160ms ease-out. No `transition: all`, animated numbers, pulsing warnings, shimmer, autoplay decoration or layout animation. Static skeletons reserve final geometry.
- `prefers-reduced-motion: reduce`: disable transitions and smooth scrolling, retain static progress text. Use `color-scheme: dark`; never disable zoom.
