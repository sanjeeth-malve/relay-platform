# RELAY — Frontend Design Specification

> **Product:** RELAY — Enterprise AI Workforce Platform
> **Tagline:** _"Work moves. Results happen."_
> **Owner:** Member 1 — Frontend Developer (`feature/frontend`)
> **Status:** Visual Identity 2.0 Global Design Foundation implemented (`Balanced Editorial Intelligence Studio`). Individual page composition redesigns run in subsequent staged tasks.
> **Baseline:** `AGENTS.md`, `docs/MASTER_DEVELOPMENT_BLUEPRINT.md`, `docs/API_INTEGRATION_CONTRACTS.md`, `docs/TEAM_TASKBOOK.md`.

The earlier dark navy / electric cyan specification and the Spline login scene are withdrawn. Do not copy third-party reference branding, source code, or proprietary assets.

---

## 1. Visual Identity 2.0 — Balanced Editorial Intelligence Studio

One coordinated studio identity applies across public landing, login, and workspace.

### Typography System

| Role          | Family          | Fallback                                                    | Usage                                                                                                                |
| :------------ | :-------------- | :---------------------------------------------------------- | :------------------------------------------------------------------------------------------------------------------- |
| **Display**   | `Newsreader`    | `Georgia, "Times New Roman", serif`                         | Main page headings, major section headlines, editorial statements, report titles, selected dashboard display figures |
| **Interface** | `IBM Plex Sans` | `-apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif` | Body copy, navigation, buttons, inputs, forms, tables, cards, dialogs                                                |
| **Technical** | `IBM Plex Mono` | `ui-monospace, SFMono-Regular, Menlo, monospace`            | Task IDs, worker IDs, execution logs, timestamps, status badges, API references (`tabular-nums`)                     |

Fonts load via Google Fonts preconnect + stylesheet (`Newsreader` optical size `6..72` weights `400;500;600`, `IBM Plex Sans` weights `400;500;600`, `IBM Plex Mono` weights `400;500;600`, `display=swap`). `Newsreader` is reserved selectively for display hierarchy and not forced onto generic table headers, form labels, or utility controls.

### Color System

#### Foundation Tokens

| Role              | Token                                          | Value     | Usage & Verified Contrast                                                                                   |
| :---------------- | :--------------------------------------------- | :-------- | :---------------------------------------------------------------------------------------------------------- |
| **Warm Chalk**    | `--color-canvas`                               | `#F3EFE5` | Main application canvas and page background                                                                 |
| **Deep Forest**   | `--color-brand-forest` / `--color-accent-sage` | `#243B35` | Command surfaces, primary actions, active anchors (`10.44:1` vs Warm Chalk; hover `#1B2E29` at `12.45:1`)   |
| **Charcoal**      | `--color-text-primary`                         | `#252720` | Primary editorial and UI ink (`13.16:1` on Warm Chalk; `>10.8:1` across all studio light & pastel surfaces) |
| **Secondary Ink** | `--color-text-secondary`                       | `#45483F` | Body subtitles & secondary controls (`6.69:1–9.17:1` across light & pastel surfaces)                        |
| **Metadata Ink**  | `--color-text-metadata`                        | `#585C51` | Technical metadata & labels (`4.92:1–6.74:1` across light & pastel surfaces)                                |

#### Section Identity Tokens (Never Used to Substitute Semantic States)

| Domain Identity                       | Token                   | Surface   | Border    | Verified Ink Contrast                  |
| :------------------------------------ | :---------------------- | :-------- | :-------- | :------------------------------------- |
| **Workforce (Soft Sage)**             | `--color-section-sage`  | `#DCE5D7` | `#BCC9B4` | Charcoal `11.68:1` / Metadata `5.30:1` |
| **Activity & Execution (Mist Blue)**  | `--color-section-mist`  | `#DCE7EA` | `#BCCBD0` | Charcoal `11.99:1` / Metadata `5.44:1` |
| **Approvals & Decisions (Warm Clay)** | `--color-section-clay`  | `#EBD7C8` | `#D2B8A4` | Charcoal `10.86:1` / Metadata `4.92:1` |
| **Reports & Insights (Soft Ochre)**   | `--color-section-ochre` | `#F0E3B9` | `#D7C58F` | Charcoal `11.80:1` / Metadata `5.35:1` |

