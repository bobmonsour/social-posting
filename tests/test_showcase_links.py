import json

import pytest
import requests
import responses
from urllib3.exceptions import MaxRetryError, NameResolutionError

from services.showcase_links import (
    HEADERS,
    check_link,
    fetch_generator,
    parse_generator,
    strip_query,
    generate_report,
    is_offsite,
    load_results,
    merge_result,
    run_check,
    status_for,
    summarize,
    summary_line,
)


def dns_error(host):
    reason = NameResolutionError(host, None, OSError("nodename nor servname provided"))
    return requests.exceptions.ConnectionError(MaxRetryError(None, "/", reason=reason))


@pytest.fixture
def paths(tmp_path):
    return {
        "showcase": tmp_path / "showcase-data.json",
        "results": tmp_path / "results.json",
        "report": tmp_path / "report.html",
    }


def write_showcase(paths, sites):
    paths["showcase"].write_text(json.dumps(sites))


def run(paths, **kw):
    return run_check(paths["showcase"], paths["results"], concurrency=4, timeout=1, quiet=True, **kw)


class TestIsOffsite:
    @pytest.mark.parametrize("a,b", [
        ("https://example.com", "https://example.com/home"),
        ("http://example.com", "https://www.example.com/"),
        ("https://www.example.com", "https://example.com"),
        ("https://example.com", "https://blog.example.com"),
        ("https://blog.example.com", "https://example.com"),
    ])
    def test_same_site(self, a, b):
        assert not is_offsite(a, b)

    @pytest.mark.parametrize("a,b", [
        ("https://example.com", "https://other.com"),
        ("https://me.github.io", "https://me.dev"),
        ("https://myexample.com", "https://example.com"),
    ])
    def test_offsite(self, a, b):
        assert is_offsite(a, b)


class TestCheckLink:
    @responses.activate
    def test_head_ok(self):
        responses.add(responses.HEAD, "https://a.com/", status=200)
        r = check_link("https://a.com/")
        assert r["category"] is None
        assert r["method"] == "HEAD"
        assert len(responses.calls) == 1

    @responses.activate
    def test_sends_browser_user_agent(self):
        responses.add(responses.HEAD, "https://a.com/", status=200)
        check_link("https://a.com/")
        ua = responses.calls[0].request.headers["User-Agent"]
        assert ua == HEADERS["User-Agent"]
        assert ua.startswith("Mozilla/5.0") and "Chrome/" in ua

    @pytest.mark.parametrize("head_status", [405, 403, 404, 500])
    @responses.activate
    def test_falls_back_to_get_on_head_error_status(self, head_status):
        responses.add(responses.HEAD, "https://a.com/", status=head_status)
        responses.add(responses.GET, "https://a.com/", status=200)
        r = check_link("https://a.com/")
        assert r["category"] is None
        assert r["method"] == "GET"

    @responses.activate
    def test_falls_back_to_get_on_head_exception(self):
        responses.add(responses.HEAD, "https://a.com/", body=requests.exceptions.ConnectionError("reset"))
        responses.add(responses.GET, "https://a.com/", status=200)
        assert check_link("https://a.com/")["category"] is None

    @responses.activate
    def test_dns(self):
        for m in (responses.HEAD, responses.GET):
            responses.add(m, "https://gone.com/", body=dns_error("gone.com"))
        r = check_link("https://gone.com/")
        assert r["category"] == "dns"
        assert r["http_status"] is None

    @responses.activate
    def test_dns_from_message_only(self):
        err = requests.exceptions.ConnectionError("Failed to resolve 'gone.com' ([Errno 8] nodename nor servname)")
        for m in (responses.HEAD, responses.GET):
            responses.add(m, "https://gone.com/", body=err)
        assert check_link("https://gone.com/")["category"] == "dns"

    @responses.activate
    def test_connection_refused(self):
        for m in (responses.HEAD, responses.GET):
            responses.add(m, "https://a.com/", body=requests.exceptions.ConnectionError("Connection refused"))
        assert check_link("https://a.com/")["category"] == "connection"

    @responses.activate
    def test_timeout_is_connection(self):
        for m in (responses.HEAD, responses.GET):
            responses.add(m, "https://a.com/", body=requests.exceptions.ReadTimeout("timed out"))
        r = check_link("https://a.com/")
        assert r["category"] == "connection"
        assert r["detail"] == "Timed out"

    @responses.activate
    def test_tls(self):
        for m in (responses.HEAD, responses.GET):
            responses.add(m, "https://a.com/", body=requests.exceptions.SSLError("certificate verify failed"))
        assert check_link("https://a.com/")["category"] == "tls"

    @responses.activate
    def test_http_4xx(self):
        responses.add(responses.HEAD, "https://a.com/", status=404)
        responses.add(responses.GET, "https://a.com/", status=404)
        r = check_link("https://a.com/")
        assert r["category"] == "http_4xx"
        assert r["http_status"] == 404

    @responses.activate
    def test_http_5xx(self):
        responses.add(responses.HEAD, "https://a.com/", status=502)
        responses.add(responses.GET, "https://a.com/", status=502)
        assert check_link("https://a.com/")["category"] == "http_5xx"

    @pytest.mark.parametrize("status", [403, 429])
    @responses.activate
    def test_blocked(self, status):
        responses.add(responses.HEAD, "https://a.com/", status=status)
        responses.add(responses.GET, "https://a.com/", status=status)
        assert check_link("https://a.com/")["category"] == "blocked"

    @responses.activate
    def test_cloudflare_challenge_is_blocked(self):
        responses.add(responses.HEAD, "https://a.com/", status=503, headers={"cf-mitigated": "challenge"})
        responses.add(responses.GET, "https://a.com/", status=503, headers={"cf-mitigated": "challenge"})
        assert check_link("https://a.com/")["category"] == "blocked"

    @responses.activate
    def test_redirect_offsite(self):
        responses.add(responses.HEAD, "https://old.com/", status=301, headers={"Location": "https://new.com/"})
        responses.add(responses.HEAD, "https://new.com/", status=200)
        r = check_link("https://old.com/")
        assert r["category"] == "redirect_offsite"
        assert r["final_url"] == "https://new.com/"

    @responses.activate
    def test_redirect_same_site_is_ok(self):
        responses.add(responses.HEAD, "https://a.com/", status=301, headers={"Location": "https://www.a.com/en/"})
        responses.add(responses.HEAD, "https://www.a.com/en/", status=200)
        assert check_link("https://a.com/")["category"] is None

    @responses.activate
    def test_redirect_to_404_is_4xx(self):
        for m in (responses.HEAD, responses.GET):
            responses.add(m, "https://old.com/", status=301, headers={"Location": "https://new.com/"})
            responses.add(m, "https://new.com/", status=404)
        assert check_link("https://old.com/")["category"] == "http_4xx"


