"""Link checker for showcase-data.json sites.

Run as: python -m services.showcase_links [--limit=N | --site=URL | --report-only]

Checks every site link in parallel, sorts failures into categories, rechecks
failures once at the end of the run, and keeps a per-site failure streak across
runs so a site only counts as dead after failing two runs in a row.

Report-only: never modifies showcase-data.json.
"""

import argparse
import html
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse, urlunparse

import requests
from bs4 import BeautifulSoup
from urllib3.exceptions import NameResolutionError

from services.showcase_review import SHOWCASE_PATH, _normalize_url, load_sites

_BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_RESULTS_PATH = _BASE_DIR / "showcase-link-results.json"
DEFAULT_OUTPUT_PATH = _BASE_DIR / "showcase-link-report.html"

DEFAULT_CONCURRENCY = 20
DEFAULT_TIMEOUT = 15
DEAD_AFTER_RUNS = 2
HISTORY_LENGTH = 10

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

# Categories that mean the link is (probably) broken. A site in one of these
# for DEAD_AFTER_RUNS consecutive runs is reported as dead.
DEAD_CATEGORIES = ("dns", "connection", "tls", "http_4xx", "http_5xx")
# Categories that are not dead: an offsite redirect needs a human look, and a
# blocked site answered but refused to let us verify it.
REVIEW_CATEGORY = "redirect_offsite"
BLOCKED_CATEGORY = "blocked"
ALL_CATEGORIES = DEAD_CATEGORIES + (REVIEW_CATEGORY, BLOCKED_CATEGORY)

BLOCKED_STATUSES = (403, 429)


# ---------------------------------------------------------------------------
# Checking a single link
# ---------------------------------------------------------------------------

