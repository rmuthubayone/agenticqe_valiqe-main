---
name: BayOne VALIQE
description: Agent-Powered Assurance - the portal on the BayOne Purpl design system
colors:
  purpl-magenta: "#cc297a"
  purpl-magenta-deep: "#a01e61"
  purpl-magenta-mist: "#fce4f0"
  purpl-plum: "#844190"
  purpl-plum-mist: "#f0e5f2"
  ink: "#171717"
  graphite: "#525252"
  steel-line: "#e5e5e5"
  steel-line-strong: "#d4d4d4"
  canvas: "#f5f5f5"
  panel: "#ffffff"
  panel-quiet: "#fafafa"
  signal-success: "#16a34a"
  signal-warning: "#d97706"
  signal-error: "#dc2626"
  signal-info: "#2563eb"
typography:
  headline:
    fontFamily: "Figtree, -apple-system, Segoe UI, Roboto, Arial, sans-serif"
    fontSize: "22px"
    fontWeight: 600
    lineHeight: "30px"
    letterSpacing: "-0.01em"
  title:
    fontFamily: "Figtree, -apple-system, Segoe UI, Roboto, Arial, sans-serif"
    fontSize: "16px"
    fontWeight: 600
    lineHeight: "24px"
  metric:
    fontFamily: "Figtree, -apple-system, Segoe UI, Roboto, Arial, sans-serif"
    fontSize: "28px"
    fontWeight: 700
    lineHeight: "34px"
    letterSpacing: "-0.01em"
  body:
    fontFamily: "Nunito Sans, -apple-system, Segoe UI, Roboto, Arial, sans-serif"
    fontSize: "14px"
    fontWeight: 400
    lineHeight: "20px"
  table:
    fontFamily: "Nunito Sans, -apple-system, Segoe UI, Roboto, Arial, sans-serif"
    fontSize: "13px"
    fontWeight: 400
    lineHeight: "20px"
  label:
    fontFamily: "Nunito Sans, -apple-system, Segoe UI, Roboto, Arial, sans-serif"
    fontSize: "12px"
    fontWeight: 600
    lineHeight: "18px"
  chip:
    fontFamily: "Nunito Sans, -apple-system, Segoe UI, Roboto, Arial, sans-serif"
    fontSize: "11px"
    fontWeight: 600
    lineHeight: "16px"
  mono:
    fontFamily: "Consolas, Cascadia Mono, ui-monospace, monospace"
    fontSize: "12.5px"
    fontWeight: 400
rounded:
  sm: "4px"
  md: "8px"
  full: "9999px"
spacing:
  xs: "4px"
  sm: "8px"
  md: "12px"
  lg: "16px"
  xl: "20px"
  page: "24px"
components:
  button-primary:
    backgroundColor: "{colors.purpl-magenta}"
    textColor: "{colors.panel}"
    rounded: "{rounded.sm}"
    padding: "6px 12px"
    height: "32px"
  button-primary-hover:
    backgroundColor: "{colors.purpl-magenta-deep}"
  button-secondary:
    backgroundColor: "{colors.panel}"
    textColor: "{colors.ink}"
    rounded: "{rounded.sm}"
    padding: "6px 12px"
    height: "32px"
  button-danger:
    backgroundColor: "{colors.signal-error}"
    textColor: "{colors.panel}"
    rounded: "{rounded.sm}"
    padding: "6px 12px"
  input:
    backgroundColor: "{colors.panel}"
    textColor: "{colors.ink}"
    rounded: "{rounded.sm}"
  card:
    backgroundColor: "{colors.panel}"
    rounded: "{rounded.md}"
    padding: "20px"
  chip:
    textColor: "{colors.ink}"
    rounded: "{rounded.full}"
    padding: "2px 8px"
  nav-item-active:
    backgroundColor: "{colors.purpl-magenta-mist}"
    textColor: "{colors.purpl-magenta-deep}"
    rounded: "{rounded.md}"
    padding: "6px 10px 6px 36px"
---

# Design System: BayOne VALIQE

