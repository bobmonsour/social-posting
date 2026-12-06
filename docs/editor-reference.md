# Editor Reference

Detailed reference for the Bundle Entry Editor (`/editor` page). See CLAUDE.md for a summary.

## Unified Data with Origin Tracking

- `/editor/data` tags every entry with `_origin`: `"bundledb"` (bundledb only), `"both"` (site in both files), or `"showcase"` (showcase-data only).
- Showcase-only entries (in showcase-data.json but not bundledb.json) are normalized to PascalCase (`title`->`Title`, `link`->`Link`, etc.), given `Type: "site"`, and returned in a separate `showcase_only` array with `_showcaseIndex` pointing to their position in showcase-data.json.
- The frontend appends `showcase_only` entries to `allData`, making them searchable and editable alongside bundledb entries. Bundledb indices stay stable.
- Item cards show origin badges ("bundledb", "showcase", or both) to indicate where each entry lives.
- Search keys include `description` for all types, and cross-type search includes `Link` and `description`.
- Showcase-only entries use a dedicated `FIELD_ORDER["showcase"]`: Title, Link, Date, formattedDate, description, favicon, screenshotpath, leaderboardLink.
- Saving a showcase-only entry sends `{showcase_only: true, showcase_index: N}` -- the backend converts PascalCase back to lowercase and updates showcase-data.json directly.
- Deleting a showcase-only entry removes it from showcase-data.json only. Remaining showcase-only entries in allData have their `_showcaseIndex` decremented.
- Saving a "both" entry syncs the `Skip` field to both bundledb.json and showcase-data.json.

## Create/Edit Modes

- Mode radio buttons (Create Entry/Edit Entry/Edit Latest Issue/Generate Bundle Issue) at top of editor. Create Entry is the default.
- Switching between modes clears the type selection and hides all form elements.
- Create mode hides search/recent items and shows a blank form for the selected type.
- New items are auto-populated with `Date` (ISO), `formattedDate` (human-readable), `Issue` (current max from data), and `Type`. The `Type` field is hidden in create mode since it's already selected via the radio button.
- On create, cursor is auto-focused on the Title field.
- Create saves append to the end of the `bundledb.json` array (edit saves update in place).

## Edit Latest Issue Mode

- Third mode radio button. Hides the type selector and shows a summary line with issue number and per-type counts.
- Displays all entries for the latest issue number grouped into 4 sections (Blog Posts, Sites, Releases, Starters) with count in each heading.
- Search uses a cross-type Fuse index (searches Title and Author across all types). Clearing search restores the grouped sections.
- Clicking an item card sets `currentType` to the item's type before opening the edit form, so field order and save logic work correctly.
- Cancel clears search, restores the grouped view, and scrolls to top.
- After save/delete, the grouped view and Fuse index are refreshed.

## Generate Bundle Issue Mode

- Fourth mode radio button. Hides the type selector and shows the same issue summary line as Edit Latest Issue.
- Displays a large "Generate Bundle Issue" button at the top, followed by all entries for the latest issue grouped by type.
- Blog post entries have checkboxes on the left for selecting highlights. Clicking the card toggles the checkbox. Selected cards get a highlighted border and background tint (`.item-card.selected`).
- Non-blog-post entries are read-only cards (no checkboxes, no click handlers).
- Clicking "Generate Bundle Issue" POSTs to `/create-blog-post` with `{ issue_number, date, highlights }`. The `highlights` array contains `{ author, author_site, title, link }` for each checked blog post.
- `create_blog_post()` in `services/blog_post.py` accepts an optional `highlights` parameter. When provided, replaces the `**.**` placeholder lines in the `## Highlights` section of the template with formatted entries: `**.** [Author](author_site) - [Title](link)`.
- The generated file opens in VS Code automatically.
- CSS styles: `.generate-item-row` (flex row for checkbox + card), `.generate-highlight-cb` (checkbox sizing), `.btn-generate-issue` (large button).

## Item Card Source Links

- All item cards show a "Source" link (float right, underlined, muted color) that opens the entry's URL in a new tab.
- `stopPropagation` on the link prevents triggering the card's edit-form click handler.

## Field Order by Type

