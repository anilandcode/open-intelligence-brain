# Console design system

The console follows trulyagentic.io. The rules that shape every screen:

- One typeface, Inter. Page and section headings use weight 400 at a large size; emphasis is 500.
- Paper first. The console opens light, or follows the system setting, and keeps a saved choice.
- Buttons are pills at least 44px high, with one filled button per section.
- Prefer ruled lists to boxes for figures and rows.
- Red (`--ob-color-brand`) marks something held for a person. It is not decoration, apart from the 4px dot that grows in on a filled button's hover. The open page in the navigation is marked in ink.
- No text is smaller than 12px. Labels are sentence case in the same typeface; the fixed-width face is for code and identifiers.
- The architecture page follows the same tokens and has its own theme switch.
- Movement follows a click or explains a state. Reduced motion shows the finished state, and anything that moves by itself has a Pause movement button.
- The brain on Home is drawn from the workspace: a bright square is an approved fact, a red one is a proposal waiting for review.

These rules live in `design-system/truly.css`; movement components are in `web/src/motion/`.

The console uses semantic `--ob-*` tokens in both themes. `--ob-color-*` covers
canvas, surfaces, text, borders, accent, status, focus, selection, and overlays.
Typography uses `--ob-font-*`, `--ob-text-*`, and `--ob-weight-*`; spacing is
`--ob-space-1..10`. Radius, shadow, motion, z-index, and shell dimensions use
`--ob-radius-*`, `--ob-shadow-*`, `--ob-duration-*`, `--ob-ease`,
`--ob-z-*`, and the `--ob-nav-*` / `--ob-content-max` layout tokens.

| Token family | Includes |
| --- | --- |
| Color | `--ob-color-canvas`, `--ob-color-surface*`, `--ob-color-ink`, `--ob-color-text`, `--ob-color-muted`, `--ob-color-line*`, `--ob-color-accent*`, `--ob-color-danger*`, `--ob-color-warning*`, `--ob-color-focus`, `--ob-color-highlight` |
| Type | `--ob-font-sans`, `--ob-font-mono`, `--ob-text-xs..2xl`, `--ob-text-title`, `--ob-text-display`, `--ob-weight-regular`, `--ob-weight-medium` |
| Spacing and shape | `--ob-space-1..10`, `--ob-radius-sm..pill`, `--ob-shadow-card`, `--ob-shadow-pop` |
| Motion and layout | `--ob-duration-fast`, `--ob-ease`, `--ob-z-nav/pop/sheet`, `--ob-nav-height*`, `--ob-bottom-nav-height`, `--ob-content-max` |

## Layering and ownership

`design-system/index.css` loads last so its console tokens and component styles
win. Legacy CSS files are frozen: add no rules to them. New shell components
belong in `web/src/shell/`; console design-system CSS and token tests belong in
`web/src/design-system/`. New UI uses `ob-` classes and `--ob-` tokens.

## Breakpoints and accessibility

Compact navigation and Review panes apply at **880px and below**; the desktop
navigation moves secondary items into More at **1180px and below**. Keep visible
focus rings, accessible labels, keyboard operation, and touch targets of at
least 44px on mobile. Respect reduced-motion preferences and safe-area insets.

## Adding a token

Add semantic values to both the light and dark blocks in `tokens.css`. The
token tests verify that color families are complete and that design-system
references are defined.