class TestStatusAndMerge:
    def test_status_for(self):
        assert status_for(None, 0) == "ok"
        assert status_for("redirect_offsite", 0) == "review"
        assert status_for("blocked", 0) == "blocked"
        assert status_for("dns", 1) == "failing"
        assert status_for("dns", 2) == "dead"

    def test_streak_and_first_failed(self):
        site = {"title": "A", "link": "https://a.com"}
        fail = {"category": "dns", "detail": "x", "http_status": None, "final_url": None}
        e1 = merge_result(None, site, fail, "2026-01-01T00:00:00")
        e2 = merge_result(e1, site, fail, "2026-01-08T00:00:00")
        assert (e1["status"], e1["consecutive_failures"]) == ("failing", 1)
        assert (e2["status"], e2["consecutive_failures"]) == ("dead", 2)
        assert e2["first_failed"] == "2026-01-01T00:00:00"
        assert [h["date"] for h in e2["history"]] == ["2026-01-08T00:00:00", "2026-01-01T00:00:00"]

    @pytest.mark.parametrize("category", [None, "blocked", "redirect_offsite"])
    def test_non_dead_result_resets_streak(self, category):
        site = {"title": "A", "link": "https://a.com"}
        prev = {"consecutive_failures": 3, "first_failed": "2026-01-01", "history": []}
        e = merge_result(prev, site, {"category": category, "detail": None, "http_status": 200,
                                      "final_url": None}, "2026-02-01")
        assert e["consecutive_failures"] == 0
        assert e["first_failed"] is None

    def test_history_capped(self):
        site = {"title": "A", "link": "https://a.com"}
        ok = {"category": None, "detail": None, "http_status": 200, "final_url": None}
        e = None
        for i in range(15):
            e = merge_result(e, site, ok, f"run-{i}")
        assert len(e["history"]) == 10
        assert e["history"][0]["date"] == "run-14"