`FIELD_ORDER` in `editor.js`:
- **Blog post**: Issue, Type, Title, Link, Date, Author, Categories, [Fetch Description button], formattedDate, slugifiedAuthor, slugifiedTitle, description, AuthorSite, [Fetch/Refresh Author Info button], AuthorSiteDescription, socialLinks, favicon, rssLink.
- **Site**: Issue, Type, Title, Link, Date, formattedDate, [Fetch/Refresh Description, Favicon, Screenshot & Leaderboard button], description, favicon, screenshotpath, leaderboardLink.
- **Release**: Issue, Type, Title, Link, Date, formattedDate, [Fetch/Refresh Description button], description.
- **Starter**: Issue, Type, Title, Link, Demo, [Fetch/Refresh Description & Screenshot button], description, screenshotpath.
- **Showcase** (showcase-only entries): Title, Link, Date, formattedDate, description, favicon, screenshotpath, leaderboardLink.

## Auto-Slugify

Create mode, `editor.js`:
- Title and Author fields auto-compute `slugifiedTitle` and `slugifiedAuthor` on blur.
- Client-side `slugify()` function matches `@sindresorhus/slugify` behavior with `decamelize: false`: custom replacements map (German umlauts, ligatures, special Latin chars), NFD decomposition with diacritic stripping, contraction handling, dash normalization. Python equivalent in `services/slugify.py` (used by `services/insights.py`).

## View JSON Button

Create and edit modes, `editor.js`:
- "View JSON" button in the save button row opens a read-only panel showing the pretty-printed JSON entry.
- For site entries, also shows the `showcase-data.json` entry below.
- Clicking again refreshes the preview; panel closes on save.

## Duplicate Link Detection

Create mode, `editor.js`:
- On Link field blur, checks for existing entries with the same normalized link across `bundledb.json` and `showcase-data.json`.
- Save is blocked if a duplicate is found, with a modal showing the duplicate entry type, title, and which file(s) it was found in.
- URL normalization (`normalizeLink`): lowercases, strips trailing slashes, prepends `https://` if no protocol, strips `www.` prefix.

## Check URL

- "Check URL" button in the editor header opens a modal with a URL input field, Check and Close buttons.
- `POST /editor/check-url` normalizes the URL and searches both `bundledb.json` (by `Link`) and `showcase-data.json` (by `link`).
- Results show which file(s) contain the URL, with entry type and title.
- Modal dismisses via Close button or Escape key.

## Delete Entry

Edit mode, `editor.js` + `app.py`:
- "DELETE ENTRY" red button in the skip checkbox row (right-justified).
- Custom confirmation modal with "ARE YOU SURE YOU WANT TO DELETE THE [type] NAMED [title]?" message. Cancel button is focused by default.
- `POST /editor/delete` removes the entry from `bundledb.json` (and from `showcase-data.json` for sites).
- **Image files** (`services/entry_assets.py`): the delete also removes the entry's favicon, screenshot and og-image, in every place a copy lives: `11tybundledb/{favicons,screenshots,og-images}/` (git-tracked source), `11tybundle.dev/content/{screenshots,og-images}/`, and `11tybundle.dev/_site/{img/favicons,screenshots,og-images}/`. The pre-build sync only adds files, so stale copies would otherwise ship. An image is deleted only when no remaining entry in either data file references it (skipped entries count; 300+ favicons and a few screenshots are shared). Icon refs like `#icon-globe` are ignored. The plan is computed before the data files are written and the files are deleted after (outright; the source copy is recoverable from git, the others are rebuilt). `/editor/delete-preview` returns it as `assets` (`[{kind, filename, status: delete|shared|none, paths, shared_by}]`) and the confirmation shows image rows ("N copies", or "still used by N other entries" under Not affected); `/editor/delete` returns `assets: {deleted, errors}`. Applies to every entry type, and to the link report's Remove / Remove Selected. Directories come from `ENTRY_ASSET_DIRS` via `_get_path()`; `tests/conftest.py` points them at temp dirs.
- **Orphan scan**: `python -m services.entry_assets --scan` (read-only) lists image files in those directories that no entry references. In the app, **Scan Unused Images** on Database Stats (with the link check buttons) calls `GET /db-mgmt/asset-scan` (`{images: [{kind, filename, paths}], total_images, total_copies}`; paths relative to the 11tybundle folder) and shows a summary line plus an expandable row per image listing its copies. It never deletes. `python -m services.entry_assets --delete KIND:FILENAME ...` deletes every copy of the named images and refuses any still referenced.

## Delete Test Entries

- "DELETE ALL TEST ENTRIES" button appears next to DELETE ENTRY only when entries with "bobdemo99" in their title exist.
- `POST /editor/delete-test-entries` removes all matching entries from both `bundledb.json` and `showcase-data.json`.

## Test Data Guards

