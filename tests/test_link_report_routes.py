import json
import threading
import time

import pytest

import app as app_module


@pytest.fixture
def link_paths(app, tmp_path):
    results = tmp_path / "showcase-link-results.json"
    report = tmp_path / "showcase-link-report.html"
    trash = tmp_path / "Trash"
    app.config["LINK_RESULTS_PATH"] = str(results)
    app.config["LINK_REPORT_HTML_PATH"] = str(report)
    app.config["TRASH_DIR"] = str(trash)
    app_module._link_check_state.update(
        running=False, phase=None, done=0, total=0, summary=None, error=None, finished_at=None,
    )
    yield {"results": results, "report": report, "trash": trash,
           "showcase": tmp_path / "showcase-data.json", "bundledb": tmp_path / "bundledb.json"}
    app.config.pop("LINK_RESULTS_PATH", None)
    app.config.pop("LINK_REPORT_HTML_PATH", None)
    app.config.pop("TRASH_DIR", None)


def _entry(title, link, status, category, **extra):
    return {"title": title, "link": link, "status": status, "category": category,
            "detail": extra.pop("detail", None), "http_status": None,
            "final_url": extra.pop("final_url", None),
            "consecutive_failures": extra.pop("consecutive_failures", 0),
            "first_failed": extra.pop("first_failed", None), "last_checked": "2026-12-05T18:00:00",
            "recovered_on_recheck": False, "history": [], **extra}


SITES = {
    "https://dead.com": _entry("Dead Site", "https://dead.com", "dead", "dns",
                               detail="Domain does not resolve", consecutive_failures=2,
                               first_failed="2026-12-01T10:00:00"),
    "https://failing.com": _entry("Failing Site", "https://failing.com", "failing", "http_4xx",
                                  detail="HTTP 404", consecutive_failures=1,
                                  first_failed="2026-12-05T18:00:00"),
    "https://moved.com": _entry("Moved Site", "https://moved.com", "review", "redirect_offsite",
                                final_url="https://elsewhere.com/"),
    "https://blocked.com": _entry("Blocked Site", "https://blocked.com", "blocked", "blocked",
                                  detail="HTTP 403"),
    "https://fine.com": _entry("Fine Site", "https://fine.com", "ok", None),
}


def _write(paths, sites=SITES, showcase_links=None, bundledb_links=()):
    paths["results"].write_text(json.dumps(
        {"last_run": "2026-12-05T18:00:00", "runs": 2, "summary": {}, "sites": sites}))
    links = showcase_links if showcase_links is not None else [e["link"] for e in sites.values()]
    paths["showcase"].write_text(json.dumps([{"title": "x", "link": l} for l in links]))
    paths["bundledb"].write_text(json.dumps(
        [{"Type": "site", "Title": "x", "Link": l} for l in bundledb_links]))


def _wait_for_finish(client, timeout=5):
    deadline = time.time() + timeout
    while time.time() < deadline:
        state = client.get("/db-mgmt/link-check/status").get_json()
        if not state["running"]:
            return state
        time.sleep(0.02)
    raise AssertionError("link check did not finish")


class TestDbMgmtButtons:
    def test_report_button_hidden_without_results(self, client, link_paths):
        html = client.get("/db-mgmt").get_data(as_text=True)
        assert 'id="btn-link-check"' in html
        assert 'id="btn-link-report"' in html
        assert 'style="display: none;">View Link Report' in html

    def test_report_button_shown_with_results(self, client, link_paths):
        _write(link_paths)
        html = client.get("/db-mgmt").get_data(as_text=True)
        assert 'style="display: none;">View Link Report' not in html

    def test_report_button_grayed_while_running(self, client, link_paths):
        _write(link_paths)
        app_module._link_check_state["running"] = True
        html = client.get("/db-mgmt").get_data(as_text=True)
        assert 'btn-nav is-disabled' in html
        assert 'data-running="true"' in html