def _host(url):
    host = (urlparse(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def is_offsite(original_url, final_url):
    """True if final_url is on a different site than original_url.

    Same host (ignoring www.) or one host being a subdomain of the other
    counts as the same site; http -> https and path changes are fine.
    """
    a, b = _host(original_url), _host(final_url)
    if not a or not b or a == b:
        return False
    return not (a.endswith("." + b) or b.endswith("." + a))


def _classify_exception(exc):
    """Map a requests exception to (category, detail)."""
    if isinstance(exc, requests.exceptions.SSLError):
        return "tls", f"TLS error: {_short(exc)}"
    if isinstance(exc, requests.exceptions.Timeout):
        return "connection", "Timed out"
    if isinstance(exc, requests.exceptions.TooManyRedirects):
        return "connection", "Too many redirects"
    if isinstance(exc, requests.exceptions.ConnectionError):
        if _is_dns_error(exc):
            return "dns", "Domain does not resolve"
        return "connection", f"Connection failed: {_short(exc)}"
    return "connection", f"{type(exc).__name__}: {_short(exc)}"


def _is_dns_error(exc):
    reason = getattr(exc.args[0], "reason", None) if exc.args else None
    if isinstance(reason, NameResolutionError):
        return True
    text = str(exc).lower()
    return any(s in text for s in (
        "failed to resolve",
        "name or service not known",
        "nodename nor servname",
        "getaddrinfo failed",
        "name resolution",
    ))


def _short(exc, limit=200):
    text = str(exc)
    return text if len(text) <= limit else text[:limit] + "..."


def _request(method, url, timeout):
    """Make one request following redirects. Returns a Response or raises."""
    resp = requests.request(
        method, url, headers=HEADERS, timeout=timeout,
        allow_redirects=True, stream=(method == "GET"),
    )
    resp.close()
    return resp


def _classify_response(url, resp):
    """Map a final response to a result dict."""
    status = resp.status_code
    final_url = resp.url or url
    result = {"http_status": status, "final_url": final_url}

    if status in BLOCKED_STATUSES or resp.headers.get("cf-mitigated") == "challenge":
        return {**result, "category": BLOCKED_CATEGORY,
                "detail": f"HTTP {status} (bot protection; can't verify)"}
    if 400 <= status < 500:
        return {**result, "category": "http_4xx", "detail": f"HTTP {status}"}
    if status >= 500:
        return {**result, "category": "http_5xx", "detail": f"HTTP {status}"}
    if is_offsite(url, final_url):
        return {**result, "category": REVIEW_CATEGORY,
                "detail": f"Redirects to {final_url}"}
    return {**result, "category": None, "detail": None}


def check_link(url, timeout=DEFAULT_TIMEOUT):
    """Check one URL: HEAD first, falling back to GET on failure, 405 or 403.

    Returns {"category", "detail", "http_status", "final_url", "method"}.
    category is None when the link is fine.
    """
    try:
        resp = _request("HEAD", url, timeout)
        if resp.status_code < 400:
            return {**_classify_response(url, resp), "method": "HEAD"}
    except requests.exceptions.RequestException:
        pass  # Many servers mishandle HEAD; GET is the real test.

    try:
        resp = _request("GET", url, timeout)
    except requests.exceptions.RequestException as exc:
        category, detail = _classify_exception(exc)
        return {"category": category, "detail": detail, "http_status": None,
                "final_url": None, "method": "GET"}
    return {**_classify_response(url, resp), "method": "GET"}


GENERATOR_READ_LIMIT = 512 * 1024  # the <head> is near the top; don't read huge pages
# Eleventy's generator tag; v4 reads "Eleventy (Build Awesome) v4.0.0", and
# Build Awesome (in any spelling) is Eleventy.
ELEVENTY_MARKS = ("eleventy", "11ty", "build awesome", "buildawesome", "build-awesome")


def is_eleventy_generator(name):
    """True if a generator tag's content names Eleventy / 11ty / Build Awesome."""
    low = (name or "").lower()
    return any(mark in low for mark in ELEVENTY_MARKS)


def effective_generator(entry):
    """A results entry's generator, reclassified with the current rules.

    Results store the classification made at check time; re-reading the
    stored tag lets rule changes apply without a new run.
    """
    generator = entry.get("generator")
    if generator == "other" and is_eleventy_generator(entry.get("generator_name")):
        return "eleventy"
    return generator


def parse_generator(html_text):
    """Classify a page by its <meta name="generator"> tag(s).

    Returns (generator, name): generator is "eleventy" if any generator tag
    mentions Eleventy/11ty/Build Awesome (any spelling), "other" if there are tags but none do, "none" if
    there are none. name is the matching (or first) tag's content.
    """
    soup = BeautifulSoup(html_text, "html.parser")
    names = [
        (m.get("content") or "").strip()
        for m in soup.find_all("meta")
        if (m.get("name") or "").strip().lower() == "generator"
    ]
    names = [n for n in names if n]
    for n in names:
        if is_eleventy_generator(n):
            return "eleventy", n
    if names:
        return "other", names[0]
    return "none", None


def fetch_generator(url, timeout=DEFAULT_TIMEOUT):
    """GET a page and classify its generator tag.

    Returns {"generator": "eleventy"|"other"|"none"|"unknown", "generator_name"}.
    "unknown" means the page couldn't be fetched.
    """
    try:
        resp = requests.get(url, headers=HEADERS, timeout=timeout, stream=True)
        try:
            raw = resp.raw.read(GENERATOR_READ_LIMIT, decode_content=True)
        finally:
            resp.close()
        if resp.status_code >= 400:
            return {"generator": "unknown", "generator_name": None}
        text = raw.decode(resp.encoding or "utf-8", errors="replace")
    except requests.exceptions.RequestException:
        return {"generator": "unknown", "generator_name": None}
    generator, name = parse_generator(text)
    return {"generator": generator, "generator_name": name}


def strip_query(url):
    """URL without its query string and fragment."""
    return urlunparse(urlparse(url)._replace(query="", fragment=""))


def check_many(urls, concurrency=DEFAULT_CONCURRENCY, timeout=DEFAULT_TIMEOUT, on_result=None):
    """Check URLs in parallel. Returns {url: result}.

    on_result(done, total, url, result) is called as each check completes.
    """
    results = {}
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        futures = {pool.submit(check_link, url, timeout): url for url in urls}
        for i, future in enumerate(as_completed(futures), 1):
            url = futures[future]
            results[url] = future.result()
            if on_result:
                on_result(i, len(futures), url, results[url])
    return results


# ---------------------------------------------------------------------------
# Results file, history and streaks
# ---------------------------------------------------------------------------

def load_results(path=None):
    p = Path(path) if path else DEFAULT_RESULTS_PATH
    if not p.exists():
        return {"last_run": None, "runs": 0, "summary": {}, "sites": {}}
    with open(p) as f:
        return json.load(f)


def save_results(data, path=None):
    p = Path(path) if path else DEFAULT_RESULTS_PATH
    with open(p, "w") as f:
        json.dump(data, f, indent=2)
        f.write("\n")


def status_for(category, consecutive_failures):
    """Overall status from this run's category and the failure streak."""
    if category is None:
        return "ok"
    if category == REVIEW_CATEGORY:
        return "review"
    if category == BLOCKED_CATEGORY:
        return "blocked"
    return "dead" if consecutive_failures >= DEAD_AFTER_RUNS else "failing"


def merge_result(previous, site, result, now, recovered_on_recheck=False):
    """Combine this run's check result with the site's previous entry."""
    previous = previous or {}
    category = result["category"]
    if category in DEAD_CATEGORIES:
        streak = previous.get("consecutive_failures", 0) + 1
        first_failed = previous.get("first_failed") if streak > 1 else None
        first_failed = first_failed or now
    else:
        streak = 0
        first_failed = None

    history = [{"date": now, "category": category}] + previous.get("history", [])
    return {
        "title": site["title"],
        "link": site["link"],
        "status": status_for(category, streak),
        "category": category,
        "detail": result["detail"],
        "http_status": result["http_status"],
        "final_url": result["final_url"],
        "consecutive_failures": streak,
        "first_failed": first_failed,
        "last_checked": now,
        "recovered_on_recheck": recovered_on_recheck,
        "generator": result.get("generator"),
        "generator_name": result.get("generator_name"),
        "history": history[:HISTORY_LENGTH],
    }


def summarize(sites):
    statuses = [s["status"] for s in sites.values()]
    categories = [s["category"] for s in sites.values() if s["category"]]
    return {
        "checked": len(sites),
        "ok": statuses.count("ok"),
        "dead": statuses.count("dead"),
        "failing": statuses.count("failing"),
        "review": statuses.count("review"),
        "blocked": statuses.count("blocked"),
        "recovered_on_recheck": sum(1 for s in sites.values() if s.get("recovered_on_recheck")),
        "by_category": {c: categories.count(c) for c in ALL_CATEGORIES if c in categories},
    }


def summary_line(summary):
    return (
        f"Checked {summary['checked']} sites: {summary['ok']} ok, "
        f"{summary['dead']} dead, {summary['failing']} failing (not yet confirmed), "
        f"{summary['review']} offsite redirects to review, {summary['blocked']} blocked"
    )


# ---------------------------------------------------------------------------
# Running a check
# ---------------------------------------------------------------------------

def run_check(showcase_path=None, results_path=None, concurrency=DEFAULT_CONCURRENCY,
              timeout=DEFAULT_TIMEOUT, limit=None, quiet=False, progress=None):
    """Check showcase links, recheck failures once, update the results file.

    progress(phase, done, total), if given, is called as checks complete;
    phase is "check" for the first pass and "recheck" for the recheck pass.
    """
    sites = load_sites(showcase_path or SHOWCASE_PATH)

    # Dedupe by normalized URL, keeping the first entry.
    by_url = {}
    for site in sites:
        by_url.setdefault(_normalize_url(site["link"]), site)
    if limit is not None:
        by_url = dict(list(by_url.items())[:limit])

    def report(i, total, url, result):
        if progress:
            progress("check", i, total)
        if quiet:
            return
        if result["category"]:
            print(f"  [{i}/{total}] {result['category']}: {url} ({result['detail']})")
        elif i % 100 == 0 or i == total:
            print(f"  [{i}/{total}] checked")

    if not quiet:
        print(f"Checking {len(by_url)} links ({concurrency} at a time, {timeout}s timeout)...")
    links = {url: site["link"] for url, site in by_url.items()}
    if progress:
        progress("check", 0, len(links))
    first = check_many(list(links.values()), concurrency, timeout, report)
    results = {url: first[link] for url, link in links.items()}

    # Recheck failures once (offsite redirects are deterministic; skip them).
    to_recheck = [url for url, r in results.items()
                  if r["category"] and r["category"] != REVIEW_CATEGORY]
    recovered = set()
    if to_recheck:
        if not quiet:
            print(f"Rechecking {len(to_recheck)} failures...")
        if progress:
            progress("recheck", 0, len(to_recheck))
        second = check_many(
            [links[u] for u in to_recheck], concurrency, timeout,
            (lambda i, total, url, result: progress("recheck", i, total)) if progress else None,
        )
        for url in to_recheck:
            results[url] = second[links[url]]
            if results[url]["category"] is None:
                recovered.add(url)

    # Offsite redirects: read the landing page's generator tag, so the report
    # can tell a moved Eleventy site from one that is no longer Eleventy.
    offsite = [url for url, r in results.items() if r["category"] == REVIEW_CATEGORY and r["final_url"]]
    if offsite:
        if not quiet:
            print(f"Checking generator tags on {len(offsite)} offsite redirects...")
        if progress:
            progress("generator", 0, len(offsite))
        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            futures = {pool.submit(fetch_generator, results[u]["final_url"], timeout): u for u in offsite}
            for i, future in enumerate(as_completed(futures), 1):
                results[futures[future]].update(future.result())
                if progress:
                    progress("generator", i, len(offsite))

    now = datetime.now().isoformat(timespec="seconds")
    data = load_results(results_path)
    previous_sites = data.get("sites", {})
    current_urls = set(_normalize_url(s["link"]) for s in sites)

    # Keep previous entries for sites still in the showcase but not checked
    # this run (--limit); drop sites that have left the showcase.
    merged = {url: entry for url, entry in previous_sites.items() if url in current_urls}
    for url, result in results.items():
        merged[url] = merge_result(previous_sites.get(url), by_url[url], result, now,
                                   recovered_on_recheck=url in recovered)

    data["sites"] = merged
    data["last_run"] = now
    data["runs"] = data.get("runs", 0) + 1
    data["summary"] = summarize(merged)
    save_results(data, results_path)
    return data


def run_single_site(url, timeout=DEFAULT_TIMEOUT):
    """Check one URL and print the result. Does not touch the results file."""
    result = check_link(url, timeout)
    print(f"Checking {url}...")
    print(f"  Method: {result['method']}  HTTP status: {result['http_status']}")
    if result["final_url"] and result["final_url"] != url:
        print(f"  Final URL: {result['final_url']}")
    if result["category"]:
        print(f"  Result: {result['category']} ({result['detail']})")
        if result["category"] == REVIEW_CATEGORY and result["final_url"]:
            gen = fetch_generator(result["final_url"], timeout)
            print(f"  Generator: {gen['generator']}" + (f" ({gen['generator_name']})" if gen["generator_name"] else ""))
    else:
        print("  Result: OK")
    return result


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------

_SECTIONS = [
    ("dead", "Dead",
     f"Failed {DEAD_AFTER_RUNS}+ runs in a row (after an in-run recheck)."),
    ("failing", "Failing (not yet confirmed)",
     "Failed this run, including the recheck. Counted as dead if it fails again next run."),
    ("review", "Offsite Redirects (review)",
     "Link works but lands on a different site. Could be a moved domain or a parked/for-sale page."),
    ("blocked", "Blocked (can't verify)",
     "Server answered 403/429 or a bot challenge. Probably alive."),
]


def _entry_html(url, e):
    esc = html.escape
    link = esc(e.get("link") or url)
    parts = [f'<h3><a href="{link}" target="_blank">{esc(e.get("title") or url)}</a></h3>',
             f'<p class="url">{link}</p>']
    meta = []
    if e.get("category"):
        meta.append(f'<span class="cat">{esc(e["category"])}</span>')
    if e.get("detail"):
        meta.append(esc(e["detail"]))
    if e.get("consecutive_failures"):
        meta.append(f'failing {e["consecutive_failures"]} run(s) since {esc((e.get("first_failed") or "")[:10])}')
    parts.append(f'<p class="meta">{" · ".join(meta)}</p>')
    if e.get("final_url") and e.get("category") == REVIEW_CATEGORY:
        final = esc(e["final_url"])
        parts.append(f'<p class="meta">Final URL: <a href="{final}" target="_blank">{final}</a></p>')
    return f'<div class="entry">{"".join(parts)}</div>'


def generate_report(results_path=None, output_path=None):
    """Read the results JSON and write an HTML report of non-ok sites."""
    r_path = Path(results_path) if results_path else DEFAULT_RESULTS_PATH
    o_path = Path(output_path) if output_path else DEFAULT_OUTPUT_PATH
    if not r_path.exists():
        print(f"No results file found at {r_path}")
        return

    data = load_results(r_path)
    sites = data.get("sites", {})
    summary = data.get("summary") or summarize(sites)

    sections = []
    for status, heading, blurb in _SECTIONS:
        entries = sorted(
            ((u, e) for u, e in sites.items() if e.get("status") == status),
            key=lambda ue: (ue[1].get("category") or "", (ue[1].get("title") or "").casefold()),
        )
        body = "".join(_entry_html(u, e) for u, e in entries) or '<p class="none">None.</p>'
        sections.append(f'<h2>{heading} ({len(entries)})</h2><p class="blurb">{blurb}</p>{body}')

    by_cat = ", ".join(f"{c}: {n}" for c, n in summary.get("by_category", {}).items()) or "none"
    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Showcase Link Check Report</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
         max-width: 900px; margin: 2rem auto; padding: 0 1rem; color: #333; }}
  h1 {{ border-bottom: 2px solid #333; padding-bottom: 0.5rem; }}
  .stats {{ background: #f8f9fa; padding: 1rem; border-radius: 8px; margin: 1rem 0; line-height: 1.8; }}
  .stats span {{ margin-right: 2rem; }}
  .blurb {{ color: #6c757d; margin-top: -0.5rem; }}
  .entry {{ border: 1px solid #ddd; border-radius: 8px; padding: 0.75rem 1rem; margin: 0.5rem 0; }}
  .entry h3 {{ margin: 0 0 0.25rem; font-size: 1rem; }}
  .entry a {{ color: #0969da; text-decoration: none; }}
  .entry a:hover {{ text-decoration: underline; }}
  .url, .meta {{ color: #6c757d; font-size: 0.85em; margin: 0; word-break: break-all; }}
  .cat {{ display: inline-block; background: #6c757d; color: #fff; padding: 0 6px;
          border-radius: 4px; font-size: 0.85em; }}
  .none {{ color: #6c757d; font-style: italic; }}
</style>
</head>
<body>
<h1>Showcase Link Check Report</h1>
<div class="stats">
  <span><strong>Last run:</strong> {html.escape(str(data.get("last_run") or ""))}</span>
  <span><strong>Runs so far:</strong> {data.get("runs", 0)}</span><br>
  <span><strong>Checked:</strong> {summary.get("checked", 0)}</span>
  <span><strong>OK:</strong> {summary.get("ok", 0)}</span>
  <span><strong>Dead:</strong> {summary.get("dead", 0)}</span>
  <span><strong>Failing:</strong> {summary.get("failing", 0)}</span>
  <span><strong>Review:</strong> {summary.get("review", 0)}</span>
  <span><strong>Blocked:</strong> {summary.get("blocked", 0)}</span><br>
  <span><strong>Recovered on recheck:</strong> {summary.get("recovered_on_recheck", 0)}</span>
  <span><strong>By category:</strong> {html.escape(by_cat)}</span>
</div>
{"".join(sections)}
</body>
</html>
"""
    with open(o_path, "w") as f:
        f.write(page)
    print(f"Report written to {o_path}")


def main():
    parser = argparse.ArgumentParser(description="Showcase Link Checker (report only)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--limit", type=int, help="Check only the first N sites (for a quick test)")
    mode.add_argument("--site", type=str, help="Check a single URL (ad-hoc, not saved)")
    mode.add_argument("--report-only", action="store_true", help="Regenerate the report from existing results")
    parser.add_argument("--concurrency", type=int, default=DEFAULT_CONCURRENCY,
                        help=f"Parallel requests (default: {DEFAULT_CONCURRENCY})")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT,
                        help=f"Per-request timeout in seconds (default: {DEFAULT_TIMEOUT})")
    parser.add_argument("--showcase", type=str, default=None, help="Path to showcase-data.json")
    parser.add_argument("--results", type=str, default=None, help="Path to results JSON file")
    parser.add_argument("--output", type=str, default=None, help="Path to HTML report output")
    args = parser.parse_args()

    if args.site:
        run_single_site(args.site, args.timeout)
        return
    if not args.report_only:
        data = run_check(args.showcase, args.results, args.concurrency, args.timeout, args.limit)
    generate_report(args.results, args.output)
    if args.report_only:
        data = load_results(args.results)
    print(summary_line(data.get("summary") or summarize(data.get("sites", {}))))


if __name__ == "__main__":
    main()