- When any type is selected, an orange warning banner appears below the type selector if any entries with "bobdemo99" in their title exist. Banner shows the count and a DELETE ALL TEST ITEMS button.
- **Run Latest guard**: Clicking Run Latest when test data is present shows a warning modal ("Test Data Present") with Cancel and Proceed buttons. Proceed is focused by default.
- **Deploy guard**: Clicking Deploy when test data is present shows a blocking modal ("UNABLE TO DEPLOY WHEN TEST DATA IS PRESENT") with DELETE TEST ITEMS and Close buttons. DELETE TEST ITEMS is focused by default.
- Banner and guards refresh after test entries are deleted. Banner hides on mode switch.

## Skip Checkbox

Edit mode only:
- A "Skip (exclude from site generation)" checkbox appears at the top of the edit form.
- When checked, adds `Skip: true` to the saved item.

## Description Extraction

`services/description.py`:
- `extract_description(url)` fetches a page and extracts the description using a multi-source fallback chain mirroring `dbtools/lib/getdescription.js`: meta description, Open Graph, Twitter Card, Dublin Core, Schema.org microdata, JSON-LD.
- Sanitizes output (removes HTML tags, control characters, zero-width characters; escapes ampersands/quotes; converts markdown links to HTML; truncates to 300 chars).
- YouTube URLs return "YouTube video" without fetching.
- Exposed via `POST /editor/description`.

## Fetch Buttons

Per-type, create and edit:
- **Blog posts**: "Fetch Description" button after Categories (hidden if description already populated in edit mode). Fetches blog post description from the Link URL.
- **Sites**: "Fetch Description, Favicon, Screenshot & Leaderboard" button after Date. Fetches all four in parallel from the Link URL. Shows "Refresh..." when all fields are already populated.
- **Releases**: "Fetch Description" button after Date. Shows "Refresh Description" when description is already populated.
- **Starters**: "Fetch Description & Screenshot" button after Demo. Fetches both from the Demo URL (not the GitHub link). Shows "Refresh..." when both fields are populated.
- All fetch buttons use a `lastFetchedUrl` guard to prevent redundant fetches; clicking the button resets this to allow re-fetching.

## Author Autocomplete

Blog post create:
- Author field uses a `<datalist>` populated from all unique authors in the database.
- Tab-completion auto-fills when there's exactly one fuzzy match.
- Selecting an existing author auto-fills empty fields (AuthorSite, AuthorSiteDescription, favicon, rssLink, socialLinks) from the most recent post by that author, and renames the author info button to "Refresh Author Info".

## Author Info Fetching