class TestRunCheck:
    SITES = [
        {"title": "Good", "link": "https://good.com"},
        {"title": "Gone", "link": "https://gone.com"},
        {"title": "Moved", "link": "https://moved.com"},
    ]

    def _mock(self):
        responses.add(responses.HEAD, "https://good.com/", status=200)
        for m in (responses.HEAD, responses.GET):
            responses.add(m, "https://gone.com/", body=dns_error("gone.com"))
        responses.add(responses.HEAD, "https://moved.com/", status=301, headers={"Location": "https://elsewhere.com/"})
        responses.add(responses.HEAD, "https://elsewhere.com/", status=200)

    @responses.activate
    def test_first_run_never_dead(self, paths):
        write_showcase(paths, self.SITES)
        self._mock()
        data = run(paths)
        sites = data["sites"]
        assert sites["https://good.com"]["status"] == "ok"
        assert sites["https://gone.com"]["status"] == "failing"
        assert sites["https://moved.com"]["status"] == "review"
        assert data["summary"]["dead"] == 0
        assert data["runs"] == 1
        assert load_results(paths["results"]) == data

    @responses.activate
    def test_dead_after_two_runs(self, paths):
        write_showcase(paths, self.SITES)
        self._mock()
        run(paths)
        data = run(paths)
        assert data["sites"]["https://gone.com"]["status"] == "dead"
        assert data["summary"]["dead"] == 1
        assert data["runs"] == 2

    @responses.activate
    def test_failures_rechecked_once(self, paths):
        write_showcase(paths, self.SITES)
        self._mock()
        run(paths)
        gone_calls = [c for c in responses.calls if "gone.com" in c.request.url]
        moved_calls = [c for c in responses.calls if "moved.com" in c.request.url]
        assert len(gone_calls) == 4  # (HEAD + GET) x first pass + recheck
        assert len(moved_calls) == 1  # offsite redirects aren't rechecked

    @responses.activate
    def test_recovered_on_recheck(self, paths):
        write_showcase(paths, [{"title": "Flaky", "link": "https://flaky.com"}])
        responses.add(responses.HEAD, "https://flaky.com/", status=503)
        responses.add(responses.GET, "https://flaky.com/", status=503)
        responses.add(responses.HEAD, "https://flaky.com/", status=200)
        data = run(paths)
        entry = data["sites"]["https://flaky.com"]
        assert entry["status"] == "ok"
        assert entry["recovered_on_recheck"] is True
        assert data["summary"]["recovered_on_recheck"] == 1

    @responses.activate
    def test_drops_sites_removed_from_showcase(self, paths):
        write_showcase(paths, self.SITES)
        self._mock()
        run(paths)
        write_showcase(paths, self.SITES[:1])
        data = run(paths)
        assert list(data["sites"]) == ["https://good.com"]

    @responses.activate
    def test_limit_keeps_unchecked_entries(self, paths):
        write_showcase(paths, self.SITES)
        self._mock()
        run(paths)
        data = run(paths, limit=1)
        assert set(data["sites"]) == {"https://good.com", "https://gone.com", "https://moved.com"}
        assert data["sites"]["https://gone.com"]["consecutive_failures"] == 1

    @responses.activate
    def test_dedupes_links(self, paths):
        write_showcase(paths, [{"title": "A", "link": "https://good.com"},
                               {"title": "A again", "link": "https://good.com/"}])
        responses.add(responses.HEAD, "https://good.com/", status=200)
        data = run(paths)
        assert len(data["sites"]) == 1
        assert len(responses.calls) == 1

    @responses.activate
    def test_progress_callback(self, paths):
        write_showcase(paths, self.SITES)
        self._mock()
        calls = []
        run(paths, progress=lambda phase, done, total: calls.append((phase, done, total)))
        checks = [c for c in calls if c[0] == "check"]
        rechecks = [c for c in calls if c[0] == "recheck"]
        assert checks[0] == ("check", 0, 3)
        assert checks[-1] == ("check", 3, 3)
        assert [c[1] for c in checks] == [0, 1, 2, 3]
        assert rechecks == [("recheck", 0, 1), ("recheck", 1, 1)]  # only gone.com

    @responses.activate
    def test_never_modifies_showcase(self, paths):
        write_showcase(paths, self.SITES)
        before = paths["showcase"].read_bytes()
        self._mock()
        run(paths)
        run(paths)
        assert paths["showcase"].read_bytes() == before


class TestReport:
    def test_report_sections(self, paths):
        sites = {
            "https://dead.com": {"title": "Dead <Site>", "link": "https://dead.com", "status": "dead",
                                 "category": "dns", "detail": "Domain does not resolve",
                                 "consecutive_failures": 2, "first_failed": "2026-01-01T00:00:00"},
            "https://moved.com": {"title": "Moved", "link": "https://moved.com", "status": "review",
                                  "category": "redirect_offsite", "detail": "Redirects to https://x.com/",
                                  "final_url": "https://x.com/"},
            "https://ok.com": {"title": "Fine Site", "link": "https://ok.com", "status": "ok", "category": None},
        }
        paths["results"].write_text(json.dumps({"last_run": "2026-01-08", "runs": 2,
                                                "summary": summarize(sites), "sites": sites}))
        generate_report(paths["results"], paths["report"])
        page = paths["report"].read_text()
        assert "Dead (1)" in page
        assert "Offsite Redirects (review) (1)" in page
        assert "Dead &lt;Site&gt;" in page
        assert "https://x.com/" in page
        assert "Fine Site" not in page

    def test_missing_results(self, paths, capsys):
        generate_report(paths["results"], paths["report"])
        assert not paths["report"].exists()
        assert "No results file" in capsys.readouterr().out


