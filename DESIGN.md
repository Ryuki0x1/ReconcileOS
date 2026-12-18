# ReconcileOS design lock

Status: Active v1 design specification.
Scope: HITL finance operations workbench.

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
