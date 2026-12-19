# Third-party notices — shadcn/ui Button primitive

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

No Rare UI or Magic UI components are installed. Their animated number/button/shimmer candidates conflict with the restrained finance workbench direction (no animated monetary amounts, shimmer, or animated approvals), so no optional component was adopted.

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
