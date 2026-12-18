# Console design system

The console uses semantic `--ob-*` tokens in both themes. `--ob-color-*` covers
canvas, surfaces, text, borders, accent, status, focus, selection, and overlays.
Typography uses `--ob-font-*`, `--ob-text-*`, and `--ob-weight-*`; spacing is
`--ob-space-1..10`. Radius, shadow, motion, z-index, and shell dimensions use
`--ob-radius-*`, `--ob-shadow-*`, `--ob-duration-*`, `--ob-ease`,
`--ob-z-*`, and the `--ob-nav-*` / `--ob-content-max` layout tokens.

| Token family | Includes |
| --- | --- |
| Color | `--ob-color-canvas`, `--ob-color-surface*`, `--ob-color-ink`, `--ob-color-text`, `--ob-color-muted`, `--ob-color-line*`, `--ob-color-accent*`, `--ob-color-danger*`, `--ob-color-warning*`, `--ob-color-focus`, `--ob-color-highlight` |
| Type | `--ob-font-sans`, `--ob-font-serif`, `--ob-font-mono`, `--ob-text-xs..2xl`, `--ob-weight-regular`, `--ob-weight-medium` |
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
