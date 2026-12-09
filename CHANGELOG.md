# Changelog

## [0.5.0] - 2026-12-09

### Added

- You can ask for Sentinel-2 or Landsat 8 and 9 scenes with little cloud, such as "cloud-free Sentinel-2 over Delhi in November 2025" or "Landsat 9 over Bhopal with under 20% cloud". The search keeps only scenes at or below that share of cloud, using the cloud cover ESA and USGS publish for each scene, which the STAC API carries. "Cloud-free" or "low cloud" with no number means 10% or less. A count takes the same limit, so it agrees with the scenes it puts on the map. A search that does not mention cloud applies no limit.
- A scene card shows the scene's cloud cover, for example "Cloud (%) 5.12 ESA". The agency's name links to its own record of the scene, where the same value is published.
- When a low-cloud search leaves satellites out or finds nothing, the answer says why: ISRO's satellites have no cloud value, and each satellite's cloud values start on a date the answer names, such as 14 December 2023 for Sentinel-2A and 2B.

## [0.4.2] - 2026-12-02

### Changed

- The conversation panel stays open until you close it. Clicking or panning the map, or clicking a footprint, no longer shrinks it, and a search no longer moves it from the Session tab to Scenes, so an answer about remote sensing stays in view while scenes are on the map. Show on map and the query form still open the Scenes tab. Clicking the logo at the left of the bar opens and closes the panel, as Esc and Ctrl+K do.
- An open scene's card shows at the bottom centre of the map with the panel open as well as shrunk.
- The bar's halo brightens to the GitHub button's strength while the panel is shrunk, and the panel slides open and shut smoothly instead of closing in a single frame.

### Fixed

- Answers about remote sensing carry their source numbers in the text, as 0.4.1 meant them to: a fact ends with a small superscript number that opens its source. In 0.4.1 the numbers appeared only when the model happened to write them, in fewer than half of the answers that listed sources. A number that matches no source, and the model's own pointers to its reference pages, no longer show in an answer.

## [0.4.1] - 2026-12-01

### Added

- The agent answers questions without putting anything on the map. "What sensors are finer than 5 m?" or "what products does NISAR have?" gets a list of products with their resolution, dates, access and how many scenes the catalogue holds. "Is there Sentinel-2 over Delhi in August?" or "how many LISS-4 scenes over Shimla in 2023?" gets the count, split by satellite, product, month or year and availability, and leaves the map as it was.
- A count's answer has a Show on map button, which puts exactly those scenes on the map straight away without asking the model again. Saying "yes", "show them", "plot those" or "put them on the map" does the same.
- The agent answers questions about remote sensing from the STAC API's reference library, which quotes a source for every fact: what a sensor's bands or radar modes are, what a product level such as GRD or L2A means, how radar or thermal imaging works, and which data suits a use such as flood or crop mapping. It explains in plain words, says what each term means the first time it uses one, names which of the archive's satellites the answer applies to, and ends with links to the sources. For a use it gives the library's overview and points to the methods to read, without advice of its own.
- A question that also asks about the archive, such as "what radar data is there for floods in Assam?", gets the archive's data first, from the product list or a count, and the explanation after it.
- Asked for data the archive does not hold, such as hyperspectral images, lidar or NISAR's L-band radar, the agent says the archive does not hold it and names where that data can be found.
- A search can name a kind of sensor or a part of the spectrum: "thermal scenes over Delhi" or "microwave data for Assam" finds the collections whose STAC API records carry that keyword.
- The product list says what each sensor sees (optical, radar, thermal and so on), what each product level means, and links each product to its sensor's fact sheet.

### Changed

