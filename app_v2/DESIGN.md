# Snaggit AI — design & interaction rules

Everything here was asked for by the owner and verified on iPhone (Telegram Mini App). Keep it when changing the UI.

## Brand
- Language: **English everywhere** (UI, PDFs, Telegram texts). User names may be in any script.
- Font: **Lexend** (UI). Logo: wordmark `snaggit` + `AI` on the same baseline, same colour, `AI` in **Outfit 500, 16px** (not bold, not smaller).
- Colours (CSS vars in `src/part1.html :root`, light/dark via `light-dark()`):
  - green `--g #007E50`, dark green `--gd #00603D`, text-green `--gt` (#007E50 light / #3CC48F dark)
  - severity: Critical `#E5484D`, Medium `#F59E00`, Minor `#AABF2F`, Compliant = green
  - dark theme base: bg `#0B120F`, card `#131B17`, line `#25302A`
- Report PDF look (from the sample report Creek Vista Heights A1605): green #007E50 accents, Lexend, cover/info/summary/zone/conclusion/thanks backgrounds in `static/tpl`.
- Dashboard design reference = the owner's mockup PDF; functionality = the existing Telegram bot. Never copy features from design references.

## Layout
- Green top bar **52px, identical in every section** (grid rows `auto 1fr`, aside `align-self:start`).
- Phone: bottom tab bar (Dashboard · Inspections · Reports · Inspectors); screen actions live in `.mbar` right above it.
- Sheets slide from the bottom: 6px green top border, radius 16–22px, sticky action bar (`.sk`) at the bottom.
- No horizontal scrolling anywhere except wide tables inside `.scroll`. `overscroll-behavior:none`, sheets `touch-action:pan-y`.
- Touch targets ≥ 44px. Bottom bars hide while typing (`html.kb`).

## Motion (Apple-like)
- Slide/settle curve `cubic-bezier(.32,.72,0,1)`; spring/pop `cubic-bezier(.34,1.45,.64,1)`.
- Sheet in/out `.45s` transform only, backdrop fades; content swap (Save & next) = short slide-in.
- Press feedback: buttons `scale(.96)`, rows/tiles `scale(.98)`.
- Page change: 8px fade-up `.32s` with fill-mode **backwards**, class removed on `animationend`.
  ⚠ Never leave a transform animation (fill `both/forwards`) on a container: it becomes the containing block for `position:fixed` children and the bottom bars vanish off-screen.
- Lists (zones): FLIP animation on every change, staggered entrance with fill **backwards** (fill `both` blocks drag transforms), arrows ↑↓ use the spring curve, delete = fade+shrink then remove.
- Drag: handle ⠿ only, row follows finger, clamped inside the list, neighbours slide, auto-scroll near edges, haptic tick per slot, Telegram vertical swipes disabled.
- Respect `prefers-reduced-motion`.

## Keyboard (Telegram on iPhone) — one motion rule
Telegram iOS shows the keyboard over the page first and shrinks the web view **after** it is up. To keep one smooth motion:
1. Sheet container is pinned to the full height (`--fullH`), never resized with the view.
2. Keyboard room = `#shb::after` spacer `height:var(--kb)`; sticky bar `bottom: … + var(--kb)` (rides above the keyboard). Lock the sheet's height while `--kb>0`.
3. Keyboard height is learned (localStorage `kbH`, first guess 42% of screen).
4. Opening the keyboard from a tap (e.g. choosing a severity): focus a 1px sticky proxy input first, glide the real field above the predicted keyboard with a JS scroll (280ms ease-out cubic, starting in the same frame), then move focus to the field.
5. Enter in detail forms = next field (`enterkeyhint=next/done`).
6. Close from a text field: set `--kb:0`, blur, slide the sheet — one motion; save in background after.
7. Removed focused elements fire no `focusout`: a 1s ticker clears `html.kb`.

## Content rules
- Zone templates (from 317 real inspections): Studio, 1BR, 2BR, 2BR+maids, 3BR, Townhouse, Villa; choosing one fills Type and Number of rooms. "Often added" chips for extra zones.
- Rename / reorder / remove zones only in **Arrange**; no Rename or "Item without photo" inside a zone.
- Bulk photos → small tiles → tap tile → 4 severity buttons + description.
- Compliant (regular): default **"Functionality confirmed"** + one-tap chips "Functional & compliant", "In good condition", "No issues observed" (toggle, comma-joined). De-snagging: "Mentioned item is rectified" / "Mentioned item is not rectified". × clears the description.
- A zone counts as done only when every photo has a status. Dashboard "Inspection status" = active + completed today (Dubai day); Stop removes from the list.
- Active time = each action adds up to 10 s; idle not counted.
- PDF progress: floating pill (ring + stage + ETA) → tap → sheet with 5 stages; Build PDF locked while building; Telegram gets one message edited in place, then the PDF. Manager always receives the PDF.
