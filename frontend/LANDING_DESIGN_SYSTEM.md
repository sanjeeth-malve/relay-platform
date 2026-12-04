# RELAY — Landing Design System (`V1.0`)

> **Scope:** Public Landing (`/`), Login Experience (`/login`), and future staged workspace visual integration.
> **Files:** [`src/styles/landing.css`](./src/styles/landing.css) · [`src/styles/landingTokens.ts`](./src/styles/landingTokens.ts)
> **Brand Voice:** Minimal, editorial, spacious, and calm — warm ivory, flowing sage silk, charcoal typography, and muted grey details.

---

## 1. Isolation Architecture

The authenticated workspace application in [`src/index.css`](./src/index.css) uses RELAY Visual Identity 2.0 (`#F3EFE5` Warm Chalk, `#243B35` Deep Forest, global `@theme` and `:root` tokens) and must remain unaltered.

To coexist safely without global overwrites:

- **Dedicated CSS Scope:** All `--rl-*` custom properties and base surface declarations live strictly inside `.relay-landing, [data-relay-surface="landing"]`. Neither `:root` nor Tailwind's `@theme` block is modified.
- **Dedicated Class Prefix:** All typography, layout, and control rules use the `.rl-` namespace inside `@layer components` so Tailwind utilities compose cleanly without affecting existing `Button`, `SurfaceCard`, `AppShell`, or workspace screens.
- **Typed Programmatic Mirror:** [`src/styles/landingTokens.ts`](./src/styles/landingTokens.ts) exports read-only constants matching `landing.css` 1:1 for Canvas 2D rendering in Task 2.

---

## 2. Colour System & Verified WCAG 2.1 Contrast

### Backgrounds & Surfaces

| Role            | Token                     | Hex / Value                 | Usage                                               |
| :-------------- | :------------------------ | :-------------------------- | :-------------------------------------------------- |
| Primary Ivory   | `--rl-color-bg-primary`   | `#F5F2EA`                   | Full-bleed hero and login canvas                    |
| Secondary Ivory | `--rl-color-bg-secondary` | `#EDE9DF`                   | Subtle editorial sections and secondary surfaces    |
| Elevated Ivory  | `--rl-color-bg-elevated`  | `#FAF8F2`                   | Inputs, secondary buttons, elevated auth containers |
| Subtle Stone    | `--rl-color-bg-subtle`    | `#E6E1D5`                   | Hover tint and disabled control background          |
| Sage Tint       | `--rl-color-bg-sage-tint` | `#E5EBE2`                   | Whisper-soft sage highlight wash                    |
| Ivory Backdrop  | `--rl-color-bg-backdrop`  | `rgba(245, 242, 234, 0.84)` | Translucent header / card layer over Canvas 2D silk |

### Ink, Sage Accents & Muted Grey

| Role                | Token                                             | Value     | Contrast vs `#F5F2EA` / `#EDE9DF` | Usage                                                                            |
| :------------------ | :------------------------------------------------ | :-------- | :-------------------------------- | :------------------------------------------------------------------------------- |
| Charcoal Primary    | `--rl-color-text-primary`                         | `#252720` | `13.51:1` / `12.46:1`             | Headlines, primary copy, wordmark                                                |
| Secondary Charcoal  | `--rl-color-text-secondary`                       | `#4A4D44` | `7.71:1` / `7.11:1`               | Supporting prose, nav links, form labels                                         |
| Muted Grey Ink      | `--rl-color-text-muted` / `--rl-color-grey-muted` | `#66695F` | `5.00:1` / `4.62:1`               | Eyebrows, captions, placeholders, technical metadata                             |
| Disabled Ink        | `--rl-color-text-disabled`                        | `#73766C` | `4.14:1` / `3.82:1`               | Disabled buttons and inputs (`not-allowed`)                                      |
| Ivory On Dark       | `--rl-color-text-on-dark`                         | `#F5F2EA` | `13.51:1` on `#252720`            | Text on primary charcoal/deep-sage CTAs                                          |
| Signature Sage      | `--rl-color-accent-sage`                          | `#788B78` | `3.26:1`                          | Flowing silk strokes, hairline graphics, decorative accents _(never small text)_ |
| Soft Silk Sage      | `--rl-color-accent-sage-soft`                     | `#96A896` | —                                 | Secondary silk highlights                                                        |
| Mist Silk Sage      | `--rl-color-accent-sage-mist`                     | `#C3CFC2` | —                                 | Ambient silk filaments                                                           |
| Accessible Sage Ink | `--rl-color-accent-sage-accessible`               | `#445847` | `6.87:1` / `6.34:1`               | Inline text links, active nav indicator                                          |
| Deep Sage           | `--rl-color-accent-sage-deep`                     | `#364739` | `8.87:1` / `8.18:1`               | Primary CTA hover fill, focus ring, secondary hover ink                          |
| Ornamental Grey     | `--rl-color-grey-ornament`                        | `#9A9B92` | —                                 | Non-text hairlines and ambient silk particles                                    |