- The agent puts scenes on the map only when they are asked for: a request to show, find or load scenes, a search typed on its own such as "Sentinel-2 over Delhi in August 2026", or a follow-up that narrows the scenes already on the map.
- The agent searches broad requests instead of turning them down. Every satellite over a small area, a city or a month of all of India now runs, as does one sensor or one product with no area. Only every satellite over all of India, or with no area, across more than 20 years is turned down, with the ways to narrow it. The query form uses the same rule.
- A question about the scenes on the map, such as "why isn't Sentinel-1C there?" or "how many are Ready?", is answered in the chat and the scenes stay on the map. A search that finds nothing never clears the map.
- The agent's answers are short and plain. The answer comes first, numbers and dates are given as the catalogue holds them, there are no bold labels or headings, and an answer ends with its last fact instead of an offer to do more. The weekly-update note appears only when the newest scenes are asked for.
- An answer no longer says that nothing was put on the map.
- An answer has no bold text, and its links go only to addresses the archive or its library gave in the conversation, so it cannot show a source of its own making. A list of sources stays only when it links a real page.
- An answer about remote sensing states its facts plainly and ends with the sources they come from, without mentioning the library behind it. When no source answers the question, the agent says it does not have the answer and points to the sources to check.
- Facts in an answer carry small superscript numbers, such as [1,2], and each number opens the source it comes from. The sources list at the end of the answer is numbered to match and gives each source's title and publisher.

### Fixed

- A search over a place that finds nothing says whether the same satellites and dates have scenes elsewhere, for example "11 Sentinel-1C SLC scenes in 2026, none over Shimla", instead of reporting nothing with no reason.
- A search with more than 1,000 scenes reports how many are Ready, Archived, On order and Priced across all of them, instead of only across the newest 1,000.
- Every satellite keeps its name and its product levels when the STAC API is busy as the explorer starts. The explorer used to read all 79 collections at once, the STAC API turned some of those reads away as too many, and those collections showed upper-case names such as SENTINEL-2A with no product levels until the next restart, so a Level-2A search found nothing there. It now reads eight at a time, tries a turned-away read again after the wait the STAC API asks for, takes satellite names from bhd's product list when a read still fails, and reads the catalogue again on the next search instead of keeping the gaps.

## [0.4.0] - 2026-11-27

### Added

- The Scenes tab shows every scene a search finds, not only the newest
  1,000. The STAC API counts the whole result for the date graph, the rows
  and the totals, and a spinner shows while it counts. The scene strip
  loads 100 scenes at a time as it scrolls, and the date window reaches any
  date in the result. A search too big for the STAC API to count says how
  to narrow it.
- The map refits to the footprints it shows when satellites, sensors or
  products are chosen, when Clear filters is pressed, when the date window
  is let go, and when the chosen scenes are removed, once the panels have
  stopped moving.
- A click on a footprint on the map opens its scene, with its card and its
  quicklook, and the map stays where it is. The other footprints stay as
  faint outlines, so a click on one of them opens that scene instead, and a
  click inside the open scene closes it. Where footprints stack, the click
  opens the newest scene of the product with the smallest footprints.
- Arrows on the edges of the scene card, and the comma and full stop keys,
  step to the older or newer scene on the same footprint (the same path and
  row, or the same Sentinel-2 tile) among the scenes the map shows. The card
  slides to the next scene, and its quicklook fades in over the last one.

### Changed

- The agent gives the real number of scenes a search matches, the oldest
  scene's date and the count for each satellite and sensor, where it
  described only the newest 1,000. It does not search every satellite over
  all of India or everywhere: it asks for a satellite, a sensor or a smaller
  area instead, and the query form flags such a search the same way.
- The scene count under the rows, the count in the palette's bar and the
  number on the Scenes tab count what is on show: the satellite, sensor or
  product opened, within the date window, as in "196 of 3,497 scenes".
- The map draws the scenes the strip holds, as outlines with no fill, so a
  busy result no longer turns the map solid.
- The bhd commands copied for a query's scenes count every scene the query
  found, so a result bigger than the newest 1,000 downloads the whole saved
  search.
- A session saved before this change runs its search again when it is
  reopened, so its Scenes tab shows the whole result too.
- A click on a scene card in the strip zooms the map to that scene. Ctrl,
  Cmd and Shift clicks, which add scenes to the selection, leave the map
  where it is.

## [0.3.3] - 2026-11-26

### Added

- The Scenes tab opens a satellite into its sensors and a sensor into its
  products. Clicking a row's name lists what is inside it, and the date
  graph, the scene strip and the map show only its scenes. A breadcrumb
  leads back up, and Esc goes up one level from the rows. The coloured
  square beside a name chooses rows to compare: satellites, the sensors of
  one satellite, or the products of one sensor. Going back up brings back
  the rows chosen there before. A session reopens at the level its rows
  were chosen at.