def test_summary_line():
    line = summary_line({"checked": 10, "ok": 6, "dead": 1, "failing": 1, "review": 1, "blocked": 1})
    assert line.startswith("Checked 10 sites: 6 ok, 1 dead")


class TestGenerator:
    @pytest.mark.parametrize("tag,expected", [
        ('<meta name="generator" content="Eleventy v3.1.2">', ("eleventy", "Eleventy v3.1.2")),
        ('<meta name="Generator" content="Eleventy (Build Awesome) v4.0.0">',
         ("eleventy", "Eleventy (Build Awesome) v4.0.0")),
        ('<meta name="generator" content="Build Awesome v5.0.0">', ("eleventy", "Build Awesome v5.0.0")),
        ('<meta name="generator" content="One Starter (https://starter.buildawesome.one/)">',
         ("eleventy", "One Starter (https://starter.buildawesome.one/)")),
        ('<meta name="generator" content="BuildAwesome 5">', ("eleventy", "BuildAwesome 5")),
        ('<meta name="generator" content="build-awesome">', ("eleventy", "build-awesome")),
        ('<meta content="11ty" name="generator">', ("eleventy", "11ty")),
        ('<meta name="generator" content="WordPress 6.4">', ("other", "WordPress 6.4")),
        ('<meta name="description" content="Eleventy blog">', ("none", None)),
        ("", ("none", None)),
    ])
    def test_parse(self, tag, expected):
        assert parse_generator(f"<html><head>{tag}</head><body></body></html>") == expected

    def test_eleventy_wins_among_several(self):
        html = ('<meta name="generator" content="Astro v4">'
                '<meta name="generator" content="Eleventy v2.0.1">')
        assert parse_generator(html) == ("eleventy", "Eleventy v2.0.1")

    @responses.activate
    def test_fetch(self):
        responses.add(responses.GET, "https://new.com/",
                      body='<html><head><meta name="generator" content="Eleventy v3.0.0"></head></html>')
        assert fetch_generator("https://new.com/") == {"generator": "eleventy", "generator_name": "Eleventy v3.0.0"}
        assert responses.calls[0].request.headers["User-Agent"] == HEADERS["User-Agent"]

    @responses.activate
    def test_fetch_failure_is_unknown(self):
        responses.add(responses.GET, "https://new.com/", body=requests.exceptions.ConnectionError("x"))
        responses.add(responses.GET, "https://gone.com/", status=500)
        assert fetch_generator("https://new.com/")["generator"] == "unknown"
        assert fetch_generator("https://gone.com/")["generator"] == "unknown"

    def test_effective_generator_reclassifies_stored_other(self):
        from services.showcase_links import effective_generator
        assert effective_generator({"generator": "other", "generator_name": "One Starter (buildawesome.one)"}) == "eleventy"
        assert effective_generator({"generator": "other", "generator_name": "WordPress 6.4"}) == "other"
        assert effective_generator({"generator": "none", "generator_name": None}) == "none"
        assert effective_generator({}) is None

    def test_strip_query(self):
        assert strip_query("https://a.com/x/?ref=b#top") == "https://a.com/x/"
        assert strip_query("https://a.com/") == "https://a.com/"


class TestRunCheckGenerators:
    @responses.activate
    def test_offsite_only(self, paths):
        write_showcase(paths, [{"title": "Good", "link": "https://good.com"},
                               {"title": "Moved", "link": "https://moved.com"}])
        responses.add(responses.HEAD, "https://good.com/", status=200)
        responses.add(responses.HEAD, "https://moved.com/", status=301, headers={"Location": "https://new.com/"})
        responses.add(responses.HEAD, "https://new.com/", status=200)
        responses.add(responses.GET, "https://new.com/",
                      body='<meta name="generator" content="Eleventy v3.0.0">')
        phases = []
        data = run(paths, progress=lambda phase, done, total: phases.append(phase))
        moved = data["sites"]["https://moved.com"]
        assert moved["generator"] == "eleventy"
        assert moved["generator_name"] == "Eleventy v3.0.0"
        assert data["sites"]["https://good.com"]["generator"] is None
        assert "generator" in phases
        gets = [c for c in responses.calls if c.request.method == "GET"]
        assert [c.request.url for c in gets] == ["https://new.com/"]