#### Semantic Status & Accessibility Tokens

| State                      | Token                                                | Ink Value             | Worst-Case Ratio Across Light/Pastel Surfaces               |
| :------------------------- | :--------------------------------------------------- | :-------------------- | :---------------------------------------------------------- |
| **Success**                | `--color-success`                                    | `#235C48`             | `5.59:1` (`7.66:1` on elevated)                             |
| **Warning**                | `--color-warning`                                    | `#854D00`             | `4.93:1` (`6.75:1` on elevated)                             |
| **Danger**                 | `--color-danger`                                     | `#A32824`             | `5.22:1` (`7.16:1` on elevated)                             |
| **Info**                   | `--color-info`                                       | `#24546B`             | `5.90:1` (`8.08:1` on elevated)                             |
| **Interactive Boundary**   | `--color-border-interactive`                         | `#72776B`             | `3.30:1–4.52:1`                                             |
| **Focus Ring**             | `--color-focus-ring`                                 | `#243B35`             | `8.60:1–11.79:1`                                            |
| **Disabled Surface / Ink** | `--color-surface-disabled` / `--color-text-disabled` | `#EAE4D6` / `#6D7166` | Visually distinct control state with non-interactive cursor |

### Surface Hierarchy (8 Defined Tiers)

| Tier                 | Token                                       | Value                                                    | Purpose                                            |
| :------------------- | :------------------------------------------ | :------------------------------------------------------- | :------------------------------------------------- |
| 1. Main Canvas       | `--color-canvas`                            | `#F3EFE5`                                                | Warm Chalk root workspace field                    |
| 2. Primary Paper     | `--color-surface-1`                         | `#FAF7F0`                                                | Structural section blocks & contextual bars        |
| 3. Elevated Paper    | `--color-surface-elevated`                  | `#FFFDF8`                                                | Topbar, active brief composers, secondary buttons  |
| 4. Secondary Stone   | `--color-surface-2`                         | `#EAE4D6`                                                | Recessed wells, table subheaders, neutral badges   |
| 5. Section Surfaces  | `--color-section-*`                         | Sage / Mist / Clay / Ochre                               | Intentional domain separation across future stages |
| 6. Deep Emphasis     | `--color-surface-deep`                      | `#243B35` (`on-deep: #F3EFE5`, `on-deep-muted: #C4D2CB`) | Command highlights and primary CTAs                |
| 7. Interactive Hover | `--color-surface-hover`                     | `#E1DAC9`                                                | Tactile hover affordance across interactive items  |
| 8. Overlay & Scrim   | `--color-surface-overlay` / `--color-scrim` | `#FFFDF8` / `rgba(37, 39, 32, 0.48)`                     | Modals, command palette, popovers, drawers         |

Radii & Elevation: `--radius-panel: 8px`, `--radius-control: 6px`, `--radius-badge: 4px`, paired with restrained hairline shadows (`--shadow-control`, `--shadow-surface`, `--shadow-elevated`, `--shadow-overlay`) and zero glassmorphism or heavy gradients.

---

## 2. Routes

| Surface        | Route                    | Shell                                     |
| :------------- | :----------------------- | :---------------------------------------- |
| Public landing | `/`                      | Public. No workspace sidebar.             |
| Login          | `/login`                 | Public. Visually continuous with landing. |
| Dashboard      | `/app`                   | `AppShell`                                |
| AI Workspace   | `/app/workspace`         | `AppShell`                                |
| My Tasks       | `/app/tasks`             | `AppShell`                                |
| Task Execution | `/app/tasks/:taskId`     | `AppShell`. Highlights My Tasks.          |
| Reports        | `/app/reports`           | `AppShell`                                |
| Report detail  | `/app/reports/:reportId` | `AppShell`. Highlights Reports.           |
| Approvals      | `/app/approvals`         | `AppShell`                                |
| Team           | `/app/team`              | `AppShell`                                |
| Profile        | `/app/profile`           | `AppShell`                                |
| Settings       | `/app/settings`          | `AppShell`                                |