Blog posts, create and edit:
- AuthorSite auto-populates with the origin of the blog post Link URL when empty (e.g., `https://example.com/blog/post` -> `https://example.com`). Triggers both at form render time and when a new author name is entered (on Author field blur). Editable since the author's site may differ.
- "Fetch Author Info" button appears after AuthorSite for new authors (not in database).
- "Refresh Author Info" button appears for existing authors (after autocomplete populates fields).
- Both buttons call `POST /editor/author-info` with the AuthorSite URL, which fetches in parallel: AuthorSiteDescription (via description service), socialLinks (via social_links service), favicon (via favicon service), rssLink (via rss_link service).
- Only fills empty fields (won't overwrite existing values).

## RSS Link Discovery

`services/rss_link.py`:
- `extract_rss_link(url)` mirrors `dbtools/lib/getrsslink.js`: extracts origin, looks for `<link type="application/rss+xml">` or `<link type="application/atom+xml">` in the HTML head, then probes common feed paths (`/feed.xml`, `/rss.xml`, `/index.xml`, etc.).
- Validates probed paths by checking response content looks like a feed (not an HTML error page).

## Categories Checkbox Grid

Blog posts:
- Categories rendered as a 5-column checkbox grid using CSS `grid-auto-flow: column` with dynamic row count.
- Display aliases shorten long category names without affecting stored values: "Internationalization" -> "i18n", "Migrating to Eleventy" -> "Migrating to 11ty", "The 11ty Conference 2024" -> "11ty Conf 2024" (configured in `categoryDisplayNames` in `editor.js`).
- Includes an "Add new category" input + button for dynamically adding categories.
- Pre-checks categories that exist on the current item.

## Favicon Fetching

`services/favicon.py`:
- Tries existing file -> Google API (`s2/favicons`) -> HTML extraction (prioritizing SVG, large PNG, apple-touch-icon). Non-SVG/ICO images resized to 64x64 PNG via Pillow. Saves to `11tybundledb/favicons/` and copies to `_site/img/favicons/`.
- Exposed via `POST /editor/favicon`.

## Screenshot Capture

`scripts/capture-screenshot.js`:
- Puppeteer captures full-page JPEG at 1920x1080 with `networkidle0` + 3s delay. Saves to `11tybundledb/screenshots/` and `content/screenshots/`. Returns JSON with filename and path.
- `POST /editor/screenshot` runs the script via `subprocess.run()` with 60s timeout.
- `GET /editor/screenshot-preview/<filename>` serves captured screenshots for inline preview.

## Screenshot Data Separation

- `screenshotpath` is stored only in `showcase-data.json`, not in `bundledb.json`.
- `GET /editor/data` returns `{"bundledb": [...], "showcase": [...]}`. Site entries in `bundledb` have `screenshotpath` merged from `showcase-data.json` (matched by link). The `showcase` array is used client-side for duplicate link detection.
- On save (create or edit), `screenshotpath` is stripped from the item before writing to `bundledb.json` and written only to `showcase-data.json`.

## Leaderboard Link Check

`services/leaderboard.py`:
- `check_leaderboard_link(url)` probes `https://www.speedlify.dev/site/<slug>/` to check if a site appears on the Speedlify leaderboard (moved from `www.11ty.dev/speedlify/` in Oct 2026).
- Slug follows Speedlify's rule (`speedlify_slug`): a literal `-` becomes `--`, any other punctuation run becomes `-`. Tries host+path (if any) then host, as given first and then with `www.` toggled.
- Redirects are not followed — only a direct HTTP 200 counts (old 11ty.dev URLs redirect to a group page that returns 200). Returns the leaderboard URL string if found, or `None`.
- `POST /editor/leaderboard` endpoint.
- `leaderboardLink` is stored only in `showcase-data.json` (same pattern as `screenshotpath`).
- Fetched in parallel with favicon, screenshot, and description in the site fetch flow.

## Content Review

`services/content_review.py`:
- When adding a site, AI reviews the site's content for hateful, discriminatory, or extremist opinions using Claude Haiku via the `anthropic` SDK.
- Runs in parallel with favicon, screenshot, description, and leaderboard fetches as a 5th promise in `fetchSiteData()`.
- `fetch_page_text(url)` fetches a page and extracts visible body text (strips nav, header, footer, aside, script, style elements), truncated to ~3000 chars.
- `find_subpages(url, soup)` identifies /about, /author, /beliefs pages and up to 10 blog post title links from the homepage.
- `review_content(url)` fetches homepage + subpages, concatenates text, sends to Claude Haiku. Returns `{"flagged": bool, "confidence": str, "summary": str, "pages_checked": int, "pages": [...]}`.
- On any error (no API key, network failure, unparseable response), returns `{"flagged": false, "error": "..."}` -- the fetch flow continues normally.
- `POST /editor/content-review` endpoint.
- Results shown in a banner (`#content-review-banner`) between the test-data-banner and search section: green for clear, red for flagged.
- Banner has three buttons: **Details** (opens modal), **Cancel Entry** (clears banner, form, and type selection), **Dismiss** (hides banner only).
- Banner auto-scrolls to top of page when displayed.
- Requires `ANTHROPIC_API_KEY` env var in `.env`.

## Showcase Review

`services/showcase_review.py`:
- Bulk scanner that reviews all sites in `showcase-data.json` using `review_content()` from `content_review.py`.
- Run as CLI: `python -m services.showcase_review [--test | --full | --site=URL | --report-only]`.
- `--test`: reviews 10 randomly selected non-allowlisted sites. `--full`: reviews all remaining. `--site=URL`: single ad-hoc review (not saved). `--report-only`: regenerates HTML report from existing results.
- **Results file** (`showcase-review-results.json`): dict with `reviewed` mapping normalized URLs to `{title, flagged, confidence, summary, pages_checked, pages}` or `{title, error}`.
- **Allowlist** (`data/showcase-cleared-sites.json`): dict of normalized URLs -> `{cleared, title}`. Sites that pass review are automatically added. Allowlisted sites are skipped on subsequent runs.
- **HTML report** (`showcase-review-report.html`): generated via `generate_report()`, shows flagged sites and error sites.
- Review flags are surfaced in the editor: `/editor/data` includes a `review_flags` dict, and item cards show red "flagged" or orange "error" badges.
- Rate limit handling: retries up to 3 times with exponential backoff (30s, 60s, 120s).

## Showcase Link Checker

`services/showcase_links.py`:
- Repeatable link checker for every site in `showcase-data.json`. **Report only** — it never edits `showcase-data.json`.
- Run as CLI: `python -m services.showcase_links [--limit=N | --site=URL | --report-only] [--concurrency=20] [--timeout=15] [--showcase PATH] [--results PATH] [--output PATH]`.
- Default run: checks every link (deduped by normalized URL), writes the results JSON and HTML report, and prints a summary line, e.g. `Checked 1705 sites: 1607 ok, 0 dead, 40 failing (not yet confirmed), 55 offsite redirects to review, 3 blocked`. A full run takes about 2 minutes.
- `--limit=N`: check only the first N sites (results for unchecked sites are kept). `--site=URL`: check one URL and print the result (not saved). `--report-only`: regenerate the HTML report from the existing results.
- **Checking**: 20 requests in parallel (`ThreadPoolExecutor`), 15s timeout, redirects followed, browser-like Chrome User-Agent. Each link gets a `HEAD` first; if `HEAD` raises or returns any status >= 400 (including 405 and 403), it falls back to a streamed `GET`, whose result is final.
- **Categories** (`category` is `null` when the link is fine):
  - `dns` — the domain doesn't resolve (urllib3 `NameResolutionError`, or a resolver error message).
  - `connection` — refused/reset, timeout, too many redirects.
  - `tls` — certificate/handshake errors (`SSLError`).
  - `http_4xx` / `http_5xx` — final response status (other than 403/429).
  - `redirect_offsite` — the link works but ends on a different site. For these, the checker also GETs the landing page (up to 512 KB) and reads its `<meta name="generator">` tags: `generator` is `eleventy` (any tag containing eleventy / 11ty / build awesome / buildawesome / build-awesome — Build Awesome is Eleventy; v4 reads "Eleventy (Build Awesome) v4.0.0"), `other`, `none`, or `unknown` (page didn't load), with `generator_name` holding the tag. Progress phase `generator`; `--site` prints it too. Same host ignoring `www.`, or one host being a subdomain of the other, counts as the same site. **Review, not dead** (moved domain, parked/for-sale page, hijacked domain).
  - `blocked` — 403, 429, or a Cloudflare challenge (`cf-mitigated: challenge`). Bot protection; can't verify, probably alive.
- **False-alarm reduction**:
  - Every failure except `redirect_offsite` is rechecked once after the first pass. A pass on recheck counts as ok and sets `recovered_on_recheck: true`.
  - A per-site streak (`consecutive_failures`) counts runs in a row that ended in a dead category (`dns`, `connection`, `tls`, `http_4xx`, `http_5xx`). Status is **failing** at 1 and **dead** at 2+. Any other outcome (ok, blocked, offsite) resets the streak to 0. So the first run never reports a site as dead.
- **Results file** (`showcase-link-results.json`, project root): `{last_run, runs, summary, sites}`. `sites` maps normalized URLs to `{title, link, status, category, detail, http_status, final_url, consecutive_failures, first_failed, last_checked, recovered_on_recheck, history}`. `status` is one of `ok`, `failing`, `dead`, `review`, `blocked`. `history` holds the last 10 runs as `{date, category}`, newest first. Sites that leave `showcase-data.json` are dropped on the next run.
- **HTML report** (`showcase-link-report.html`, project root): summary stats, then sections for Dead, Failing, Offsite Redirects (with final URL), and Blocked. Ok sites are omitted.
- `run_check(..., progress=fn)` calls `fn(phase, done, total)` as checks complete (`phase` is `check` or `recheck`); `check_many` reports in completion order so one slow site doesn't stall the count.

### In the app

- **Database Stats** (`/db-mgmt`), under the showcase-data.json "Total entries" row:
  - **Check Showcase Links** — `POST /db-mgmt/link-check` starts `run_check()` (then `generate_report()`) in a background thread. Only one run at a time; a second start gets 409. The page polls `GET /db-mgmt/link-check/status` once a second (`{running, phase, done, total, summary, error, finished_at, results_exist}`) and shows "n of m sites tested", then "Rechecking n of m failures", then the summary. Reloading mid-run picks the progress back up.
  - **View Link Report** — shown when `showcase-link-results.json` exists, grayed out (`.is-disabled`) while a run is in progress.
  - **Reset Link History** — same visibility rules. After a confirmation modal, `POST /db-mgmt/link-check/reset` moves `showcase-link-results.json` and `showcase-link-report.html` into `~/.Trash` (`TRASH_DIR`; a time suffix is added if the name is taken; Finder's Put Back isn't available, drag them back to restore). The next check then runs as if it were the first (streaks and run count start over). Refused with 409 while a check runs. Never touches bundledb.json or showcase-data.json.
  - Progress is in memory only; restarting the app mid-run loses it. The results file is written once, at the end of a run.
- **Link report page** (`/link-report`, `templates/link_report.html`, `static/js/link_report.js`): summary tables, then Dead / Failing / Offsite Redirects / Blocked sections built from the results file. Sites no longer in `showcase-data.json` are hidden. All site and final-URL links open in a new tab.
  - **Remove** (Dead, Failing, Offsite, Blocked) deletes one site at a time through the editor's endpoints: `/editor/delete-preview` for the itemized confirmation (bundledb.json / showcase-data.json / `_site/showcase/<slug>/`), then `/editor/delete`. Sites not in bundledb.json use the showcase-only delete. The first delete on the page makes the usual backup.
  - **Bulk remove (Failing section only)**: a checkbox on each Failing row, a Select all box (shows partial when some are checked), and **Remove Selected (N)**. Previews for all selected sites run in parallel; one confirmation lists each site with what will be deleted (sites whose preview fails are listed under "Can't be removed" and skipped). Deletes then run one at a time (each rewrites the data files), with "Removing n of m" status and a final summary of removed and failed sites. Controls are disabled while a bulk removal runs.
  - **Update Link** (Offsite rows with an Eleventy generator tag only; Eleventy rows sort first, then no tag, unknown, other; each row shows a generator badge): `POST /link-report/update-link-preview` then `POST /link-report/update-link`. The new link is the landing URL with query string and fragment removed. Updates `link` in showcase-data.json and `Link` on the matching bundledb **site** entry (if any), makes the usual first-change backup, deletes the stale `_site/showcase/<old-slug>/`, and moves the results entry to the new URL as `ok` (`link_updated_from` records the old one). Images are kept. The report and the update re-apply the current rules to the stored tag (`effective_generator`), so a rule change takes effect without a new check. Refused (400) unless the latest results show an Eleventy-tagged offsite redirect, and (409) if the new URL is already in either data file (compared ignoring scheme, `www.` and trailing slash). Refusals and other Update/Remove errors are shown on the row that was clicked (`.linkreport-row-error`), not in the page-level status line; a duplicate refusal suggests removing the old entry instead.
  - After a delete, `POST /link-report/forget {link}` drops the site from `showcase-link-results.json` and recomputes its summary; the row leaves the page and counts update.
  - Paths: `LINK_RESULTS_PATH` / `LINK_REPORT_HTML_PATH` via `_get_path()` (tests override them).

## Site Save Side-Effects

- On create, site saves call `add_bwe_to_post(title, link)` to append the site to the BWE "TO BE POSTED" list, and prepend an entry to `showcase-data.json` with title, description, link, date, formattedDate, favicon, screenshotpath, and leaderboardLink.
- On edit, site saves sync the matching `showcase-data.json` entry (matched by link) with current title, description, favicon, screenshotpath, leaderboardLink, date, and formattedDate.
- Dates written to `showcase-data.json` are normalized to `YYYY-MM-DD` format (truncated from bundledb's full datetime via `[:10]`).

## Custom Field Labels

`fieldDisplayNames` and `fieldLabel()` in `editor.js`:
- `Link` shows as "GitHub repo link" for release/starter types.
- `Demo` shows as "Link to demo site" for starter type.
- CamelCase field names display with spaces: `formattedDate` -> "Formatted Date", `slugifiedAuthor` -> "Slugified Author", etc.

## Author-Field Propagation

Edit mode, `editor.js` + `app.py`:
- When saving a blog post edit, `buildPropagation()` compares original item (snapshotted as `originalItem` when the form opens) against edited values.
- Checks `PROPAGATABLE_FIELDS` (AuthorSiteDescription, rssLink, favicon) and `PROPAGATABLE_SOCIAL` (mastodon, bluesky, youtube, github, linkedin) for empty->non-empty transitions.
- If any newly-filled fields exist, scans `allData` for other blog posts by the same `Author` that also lack those fields.
- Shows a `confirm()` dialog with field names and affected post count.
- If confirmed, sends `propagate: [{index, field, value}, ...]` array in the save payload.
- Backend iterates `propagate` entries, handles both top-level fields and `socialLinks.*` sub-fields, writes once.
- Response includes `propagated` count; client syncs changes into local `allData` and shows status message.