class TestLinkCheckRun:
    def test_runs_and_reports_progress(self, client, link_paths, monkeypatch):
        seen = []
        release = threading.Event()

        def fake_run_check(showcase_path, results_path, quiet=False, progress=None, **kw):
            seen.append((showcase_path, results_path, quiet))
            progress("check", 0, 3)
            progress("check", 2, 3)
            release.wait(2)
            progress("recheck", 1, 1)
            return {"summary": {"ok": 3}}

        monkeypatch.setattr(app_module.showcase_links, "run_check", fake_run_check)
        monkeypatch.setattr(app_module.showcase_links, "generate_report", lambda r, o: None)

        assert client.post("/db-mgmt/link-check").get_json() == {"ok": True}
        # Mid-run: progress visible, a second start is refused.
        for _ in range(100):
            state = client.get("/db-mgmt/link-check/status").get_json()
            if state["done"] == 2:
                break
            time.sleep(0.01)
        assert state["running"] is True
        assert (state["phase"], state["done"], state["total"]) == ("check", 2, 3)
        assert client.post("/db-mgmt/link-check").status_code == 409

        release.set()
        state = _wait_for_finish(client)
        assert state["summary"] == {"ok": 3}
        assert state["error"] is None
        assert seen == [(str(link_paths["showcase"]), str(link_paths["results"]), True)]

    def test_error_is_reported(self, client, link_paths, monkeypatch):
        def boom(*a, **kw):
            raise FileNotFoundError("showcase-data.json")
        monkeypatch.setattr(app_module.showcase_links, "run_check", boom)
        client.post("/db-mgmt/link-check")
        state = _wait_for_finish(client)
        assert "FileNotFoundError" in state["error"]
        # A failed run can be retried.
        assert client.post("/db-mgmt/link-check").status_code == 200
        _wait_for_finish(client)

    def test_status_reports_results_exist(self, client, link_paths):
        assert client.get("/db-mgmt/link-check/status").get_json()["results_exist"] is False
        _write(link_paths)
        assert client.get("/db-mgmt/link-check/status").get_json()["results_exist"] is True


class TestLinkReportPage:
    def test_no_results(self, client, link_paths):
        html = client.get("/link-report").get_data(as_text=True)
        assert "No link check results yet" in html

    def test_sections_and_links(self, client, link_paths):
        _write(link_paths)
        html = client.get("/link-report").get_data(as_text=True)
        assert "Dead (<span" in html
        for title in ("Dead Site", "Failing Site", "Moved Site", "Blocked Site"):
            assert title in html
        assert "Fine Site" not in html
        assert 'href="https://dead.com" target="_blank" rel="noopener"' in html
        assert 'href="https://elsewhere.com/" target="_blank" rel="noopener"' in html

    def test_remove_buttons_not_on_blocked(self, client, link_paths):
        _write(link_paths)
        html = client.get("/link-report").get_data(as_text=True)
        assert html.count("linkreport-remove") == 3
        blocked = html.split('data-link="https://blocked.com"')[1].split("</div>\n        </div>")[0]
        assert "linkreport-remove" not in blocked

    def test_checkboxes_only_in_failing(self, client, link_paths):
        sites = dict(SITES)
        sites["https://failing2.com"] = _entry("Failing Two", "https://failing2.com", "failing",
                                               "dns", consecutive_failures=1)
        _write(link_paths, sites=sites)
        html = client.get("/link-report").get_data(as_text=True)
        assert html.count('class="linkreport-select"') == 2
        assert 'id="failing-select-all"' in html
        assert 'id="btn-remove-selected"' in html
        for link in ("https://dead.com", "https://moved.com", "https://blocked.com"):
            row = html.split(f'data-link="{link}"')[1].split("linkreport-entry-main")[0]
            assert "linkreport-select" not in row

    def test_no_bulk_bar_when_failing_empty(self, client, link_paths):
        sites = {k: v for k, v in SITES.items() if v["status"] != "failing"}
        _write(link_paths, sites=sites)
        html = client.get("/link-report").get_data(as_text=True)
        assert 'id="btn-remove-selected"' not in html

    def test_hides_sites_no_longer_in_showcase(self, client, link_paths):
        _write(link_paths, showcase_links=["https://failing.com"])
        html = client.get("/link-report").get_data(as_text=True)
        assert "Dead Site" not in html
        assert "Failing Site" in html

    def test_marks_showcase_only(self, client, link_paths):
        _write(link_paths, bundledb_links=["https://dead.com"])
        html = client.get("/link-report").get_data(as_text=True)
        dead = html.split('data-link="https://dead.com"')[1][:200]
        failing = html.split('data-link="https://failing.com"')[1][:200]
        assert 'data-showcase-only="false"' in dead
        assert 'data-showcase-only="true"' in failing