### Changed

- Clicking a satellite's name in the Scenes tab opens it. Choosing several
  satellites moves to the coloured square beside each name.
- Names in the Scenes tab show in full: the name column fits the longest
  name, up to half the tab.
- The rows scroll inside their chart, so the scene strip stays in view, and
  "Hide rows" folds them away. The open panel's height limit rises from
  512 to 576 px to give them room. On a window too short for two rows and
  the strip, the tab scrolls instead of the rows running into the scene
  count.

## [0.3.2] - 2026-11-23

### Changed

- The download commands use bhoonidhi-downloader 0.6.0. For one satellite
  they name it as `--sat SAT --sen SEN --prod PROD`; several satellites
  still go as repeated `--sat SAT:SEN:PROD`.

### Fixed

- A product whose portal name has no suffix, such as
  `ResourceSat-2_AWIFS`, shows as `Others` in the query form and the
  archive list when its sensor also has named products, and picking it
  searches that product alone. Before, it showed as the standard product
  and picking it searched the whole sensor. Its download commands use
  `--prod Others`.
- Products the portal no longer lists but whose scenes the STAC API
  holds, such as IRS-1A's original LISS1 and LISS2 products, stay in the
  query form and the archive list, marked "No longer in the portal's
  product list". Their download commands find their scenes: before, the
  commands for an original IRS-1A scene searched only the Level-2
  product.

## [0.3.1] - 2026-11-14

### Security

- The API's certificate bundle, certifi, moves from 2026.7.22 to
  2026.10.23. That release removes three emSign root certificates
  (emSign ECC Root CA - G3, emSign Root CA - C1 and emSign ECC Root
  CA - C3), its fix for the advisory about compromised emSign
  intermediate CA keys. The API checks its own HTTPS requests against
  this bundle: the STAC API, the place search and the quicklook images.
  The Anthropic client checks against the image's system certificates
  instead.
- Next.js moves from 16.3.6 to 16.4.6, past the advisories published for
  16.3, among them remote code execution in `use cache` functions and in
  the image optimizer. The image serves the static export and runs no
  Next.js server, so none of them reached the live site.
- The lockfile resolves the build and lint tools' dependencies to
  versions without known advisories: undici, systeminformation, zod,
  source-map-js, fast-uri and ip-address. The shadcn CLI moves to 4.23.0
  inside its range, which drops the old MCP SDK and the Express server it
  pulled in, with proxy-addr, body-parser, qs, hono and
  @hono/node-server. None of these is in the image.

## [0.3.0] - 2026-11-12

### Added

- The chat can answer with Claude through Anthropic's API
  (`MODEL_PROVIDER=anthropic`). The model, how hard it works on each step,
  whether it thinks first, how much one step may write and how long the
  start of each request stays cached are settings (`ANTHROPIC_*`). Any
  OpenAI-compatible server works as before and stays the default.
- `MODEL_FALLBACK` names a second model that answers by itself when the
  first one fails: no connection, overloaded, rate limited, out of credit,
  a refused key, or a budget reached. A failure halfway through an answer
  carries on with the fallback, and the visitor sees no error.
- Spend ceilings per UTC day and calendar month (`MODEL_BUDGET_DAILY_USD`,
  `MODEL_BUDGET_MONTHLY_USD`), counted from each answer's tokens and kept
  across restarts. Past one, the fallback answers until the day or month
  ends.
- Each answer writes one `model_usage` log line with the model, its steps,
  the tokens and the cost, and `/api/health` shows which model answers now
  and why.
- `MODEL_HISTORY_TURNS` sends only the last few turns of a long
  conversation whole, and the older ones as just the question and the
  answer. By default every turn is sent whole, as before.

### Changed

- When a chat search finds more scenes than the 1,000 it shows, the agent
  is also told the date of the oldest matching scene, so a question such as
  "how far back do LISS-3 scenes over Punjab go" gets the archive's real
  start date.
- When no model can answer, the chat shows one plain message pointing to
  the query form, instead of the model server's error text.
- `OPENAI_BASE_URL` and `OPENAI_MODEL` are needed only when an
  OpenAI-compatible server answers. A setting the chosen model needs and
  lacks stops the server at start with its name, where Compose stopped
  before.

