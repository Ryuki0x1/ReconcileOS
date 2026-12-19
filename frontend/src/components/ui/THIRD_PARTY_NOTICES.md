# Third-party notices — vendored UI registry components

## Provenance

- Component: shadcn/ui `Button` (Radix UI variant, `radix-nova` style)
- Registry item URL: <https://ui.shadcn.com/r/styles/radix-nova/button.json>
- Documentation URL: <https://ui.shadcn.com/docs/components/radix/button>
- Upstream repository: <https://github.com/shadcn-ui/ui>
- Upstream repository commit on 2026-12-18: `b37b8de86abf8da35698ac8a0249118959330ed6`
- Registry `shadcn` npm version at retrieval: `4.24.1`
- Registry response `Last-Modified`: `Tue, 15 Dec 2026 16:31:12 GMT`
- Registry response `ETag`: `W/"ae451cee780c4a78d34f0c6512bce22d"`
- Retrieved (UTC): `2026-12-19T21:32:57Z`
- Registry file content SHA-256: `08e5f87833c5db8436e89337ebde0f776bcdbf649d3de69fb89be6441ca2e366`
- Local file: `frontend/src/components/ui/button.tsx` (byte-identical to the registry item's `files[0].content`)
- Registry item dependencies: `cn`; manual Radix installation step: `radix-ui`; source imports `class-variance-authority`
- Installed direct dependency versions (pinned in `frontend/package-lock.json`):
  - `radix-ui@1.9.1` — MIT
  - `class-variance-authority@0.7.1` — Apache-2.0 (depends on `clsx@2.1.1` — MIT)
  - `cn@0.5.2` — MIT
- Local adaptation: `frontend/src/components/Button.tsx` keeps the ReconcileOS typed Button wrapper API and renders this primitive; `frontend/src/components/Button.css` maps the shadcn semantic palette onto ReconcileOS theme tokens and keeps the existing dark/light token behavior. The upstream primitive source file itself is unmodified.

## Rare UI `NotificationBell` (registry item `notification-bell`)

- Upstream project: Rare UI — <https://rareui.com>, <https://github.com/swamimalode07/rare-ui>
- Registry item URL: <https://raw.githubusercontent.com/swamimalode07/rare-ui/main/public/r/notification-bell.json>
- Documentation URL: <https://rareui.com/components>
- Upstream repository commit (retrieved 2026-12-20): `2bf8d7fa574c34626466500a61666e9e506783da`
- Retrieved from the official registry at that commit; registry item `files[0].path`: `components/ui/notification-bell.tsx`
- Upstream registry file SHA-256: `ca60cfe34fb80cf90d20904fc5723439577bc88e9a28ffb02a0ccab393489100`
- Vendored file: `frontend/src/components/ui/rare/notification-bell.tsx`
  - Local file SHA-256: `c88872ecaeaffbc696c02b8643481b827effed0e8b57e2f25b55494e662ac3d3`
  - Documented local adaptations: import `cn` from the already-installed `cn` package instead of the upstream `@/lib/utils` alias; add an optional `statusText` prop so the polite status copy can say "cases needing review" instead of "Notifications, N unread"; under reduced motion the badge initial/animate/exit omit `scale` and fade opacity only. Other motion, ARIA roles and visual behaviour remain upstream.
- Registry dependencies: `motion`; `@radix-ui/react-slot`; `utils` (provided locally by `cn@0.5.2`, which is `clsx` + `tailwind-merge`; no extra `utils` file is installed).
- Installed direct dependencies (pinned in `frontend/package-lock.json`):
  - `motion@15.0.3` — MIT (depends on `framer-motion@15.0.3` — MIT)
  - `@radix-ui/react-slot@1.5.4` — MIT (already present transitively via `radix-ui@1.9.1`; now declared directly)
- Usage and adaptation: `frontend/src/components/QueuePanel.tsx` renders it only in the desktop queue header (`!inDrawer`) as a "needs review" quick-status filter. It reuses existing queue state and server-loaded items; the active "needs review" filter is conveyed with `aria-pressed`, and the badge reflects only loaded, non-failed data with a positive review count: the count badge is shown when the loaded page equals the reported total, otherwise a positive page count shows a dot, and unavailable, failed or empty results show no badge. `frontend/src/desktop-workbench.css` maps its surface and badge to the light workbench tokens and keeps amber attention colour with dark text, without an active-filter ring. `useReducedMotion` in the upstream component disables bell swing, digit roll and badge layout animation and omits badge scale in favour of opacity only; local CSS also removes the active scale and transitions under `prefers-reduced-motion: reduce`.
- Attribution: Rare UI requires credit with a visible link to <https://rareui.com>. The desktop workbench footer (`WorkbenchView.tsx`, `.workbench-credits`) renders "Open-source UI components · Rare UI · Magic UI" with links; this file retains the copyright and licence notice.

### Rare UI licence — MIT + Commons Clause License Condition v1.0 + Attribution

Source: <https://github.com/swamimalode07/rare-ui/blob/2bf8d7fa574c34626466500a61666e9e506783da/LICENSE>

```
MIT + Commons Clause License Condition v1.0 + Attribution

Copyright (c) 2026 Swami Malode

Permission is hereby granted, free of charge, to any person obtaining a copy of
this software and associated documentation files (the "Software"), to deal in
the Software without restriction, including without limitation the rights to
use, copy, modify, merge, publish, and distribute the Software as part of an
application, website, or product, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

Attribution Requirement

Any project that ships any part of the Software must credit Rare UI with a
visible link to https://rareui.com, placed where a visitor or user can find it,
such as a site footer, an about page, a credits screen or a README. The credit
and the copyright notice above must not be removed from the source you copied.

Commons Clause Restriction

You may use this Software, including for any commercial purpose, so long as you
do not sell, sublicense, or redistribute the components themselves, whether
alone, in a bundle, or as a ported version.

No Warranty

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Magic UI `ScrollProgress`

- Upstream project: Magic UI — <https://magicui.design>, <https://github.com/magicuidesign/magicui>
- Registry item URL: <https://magicui.design/r/scroll-progress.json>
- Documentation URL: <https://magicui.design/docs/components/scroll-progress>
- Upstream repository commit (retrieved 2026-12-20): `1a684cb05da6194f3658c143435fb223cfbcf20d`
- Registry item `files[0].path`: `registry/magicui/scroll-progress.tsx`
- Upstream registry file SHA-256: `4d79d33956520a69ff3c74509deaee7be6036125b0e0fb54078eba7eeefe894a`
- Vendored file: `frontend/src/components/ui/magic/scroll-progress.tsx`
  - Local file SHA-256: `eaec10a05738f4f8c356a2c25d7d989e4ed1e4a98408e5d55142a1c1b656ca7d`
  - Documented local adaptation: import `cn` from the already-installed `cn` package instead of the upstream `@/lib/utils` alias. The component logic is otherwise unchanged.
- Registry dependencies: `motion` only (no additional registry dependencies).
- Usage and adaptation: `frontend/src/views/WorkbenchView.tsx` renders it only for the wide desktop layout (`min-width: 1440px`) as a quiet forest reading-position rule below the sticky shell. `frontend/src/desktop-workbench.css` replaces the default gradient utility with the ReconcileOS forest/mint line and fixes its position beneath the sticky header. It is scroll-linked (`scaleX`) with no spring or autoplay, so it adds no motion beyond direct scroll position and is hidden in narrow layouts.
- Alternative rationale: Magic UI `AnimatedCircularProgressBar` was evaluated but not adopted. The existing `EvalScorecard` response exposes `passed`, `total`, `unsafe_eligible_cases`, `false_approvals`, `target_false_approval_rate` and RLS `passed_checks`/`failed_checks`; it does not expose an eval coverage metric (dataset/executed coverage). Using a circular gauge for pass rate would misrepresent it as coverage and conflict with `DESIGN.md`'s rule against marketing KPI cards in the eval view, so Magic UI `ScrollProgress` is used instead.

### Magic UI licence — MIT

Source: <https://github.com/magicuidesign/magicui/blob/1a684cb05da6194f3658c143435fb223cfbcf20d/LICENSE.md>

```
MIT License

Copyright (c) Magic UI

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## motion — MIT

Package: <https://www.npmjs.com/package/motion> (`motion@15.0.3`; depends on `framer-motion@15.0.3`, also MIT)

```
The MIT License (MIT)

Copyright (c) 2024 Motion B.V.

Permission is hereby granted, free of charge, to any person obtaining a copy of
this software and associated documentation files (the "Software"), to deal in
the Software without restriction, including without limitation the rights to
use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of
the Software, and to permit persons to whom the Software is furnished to do so,
subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS
FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR
COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER
IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN
CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
```

`framer-motion@15.0.3` carries the same MIT terms with `Copyright (c) 2018 Framer B.V.`; its `LICENSE.md` is distributed in `frontend/node_modules/framer-motion/LICENSE.md`.

## @radix-ui/react-slot — MIT

Package: <https://www.npmjs.com/package/@radix-ui/react-slot> (`@radix-ui/react-slot@1.5.4`)

```
MIT License

Copyright (c) 2022 WorkOS

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## shadcn/ui — MIT

Registry item content and upstream source: <https://github.com/shadcn-ui/ui>

```
MIT License

Copyright (c) 2023 shadcn

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## radix-ui — MIT

Package: <https://www.npmjs.com/package/radix-ui> (`radix-ui@1.9.1`)

```
MIT License

Copyright (c) 2022 WorkOS

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## cn — MIT

Package: <https://www.npmjs.com/package/cn> (`cn@0.5.2`, repository <https://github.com/shadcn-ui/cn>)

```
MIT License

Copyright (c) 2026 shadcn

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## class-variance-authority — Apache-2.0

Package: <https://www.npmjs.com/package/class-variance-authority> (`class-variance-authority@0.7.1`)

Licensed under the Apache License, Version 2.0 (<http://www.apache.org/licenses/LICENSE-2.0>).
The package's `LICENSE` file is distributed with the installed dependency at
`frontend/node_modules/class-variance-authority/LICENSE`.

## clsx — MIT (transitive dependency of class-variance-authority)

Package: <https://www.npmjs.com/package/clsx> (`clsx@2.1.1`)

```
MIT License

Copyright (c) Luke Edwards <luke.edwards05@gmail.com> (lukeed.com)

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