class TestForget:
    def test_removes_entry_and_updates_summary(self, client, link_paths):
        _write(link_paths)
        res = client.post("/link-report/forget", json={"link": "https://dead.com/"})
        assert res.get_json() == {"success": True, "removed": True}
        data = json.loads(link_paths["results"].read_text())
        assert "https://dead.com" not in data["sites"]
        assert data["summary"]["dead"] == 0
        assert data["summary"]["checked"] == 4

    def test_unknown_link(self, client, link_paths):
        _write(link_paths)
        before = link_paths["results"].read_text()
        res = client.post("/link-report/forget", json={"link": "https://nope.com"})
        assert res.get_json()["removed"] is False
        assert link_paths["results"].read_text() == before

    def test_missing_link(self, client, link_paths):
        assert client.post("/link-report/forget", json={}).status_code == 400


class TestReset:
    def test_moves_files_to_trash(self, client, link_paths):
        _write(link_paths)
        link_paths["report"].write_text("<html></html>")
        app_module._link_check_state["summary"] = {"ok": 1}
        res = client.post("/db-mgmt/link-check/reset")
        assert res.get_json() == {"ok": True, "trashed": [
            "showcase-link-results.json", "showcase-link-report.html"]}
        assert not link_paths["results"].exists()
        assert not link_paths["report"].exists()
        assert (link_paths["trash"] / "showcase-link-results.json").exists()
        assert (link_paths["trash"] / "showcase-link-report.html").exists()
        assert app_module._link_check_state["summary"] is None
        assert client.get("/db-mgmt/link-check/status").get_json()["results_exist"] is False

    def test_name_clash_in_trash_keeps_both(self, client, link_paths):
        link_paths["trash"].mkdir()
        (link_paths["trash"] / "showcase-link-results.json").write_text("older")
        _write(link_paths)
        client.post("/db-mgmt/link-check/reset")
        names = sorted(p.name for p in link_paths["trash"].iterdir())
        assert len(names) == 2
        assert (link_paths["trash"] / "showcase-link-results.json").read_text() == "older"

    def test_nothing_to_reset(self, client, link_paths):
        res = client.post("/db-mgmt/link-check/reset")
        assert res.get_json() == {"ok": True, "trashed": []}

    def test_refused_while_running(self, client, link_paths):
        _write(link_paths)
        app_module._link_check_state["running"] = True
        assert client.post("/db-mgmt/link-check/reset").status_code == 409
        assert link_paths["results"].exists()

    def test_never_touches_data_files(self, client, link_paths):
        _write(link_paths, bundledb_links=["https://dead.com"])
        before = (link_paths["showcase"].read_text(), link_paths["bundledb"].read_text())
        client.post("/db-mgmt/link-check/reset")
        assert (link_paths["showcase"].read_text(), link_paths["bundledb"].read_text()) == before

    def test_button_follows_results(self, client, link_paths):
        html = client.get("/db-mgmt").get_data(as_text=True)
        assert 'style="display: none;">Reset Link History' in html
        _write(link_paths)
        html = client.get("/db-mgmt").get_data(as_text=True)
        assert 'style="display: none;">Reset Link History' not in html