## [0.2.1] - 2026-10-05

### Fixed

- A question or query with a resolution limit and no satellite named, such
  as "finer than 5 m" anywhere since 2000, answers in under a second
  instead of failing after a minute. The search now leaves out every
  satellite whose finest resolution is coarser than the limit, as the
  query form's "left out" note already said.

## [0.2.0] - 2026-10-03

### Added

- The scene card's "STAC Item" button opens the scene's item from the STAC
  API in a new tab. `STAC_PUBLIC_URL` names the STAC API's address for
  visitors' browsers when `STAC_API_URL` is one only the explorer reaches;
  empty, the link uses `STAC_API_URL`.
- A GitHub button in the top-right corner of the map, level with the
  palette bar, opens the explorer's source code on GitHub in a new tab. On
  narrow screens the palette bar leaves room for it on the same row.

### Changed

- The scene card's "Zoom to scene" button reads "Zoom", with the full name
  in its tooltip, so the four buttons fit on one line.
- The command palette has a dim halo in the accent, the GitHub button's
  halo at about half strength, so the two match along the top of the map.
- The CLI and MCP copy buttons are offered only for Ready scenes. On the
  scene card they are disabled for an Archived, On order or Priced scene,
  and their tooltip says how to get it from the Bhoonidhi portal. For
  several selected scenes, the copied commands and prompt download only the
  Ready ones, and the tooltip counts the others.
- Below 1024px wide the legend is one line under the palette bar, or under
  the open palette: the four colours and their names. The palette no
  longer covers it. From 1024px up the legend panel is unchanged.
- The map credits wrap before they reach the map buttons. Below 1280px an
  open scene card sits just above the map buttons or the open credits, so
  it no longer covers them; from 1280px up it stays at the bottom.
- Below 1024px the map credits fold to their "i" button five seconds after
  the map loads. A press on the "i" brings them back.

### Fixed

- Zoom to scene, the zoom when a scene card appears, and Zoom to area wait
  until the floating panels stop moving, so the scene or area is framed in
  the space they leave. A panel still opening or shrinking was measured
  half way and could leave the footprint behind it.
- On a phone the query form fits inside the palette: below 480px each
  label sits above its field, so the form no longer scrolls sideways and
  its rows keep their right margin. The palette's key hints move to a
  second line when they do not fit.
- A question that names this year ("Sentinel-2 in 2026") and is turned
  into a query in the form ends its dates on today's date in India, as the
  model's own searches do. For the first 5½ hours after midnight in India
  it ended them on the day before.

### Security

- The lockfile resolves the build and lint tools' dependencies, and those
  of Next.js, to versions without known security advisories:
  brace-expansion, browserslist, js-yaml, nanoid, postcss, undici,
  baseline-browser-mapping, fast-uri, hono and ip-address. None of them
  is in the image the site runs.

## [0.1.0] - 2026-09-29

The first public release.

### Added

- The explorer: ask for scenes in plain words or fill in a query, see
  footprints and quicklooks on a map, pick scenes, and copy the `bhd`
  commands or an MCP prompt that download them. Saved sessions, place search,
  areas drawn on the map, the archive browser, GeoJSON export of footprints.
- `deploy/compose.yaml`: the explorer in one container, reading the public
  Bhoonidhi STAC API by default (`STAC_API_URL`).
- Model settings for any OpenAI-compatible server: `OPENAI_BASE_URL`,
  `OPENAI_API_KEY`, `OPENAI_MODEL`.
- A line for the model: `MODEL_SLOTS` questions are answered at once, up to
  `MODEL_QUEUE_MAX` more wait for up to `MODEL_QUEUE_WAIT_S` seconds, and the
  page shows each visitor their place and the expected wait. While a question
  waits, the page offers the query form filled in from it; running that query
  replaces the question and needs no model.
- Sessions are deleted after `CONVERSATION_RETENTION_DAYS` days without use
  (7; 0 keeps them), and the page says so under Recent.
- Per-visitor limits that work behind a reverse proxy: `CLIENT_IP_HEADER`
  and `FORWARDED_ALLOW_IPS` (see "Behind a reverse proxy" in
  `docs/self-hosting.md`).
