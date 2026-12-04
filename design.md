# Design: KipuStock

The locked system. Every Hallmark run reads this first and pages share it. Change it on purpose; the file is the rule.

## System
- Genre: modern-minimal
- Shape of the first page: Catalogue (storefront) · app screen (commercial workbench)
- Theme: Dose
- Axes: light/grotesk-sans/chromatic-green · posture: committed

## Tokens
`frontend/tokens.css` is the source of truth. The roles:
```css
:root {
  --color-paper: oklch(97.6% 0.011 88);  --color-paper-2: oklch(96.5% 0.02 160);  --color-paper-3: oklch(93% 0.036 160);
  --color-ink: oklch(21% 0.025 170);  --color-ink-2: oklch(31% 0.02 170);  --color-muted: oklch(49% 0.024 165);  --color-rule: oklch(86.5% 0.022 140);
  --color-accent: oklch(50% 0.13 160);  --color-accent-ink: oklch(99% 0.006 160);  --color-focus: oklch(45% 0.14 160);
  --font-display: "Schibsted Grotesk", ui-sans-serif, sans-serif;  --font-body: "Instrument Sans", ui-sans-serif, sans-serif;  --font-outlier: "DM Mono", ui-monospace, monospace;
  --radius-card: 14px;  --radius-pill: 999px;  --rule-hair: 1px;  --shadow-card: 0 1px 2px oklch(30% 0.03 165 / 0.08), 0 24px 48px -24px oklch(40% 0.08 165 / 0.35);
}
```
The spacing scale, the type scale, the easings and the durations are the scaffold's and live in `frontend/tokens.css`.

## Controls
- Primary: `--color-accent` fill with `--color-accent-ink` text · `10px` radius · `48px` height on storefront, `36px` height (44px hit target) on app workbench
- Secondary: `1px solid var(--color-rule)` outline on `--color-paper` · same radius and height

## Motion
- Character: calm; transform and opacity only (`--dur-micro` 120ms, `--dur-short` 220ms); under reduced motion everything ends at once.

## Variants
- `frontend/index.html` runs in `--scope app` (commercial arbitrage, inventory ledger, order queue and campaign tools): dense `36px` controls, tabular figures in `DM Mono`, fixed type steps, zero marketing hero.
- `frontend/tienda.html` and `frontend/catalogo.html` run as public commercial storefronts (`job: buy`): daylight product photography surfaces, direct PEN/USD pricing in tabular numerals, cart drawer and WhatsApp order handoff.

## Exports
`frontend/tokens.css` and `frontend/base.css` in this project.