<!-- Binding source: the BayOne Purpl design system. Its tokens live in agent/intelligence/ui/css/app.css (:root primitives, then the platform's names mapped onto them; dark theme derived). This file records them; where this file and Purpl disagree, Purpl wins and this file is corrected. -->

## Overview

**Creative North Star: "The Control Room"**

VALIQE is where engineers watch agents work and step in when a person is needed. Like a good control room, it is calm under load: many live facts on quiet neutral surfaces, every reading in the same place every time, and colour reserved for what needs attention. Magenta means "act here"; status colours mean "this changed"; everything else stays grey so those two signals carry.

Density is a feature, not a problem to design away. Engineers spend long sessions in tables of tests, steps, keywords and findings; the system serves them with tight rhythm on a 4px grid, compact controls, tabular figures and monospace for anything a machine wrote. Leads and UAT testers get the same screens with verdicts first and details one level down.

The visual identity is BayOne Purpl, applied without reinterpretation: magenta primary, plum secondary, Figtree headings, Nunito Sans text, soft elevation. The plum-to-magenta gradient is a brand moment, never a working-screen decoration.

**Key Characteristics:**
- Neutral canvas, white panels, one magenta action per view.
- Status shown by colour plus text or icon, never colour alone.
- Compact 32px controls, 13px tables, 4px spacing grid.
- Live work (jobs, runs) shown as strips, chips and logs that update in place.
- Light and dark themes from the same Purpl ramps.

## Colors

Purpl's palette: a saturated magenta and a deep plum over a cool neutral ramp, with standard status signals.

### Primary
- **Purpl Magenta** (#cc297a): the one main action of a view (primary button), links, the active tab underline, focus rings, the selected navigation item's text. In dark theme it lightens one step (#e85ea8) for contrast.
- **Deep Magenta** (#a01e61): hover and pressed state of primary actions.
- **Magenta Mist** (#fce4f0): soft fills behind active navigation, toggles that are on, selected rows. Text on it is Deep Magenta (#a01e61) in light theme, never Purpl Magenta (4.2:1 fails AA).

### Secondary
- **Purpl Plum** (#844190): secondary emphasis and categorisation (a fourth series, a "P2" marker); never competes with the primary action.
- **Plum Mist** (#f0e5f2): soft plum fills.

### Neutral
- **Ink** (#171717): primary text.
- **Graphite** (#525252): secondary text, labels, table headers.
- **Steel Line** (#e5e5e5) and **Strong Steel** (#d4d4d4): dividers, table rules, control outlines.
- **Canvas** (#f5f5f5): the page background behind panels.
- **Panel** (#ffffff) and **Quiet Panel** (#fafafa): cards, tables, the sidebar; quiet panel for nested or flat cards.

### Status
- **Success** (#16a34a), **Warning** (#d97706), **Error** (#dc2626), **Info** (#2563eb), each with a light fill (#dcfce7, #fef3c7, #fee2e2, #dbeafe) for chips and banners.

### Named Rules
**The One Action Rule.** Each view has at most one filled magenta button. Every other action is a secondary (outlined) or ghost button.

**The Signal Rule.** Status colours are for status only (pass, fail, warning, info). They never decorate, categorise or brand.

**The Brand Moment Rule.** The plum-to-magenta gradient (64deg, #48224e → #66316f → #a01e5e) appears only on brand moments: the sign-in screen, the brand mark, reports and exported covers. Never on buttons, cards, charts or working screens.

**The Purpl-Only Rule.** No colour outside the Purpl ramps and status set. A new need maps to an existing token; a missing token is a decision for the owner, not a new hex.

## Typography

**Display Font:** Figtree (with -apple-system, Segoe UI, Roboto, Arial)
**Body Font:** Nunito Sans (with -apple-system, Segoe UI, Roboto, Arial)
**Mono Font:** Consolas (with Cascadia Mono, ui-monospace)

**Character:** Figtree's geometric confidence for headings and figures; Nunito Sans' soft, open shapes keep long tables readable. Monospace marks anything machine-made: selectors, logs, file paths, commands.

### Hierarchy
- **Headline** (600, 22px, 30px): one page title per screen.
- **Title** (600, 16px, 24px): section headings inside a page.
- **Subtitle** (600, 14px, 20px): card and panel headings.
- **Metric** (700, 28px, 34px): KPI figures, with a 13px graphite label under them.
- **Body** (400, 14px, 20px): running text and forms.
- **Table** (400, 13px, 20px): table cells; headers 12px 600 graphite.
- **Label** (600, 12px, 18px): form labels and small meta.
- **Chip** (600, 11px, 16px): chips, badges and pills only; nothing in the interface is smaller.
- **Levels:** one h1 per screen (the page title; a screen whose title is an input has a screen-reader h1); each card's heading is an h2 at the Subtitle size; a heading inside a card is an h3. No level is skipped.
- **Mono** (12.5px): code, selectors, logs, paths.

### Named Rules
**The Machine Text Rule.** Anything an engine wrote or a person must copy exactly (a selector, a path, a command, a log line) is monospace; nothing else is.

## Layout

Two-column app frame: a 272px sticky sidebar and a fluid main column with a 56px sticky top bar. Pages pad 24px with 64px at the bottom. Spacing follows a 4px grid (4, 8, 12, 16, 20, 24); controls in a toolbar sit 8px apart; cards pad 20px. Tables take the full width of their card and keep their header labels on one line. Long logs and tables scroll inside their panel, not the page, where the page would otherwise grow unbounded.

## Elevation & Depth

Soft, ambient elevation on light; tonal layering on dark. Light theme: cards sit on the canvas with a small shadow (0 1px 3px rgba(0,0,0,.08), 0 1px 2px rgba(0,0,0,.06)); dialogs and drawers use the large shadow (0 20px 24px -4px rgba(0,0,0,.10)). Dark theme drops card shadows for a 1px inset line. Controls are outlined with a 1.5px inset ring rather than a border, so focus can thicken it without shifting layout.

### Named Rules
**The Quiet Surface Rule.** Depth separates layers (page, card, dialog); it never decorates. A card inside a card is flat (quiet panel, 1px line).

## Shapes

Gently rounded and consistent: controls and inputs 4px, cards and panels 8px, chips and badges fully round. No other radii.

## Components

### Buttons
- **Shape:** gently rounded (4px), 32px high, 6px 12px padding, 600 weight; small variant 24px high, 12px text.
- **Primary:** magenta fill, white text; hover deep magenta. One per view.
- **Secondary:** white fill with a 1.5px strong-steel inset ring; hover canvas grey.
- **Ghost:** no fill or ring; hover magenta mist with magenta text. For row actions and menus.
- **Danger:** error red fill, white text; only on the button that confirms a destructive action, in its dialog. The trigger (Delete, Remove, Stop, Cancel a job) is a secondary button with error-red text (ink in dark theme), and it always asks first.
- **Small and disabled primaries** look secondary: a small button is never the view's one action.
- **Link button:** magenta 600 text, no fill, for an action that opens something on the same page (a test's steps); a real link goes somewhere.
- **Disabled:** 50% opacity, not-allowed cursor.
- **Icons:** the line family in `agent/intelligence/ui/js/icons.js` (24px grid, 1.75 stroke, drawn at 16px), never a Unicode glyph or an emoji; an icon-only button carries its name in `aria-label` or a screen-reader label, and a `title`.

### Chips and badges
- **Status chips** (11px, 600, fully round): ink text on the status's light fill; the status colour is carried by a 6px dot before the label and a 1px ring (status text in its own colour fails AA at this size). Quiet fill, no ring, for skipped or stopped.
- **Toggle chips:** outline when off; Magenta Mist fill, magenta ring and Deep Magenta text when on (never a filled magenta: that is the view's one action).
- **Badges** (11px, 600, fully round, 1px outline): small facts beside a name (source, override, risk), ink text with a status dot when they carry a status.
- **Category badges** (a framework, a kind): the plain badge, ink text and a strong-steel outline, the same for every category; the name carries the meaning (The Signal Rule: no colour per category).

### Cards / Containers
- **Corner Style:** 8px.
- **Background:** panel white; quiet panel for flat or nested cards.
- **Shadow Strategy:** small shadow on light, 1px inset line on dark (see Elevation).
- **Internal Padding:** 20px.

### Inputs / Fields
- **Style:** panel fill, 1.5px strong-steel inset ring, 4px radius; placeholders in #737373 (#a3a3a3 in dark theme), 4.5:1 or more.
- **Focus:** ring turns magenta plus a 3px soft magenta halo.
- **Disabled:** 50% opacity on a quiet panel.
- Toolbar labels sit above their control: 12px 600 graphite.

### Navigation
- **Sidebar:** white (dark: #262626). The portal: sections with 13px 600 headings that fold, each heading with its 16px line icon (the current section's icon in Deep Magenta); items 13px, indented under the heading text (6px 10px 6px 36px), 8px radius, with the plan priority as a plain pill (graphite text, strong-steel ring: a plan, not a status) and a screen not built yet in graphite. The standalone builder: two groups under plain 12px headings, an icon on each item. Hover canvas grey; the active item magenta-mist fill with Deep Magenta 600 text (light magenta in dark theme) and `aria-current="page"`.
- **Tabs:** 600 graphite labels; the active tab is magenta with a 2px magenta underline.
- **Top bar:** breadcrumb in graphite with the current page in ink, on one line (cut short with its full path as the title). Every button in it is secondary: the page's own action is the view's magenta one. Icon and label; under 1280px the icon only.
- **Notes:** quiet panel with a 1px line by default; status notes on their status's light fill. Magenta Mist is never a note's fill.

### Signature: Job progress
A build or run job shows its stages as a strip of chips that fill as each stage finishes, the stage now running, time left from earlier runs, and the log below, all updating in place. Status reads from chip colour plus its label. A build that ends at the run has the run as the strip's last chip. Once a build has ended it is shown by its verdict (judged by its run: Passed, Run failed, Partial…), never by the job's DONE, in lists and on its page; what it means comes above the log, the log folds when the page opens on an ended job, and when the run did not pass, Build again is the view's one magenta action. A list page is for reading: History first, the start form opens from the page's one action (New build).

## Do's and Don'ts

### Do:
- **Do** take every colour, font, radius, shadow and spacing value from the Purpl tokens in `agent/intelligence/ui/css/app.css` (`var(--…)`), never a literal.
- **Do** keep one filled magenta action per view (The One Action Rule).
- **Do** pair every status colour with its text or icon (WCAG 2.2 AA: never colour alone).
- **Do** keep text contrast at 4.5:1 or more (3:1 for large text and control outlines) in both themes.
- **Do** show focus with the magenta ring on every interactive element.
- **Do** use monospace only for machine text (The Machine Text Rule).

### Don't:
- **Don't** use the brand gradient on working screens, buttons, cards or charts (The Brand Moment Rule).
- **Don't** introduce a colour, font or radius outside Purpl (The Purpl-Only Rule).
- **Don't** use status colours to decorate or categorise (The Signal Rule).
- **Don't** nest shadowed cards; a card inside a card is flat.
- **Don't** add motion beyond Purpl's 150ms ease on hover, focus and open/close; respect reduced motion.