`/` is the public landing page. It is not the workspace dashboard.

### Sidebar

| Group      | Item         | Route            |
| :--------- | :----------- | :--------------- |
| Workspace  | Overview     | `/app`           |
| Workspace  | AI Workspace | `/app/workspace` |
| Workspace  | My Tasks     | `/app/tasks`     |
| Workspace  | Reports      | `/app/reports`   |
| Management | Approvals    | `/app/approvals` |
| Management | Team         | `/app/team`      |
| Personal   | Profile      | `/app/profile`   |
| Personal   | Settings     | `/app/settings`  |

Desktop sidebar remains `232px` from `1024px` up. Top bar remains `48px`. Mobile uses the existing off-canvas drawer. Restyle those surfaces in ivory, charcoal, and sage. Do not change their navigation behavior.

---

## 3. Public landing page

Full-screen hero:

- RELAY logo in the upper-left.
- Minimal navigation. No menu overlay.
- Centred headline layered on the animation: “Work moves forward. Intelligence works together.”
- Discover RELAY near the bottom-centre.
- Unauthenticated activation of Discover RELAY goes to `/login`.
- After real Supabase Auth exists, an authenticated visitor goes to `/app`. Do not invent that session before the auth integration.

---

## 4. Hero animation

Approved approach: **Canvas 2D**. One component may serve the landing hero and the login backdrop.

Required behavior:

- Continuous organic flow of silk and data streams in sage and charcoal on ivory.
- Pointer movement influences nearby strands and particles. Touch does the same on mobile.
- Strands, particles, and connections change over time.
- A click or tap starts a ripple, then the field recovers smoothly.
- `prefers-reduced-motion: reduce` paints a still frame and ignores pointer motion.
- Pause the loop while the document is hidden.
- Cap cost on small screens and high device-pixel ratios.

Do not use Spline, Three.js, or React Three Fiber for this hero. Do not run this loop inside the task execution graph.

Framer Motion remains available for short UI transitions and must keep `reducedMotion="user"`.

---

## 5. Login

`/login` uses the same background, type, and color as the landing page.

Preserve the current honest limits until Supabase Auth is integrated:

- Validate work email and password on the client.
- Show and hide the password.
- Sign-in, enterprise SSO, and password reset must not create a session.
- They must explain that authentication is not connected yet.
- Do not redirect to `/app` on a fake success.

The intended production path, unchanged from `docs/API_INTEGRATION_CONTRACTS.md`, is still Supabase Auth, a short-lived JWT, and `Authorization: Bearer <access_token>` on `/api/v1`. This document does not add auth endpoints or claim that client exists.

---

## 6. Workspace

Workspace screens keep their current behavior and prototype honesty. They adopt ivory, charcoal, and sage.

Until Supabase Auth is integrated, `/app/*` stays temporarily reachable without a session so the prototype can be reviewed. **This is not production-secure.** It does not authorize API access. Member 2 still owns JWT verification, RBAC, and PostgreSQL RLS. Production must not ship this open access.

Screens:

1. **Dashboard (`/app`)** — Overview header, Delegate Task into `/app/workspace`, metric strip, workforce activity, pending approvals, recent deliverables.
2. **AI Workspace (`/app/workspace`)** — Structured delegation console, not a consumer chat. Sales Prospect Research is the MVP workflow. Other template cards stay omitted or marked unavailable. The intended create call remains `POST /api/v1/tasks` with `idempotency_key`, then navigation to `/app/tasks/:taskId`. Until that client exists, do not pretend the action reached the API.
3. **My Tasks (`/app/tasks`)** — Search, status filters, and row navigation to `/app/tasks/:taskId`.
4. **Task Execution (`/app/tasks/:taskId`)** — React Flow graph plus inspector tabs for logs, evidence, and output. The only documented cancel call is `POST /api/v1/tasks/{id}/cancel`. Do not add Pause unless Member 2 adds that endpoint.
5. **Reports (`/app/reports`, `/app/reports/:reportId`)** — List plus detail. Detail keeps contents, the report body, and evidence. The body must be able to show all nine sections and separate verified facts from assessments. Intended reads remain `GET /api/v1/reports/{id}`, evidence, and export.
6. **Approvals (`/app/approvals`)** — Queue and detail. Intended actions remain approve and reject. Local prototype decisions must stay labeled as local.
7. **Team (`/app/team`)** — Directory and inspector. Local invites stay session-local and must say so.
8. **Profile (`/app/profile`)** — Identity and the honest “auth not connected” security state.
9. **Settings (`/app/settings`)** — Preferences, including reduced motion. The operating-system media query is mandatory. Wiring the settings toggle into motion is part of the redesign implementation; it is not a live persisted preference today.

React Flow stays the task graph. Restyle nodes and controls for ivory and charcoal. Do not draw decorative agent activity. Graph content still comes from task subtasks and persisted SSE events when those APIs exist.

---

## 7. Shared UI

Keep the existing interaction primitives while enforcing Balanced Editorial Intelligence Studio visual tokens:

- **Button** — Primary fills Deep Forest (`#243B35`) with Warm Chalk (`#F3EFE5`) ink (`10.44:1`); secondary uses elevated paper (`#FFFDF8`) with `--color-border-interactive` (`#72776B`); danger uses `#A32824`; disabled states show explicit muted stone fill (`#EAE4D6`) and `#6D7166` text. `whitespace-nowrap` remains.
- **StatusBadge** — Compact, `IBM Plex Mono`, `whitespace-nowrap`, `4px` badge radius, semantic-only status tones (`info` Slate-Blue `#24546B`, `emerald`/`success` `#235C48`, `amber`/`warning` `#854D00`, `danger` `#A32824`, `neutral` stone) accompanied by clear text labels (never color alone).
- **SurfaceCard & Overlays** — Supports surface tiers (`1`, `2`, `"elevated"`, `"deep"`, `"sage"`, `"mist"`, `"clay"`, `"ochre"`) with `8px` panel radius, `1px` warm borders, and restrained tactile shadows (`--shadow-surface`, `--shadow-elevated`, `--shadow-overlay`). Zero glassmorphism or neon glow.
- **Focus & Motion** — Visible `2px` Deep Forest focus outline (`--color-focus-ring`), tactile `--radius-control` (`6px`) on inputs/selects/controls, and global `@media (prefers-reduced-motion: reduce)` handling alongside Framer Motion `reducedMotion="user"`.
- **Tables and drawers** — Keep truncation, `min-w-0`, and `whitespace-nowrap` on short actions and IDs so labels do not break mid-word.

Semantic task labels stay the backend statuses: `queued`, `planning`, `running`, `waiting_input`, `waiting_approval`, `verifying`, `completed`, `failed`, `cancelled`. The frontend does not invent transitions.

---

## 8. Accessibility and data rules

- Responsive from desktop sidebar to a single column on small screens.
- Honor `prefers-reduced-motion` on the hero, Framer Motion, and status pulses.
- Keyboard access for landing CTA, login form, sidebar, and workspace actions.
- Loading, empty, and error states stay explicit. API errors, once connected, use the existing `{ error: { code, message, details } }` envelope.
- Never put access tokens in URL query parameters.
- Never trust a client-supplied `user_id` or `organization_id`.
- Never render raw HTML from scraped evidence.
- Lazy-load heavy workspace routes. The hero must not block the login form.

---

## 9. Implementation boundary

This file is the target specification. It does not mean the source tree already matches it.

- Do not add Spline, Three.js, or React Three Fiber for the hero.
- Do not invent API fields, auth success, or a production route guard.
- `frontend/src/services/` is still empty. API and SSE clients are future work coordinated with Member 2’s `/api/v1` contracts.
- `docs/API_INTEGRATION_CONTRACTS.md` remains the contract for HTTP and SSE. UI route changes in this file do not change those endpoints.