### Borders, Focus & Validation States

| Role                      | Token                                       | Value                             | Notes                                                   |
| :------------------------ | :------------------------------------------ | :-------------------------------- | :------------------------------------------------------ |
| Subtle Separator          | `--rl-color-border-subtle`                  | `#E3DFD4`                         | Hairline horizontal dividers                            |
| Default Border            | `--rl-color-border-default`                 | `#D2CCC0`                         | Surface container borders                               |
| Interactive Border        | `--rl-color-border-interactive`             | `#74786E`                         | Input & secondary button border (`4.03:1` vs `#F5F2EA`) |
| Sage Border               | `--rl-color-border-sage`                    | `#B6C4B6`                         | Sage surface framing                                    |
| Focus Ring                | `--rl-color-focus-ring`                     | `#364739`                         | `2px` solid `:focus-visible` outline (`3px` offset)     |
| Focus Halo                | `--rl-color-focus-halo`                     | `rgba(54, 71, 57, 0.14)`          | Input focus ring halo                                   |
| Error / Warning / Success | `--rl-color-status-{error,warning,success}` | `#9E2B25` / `#824B05` / `#2C5942` | `6.64:1`, `6.35:1`, `7.18:1` on `#F5F2EA`               |

---

## 3. Typography System

All typography reuses fonts already installed in [`index.html`](./index.html) (`Newsreader` optical sizes `6..72` weights `400;500;600`, `IBM Plex Sans` weights `400;500;600`, `IBM Plex Mono` weights `400;500;600`) so zero additional font requests or application regressions are introduced.

| Role                   | Class                  | Family          | Size                                | Weight | Line Height | Tracking                  |
| :--------------------- | :--------------------- | :-------------- | :---------------------------------- | :----- | :---------- | :------------------------ |
| **Display**            | `.rl-type-display`     | `Newsreader`    | `clamp(2.375rem, 4.6vw, 4.25rem)`   | `400`  | `1.08`      | `-0.025em`                |
| **Headline**           | `.rl-type-headline`    | `Newsreader`    | `clamp(1.625rem, 2.5vw, 2.25rem)`   | `500`  | `1.18`      | `-0.018em`                |
| **Subheadline**        | `.rl-type-subheadline` | `Newsreader`    | `clamp(1.1875rem, 1.5vw, 1.375rem)` | `400`  | `1.30`      | `-0.01em`                 |
| **Body Large**         | `.rl-type-body-lg`     | `IBM Plex Sans` | `clamp(1rem, 1.15vw, 1.125rem)`     | `400`  | `1.65`      | `-0.005em`                |
| **Body**               | `.rl-type-body`        | `IBM Plex Sans` | `0.9375rem` (`15px`)                | `400`  | `1.62`      | `0`                       |
| **Body Small**         | `.rl-type-body-sm`     | `IBM Plex Sans` | `0.8125rem` (`13px`)                | `400`  | `1.55`      | `0`                       |
| **Small Label**        | `.rl-type-label`       | `IBM Plex Sans` | `0.75rem` (`12px`)                  | `500`  | `1.35`      | `0.02em`                  |
| **Eyebrow Label**      | `.rl-type-eyebrow`     | `IBM Plex Mono` | `0.6875rem` (`11px`)                | `500`  | `1.35`      | `0.14em` _(uppercase)_    |
| **Navigation**         | `.rl-type-nav`         | `IBM Plex Sans` | `0.875rem` (`14px`)                 | `500`  | `1.20`      | `0.01em`                  |
| **Wordmark**           | `.rl-type-wordmark`    | `Newsreader`    | `1.3125rem` (`21px`)                | `500`  | `1.00`      | `-0.015em`                |
| **Technical Metadata** | `.rl-type-mono`        | `IBM Plex Mono` | `0.6875rem` (`11px`)                | `400`  | `1.45`      | `0.06em` (`tabular-nums`) |

