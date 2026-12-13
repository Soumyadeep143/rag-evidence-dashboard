# Responsive test report

Measured on the live deployment, https://rag-evidence.vercel.app, on 2026-12-13
with the cloud browser at each viewport below (frontend build 4572517, API build
d15745e). Not eyeballed: `document.documentElement.scrollWidth` against
`window.innerWidth`, a count of elements whose right edge passes the viewport
(excluding elements inside a `.table-wrap`, which scroll by design), the rendered
width of each stacked table, the number of `h1` elements, and the number of
visible error banners.

| Viewport | scrollWidth / innerWidth | Elements past the edge | Table width | h1 | Error banners |
| --- | --- | --- | --- | --- | --- |
| 320x568 | 320 / 320 | 0 | 250 px | 1 | 0 |
| 360x800 | 360 / 360 | 0 | 290 px | 1 | 0 |
| 375x812 | 375 / 375 | 0 | 305 px | 1 | 0 |
| 390x844 | 390 / 390 | 0 | 320 px | 1 | 0 |
| 430x932 | 430 / 430 | 0 | 360 px | 1 | 0 |
| 600x960 | 585 / 600 | 0 | 515 px | 1 | 0 |
| 768x1024 | 753 / 768 | 0 | 663 px | 1 | 0 |
| 1024x768 | 1009 / 1024 | 0 | 919 px | 1 | 0 |
| 1280x800 | 1265 / 1280 | 0 | 990 px | 1 | 0 |
| 1366x768 | 1351 / 1366 | 0 | 990 px | 1 | 0 |
| 1440x900 | 1425 / 1440 | 0 | 990 px | 1 | 0 |
| 1920x1080 | 1905 / 1920 | 0 | 990 px | 1 | 0 |

Console errors after the pass: 0. At 600 px and wider the 15 px gap between
scrollWidth and innerWidth is the vertical scrollbar, not content overflow.

## What changed to get here

- Below 600 px the eval, corpus and recent-search tables stop being tables: rows
  become labelled cards (`table.rt`, `data-label` per cell, `::before` renders the
  column name). Before this the eval table was 670 px wide at a 390 px viewport and
  reachable only by scrolling inside its container.
- The passage header wraps below 600 px, so the similarity meter drops under the
  title instead of squeezing the heading path into a few characters per line.
- Stat cards flex to an 88 px minimum so the four stats reflow instead of overflowing.

## What is not measured here

- Touch target sizes and focus order were not measured. The controls are native
  inputs and buttons 34-44 px tall, which is an inspection, not a test.
- No real device was used. These are Chrome viewport emulations, with an iPhone user
  agent below 430 px.
- Each state (empty, error, degraded) was not screenshotted at all twelve sizes. The
  normal case was measured at all twelve; the states are covered by backend tests
  and one local capture.

## Second pass (2026-12-14): scripted interaction and overflow sweep

Playwright (Chromium headless) against the local build and a local API on a real
Postgres with two collections. Not a screenshot-only pass: it fills the form,
clicks through the new panels, and reads the DOM.

| Viewport | `document.scrollWidth` | `window.innerWidth` | Elements past the right edge | Console errors |
| --- | --- | --- | --- | --- |
| 320 × 568 | 320 | 320 | 0 | 0 |
| 390 × 844 | 390 | 390 | 0 | 0 |
| 768 × 1024 | 768 | 768 | 0 | 0 |
| 1440 × 900 | 1440 | 1440 | 0 | 0 |

Interactions asserted in the same run:

- the scope picker renders one chip per collection plus "Every collection", and
  selecting a collection scopes the search (`scoped to fastapi-docs` pill, 6 passages)
- "Compare configurations" renders three columns (strict, baseline, loose) with a
  kept count and a would-answer pill each
- saving the current question as a test query and running it returns a stored run
  summary (best 0.825, 6 passages kept)
- adding an evaluation case succeeds and the case appears in the table
- the corpus panel exposes a file input for markdown and text

The comparison card stacks to one column below 600px and the tables become labelled
cards, both from the existing breakpoint rules; no new fixed widths were introduced.