---

## 4. Spacing, Layout & Surface Rhythm

| Category              | Token                                   | Value                                                           | Notes                                                                         |
| :-------------------- | :-------------------------------------- | :-------------------------------------------------------------- | :---------------------------------------------------------------------------- |
| **Page Gutters**      | `--rl-gutter-x`                         | `clamp(1.25rem, 5vw, 4rem)`                                     | `20px` mobile · `40px` tablet · `64px` desktop                                |
| **Max Widths**        | `--rl-max-w-{form,narrow,content,wide}` | `400px` · `640px` · `1088px` · `1360px`                         | `.rl-container`, `--narrow`, `--wide`; prose measure `48ch`                   |
| **Section Spacing**   | `--rl-section-y-{sm,md,lg}`             | `3.5–5.5rem` · `4.5–7.5rem` · `6–10rem`                         | Generous vertical breathing room                                              |
| **Navigation Height** | `--rl-nav-height` / `-mobile`           | `72px` (`4.5rem`) / `64px` (`4rem`)                             | Minimal public top rail                                                       |
| **Button Dimensions** | `--rl-btn-height-{sm,md,lg}`            | `36px` (`px: 16px`) · `44px` (`px: 24px`) · `50px` (`px: 30px`) | `8px` icon-to-label gap                                                       |
| **Border Radii**      | `--rl-radius-{sm,md,lg,pill}`           | `4px` · `8px` · `12px` · `9999px`                               | Pill CTAs (`9999px`), architectural inputs (`8px`), cards (`12px`)            |
| **Surface Spacing**   | `--rl-surface-pad-{sm,md,lg}`           | `16px` · `24px` · `36px`                                        | Paired with restrained shadows (`--rl-shadow-subtle`, `--rl-shadow-elevated`) |

---

## 5. Shared Control Specifications

| Control              | Class(es)                                                     | Specification                                                                                                                                                                                                                                                                    |
| :------------------- | :------------------------------------------------------------ | :------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Primary Button**   | `.rl-btn.rl-btn--primary`                                     | Charcoal `#252720` fill, `#F5F2EA` ink, pill radius (`--rl-radius-pill`, optional `.rl-btn--rect` for `8px`), `44px` default height (`--lg` `50px` for hero `"Discover RELAY"`). Hover transitions to Deep Sage `#364739` with `-1px` lift; disabled uses `#E6E1D5` / `#73766C`. |
| **Secondary Button** | `.rl-btn.rl-btn--secondary`                                   | Elevated Ivory `#FAF8F2` fill, `#252720` ink, `1px solid #74786E` border. Hover shifts to `#EDE9DF` with `#364739` border and ink.                                                                                                                                               |
| **Navigation Link**  | `.rl-nav-link`                                                | Transparent `36px`-tall inline flex link in `#4A4D44` (`14px`, `500`), transitioning to `#252720` with a `1.5px` `#445847` animated bottom hairline on hover or `[aria-current="page"]`.                                                                                         |
| **Text Link**        | `.rl-text-link`                                               | Accessible Sage `#445847` with `1px` offset underline (`0.22em`), darkening to `#252720` on hover.                                                                                                                                                                               |
| **Form Input**       | `.rl-input`, `.rl-label`, `.rl-field-help`, `.rl-field-error` | `44px` height, `#FAF8F2` surface, `8px` radius, `1px solid #74786E` border. Focus uses `#364739` border + `3px` sage halo (`--rl-color-focus-halo`). `[aria-invalid="true"]` switches border to `#9E2B25` and tint to `#F7EBE9`.                                                 |
| **Focus State**      | `.rl-focus-ring` & `:focus-visible`                           | Consistent `2px solid #364739` (`8.87:1` on `#F5F2EA`) with `3px` offset (`2px` on compact nav links) across all interactive controls.                                                                                                                                           |

---

## 6. Motion & Reduced-Motion Support

- **Easing & Timings:** `--rl-ease-editorial: cubic-bezier(0.22, 1, 0.36, 1)`, durations `160ms` (fast), `260ms` (base), `480ms` (slow).
- **Reduced Motion:** Both `@media (prefers-reduced-motion: reduce)` and `:root[data-reduce-motion="true"]` clamp scoped control transitions to `0.01ms` and remove hover vertical translation inside `.relay-landing` / `[data-relay-surface="landing"]`.
