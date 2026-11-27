import json
import os

import responses

SHOWCASE_URL = "https://sveltiacms.app/showcase"
SCRIPT_PATH = "/_astro/ShowcaseList.astro_astro_type_script_index_0_lang.BzizG8TC.js"

# Astro build: the page server-renders only the first batch of cards and loads
# the full dataset from the ShowcaseList client script.
SHOWCASE_PAGE = (
    "<html><head>"
    '<script type="module" src="/_astro/page.DZ88yi4l.js"></script>'
    f'<script type="module" src="{SCRIPT_PATH}"></script>'
    "</head><body><showcase-list></showcase-list></body></html>"
)

SITES = [
    {"name": "Eleventy Site", "url": "https://elev.example/", "framework": "eleventy",
     "description": "An 11ty site"},
    {"name": "Jekyll Site", "url": "https://jek.example/", "framework": "jekyll",
     "description": "A jekyll site"},
]


def _script_for(sites):
    """Mimic the bundle: labels object first, then the data as a template literal."""
    return (
        "var e={featured:`Favorite`,framework:{eleventy:`Eleventy`}},"
        "t=JSON.parse(`" + json.dumps(sites) + "`),n=e=>e;"
        "customElements.define(`showcase-list`,h);"
    )


def _register(script_body=None, page=SHOWCASE_PAGE):
    responses.add(responses.GET, SHOWCASE_URL, body=page, status=200)
    responses.add(
        responses.GET,
        "https://sveltiacms.app" + SCRIPT_PATH,
        body=script_body if script_body is not None else _script_for(SITES),
        status=200,
    )


@responses.activate
def test_sveltiacms_check_reads_astro_showcase_script(client, app, tmp_path):
    app.config["SVELTIACMS_SITES_PATH"] = str(tmp_path / "sveltiacms-sites.json")
    _register()

    resp = client.post("/db-mgmt/sveltiacms-check")
    assert resp.status_code == 200, resp.get_data(as_text=True)
    sites = resp.get_json()["sites"]
    assert sites == [{"name": "Eleventy Site", "url": "https://elev.example/",
                      "description": "An 11ty site"}]


@responses.activate
def test_sveltiacms_check_decodes_template_literal_escapes(client, app, tmp_path):
    """Backticks, ${ and backslashes in the data are escaped in a template literal."""
    app.config["SVELTIACMS_SITES_PATH"] = str(tmp_path / "sveltiacms-sites.json")
    sites = [{"name": "Tick `n` ${cash}", "url": "https://tick.example/",
              "framework": "eleventy", "description": 'Say "hi"\nthere \\o/'}]
    literal = (json.dumps(sites)
               .replace("\\", "\\\\").replace("`", "\\`").replace("${", "\\${"))
    script = "t=JSON.parse(`" + literal + "`);"
    _register(script_body=script)

    resp = client.post("/db-mgmt/sveltiacms-check")
    assert resp.status_code == 200, resp.get_data(as_text=True)
    got = resp.get_json()["sites"][0]
    assert got["name"] == "Tick `n` ${cash}"
    assert got["description"] == 'Say "hi"\nthere \\o/'


@responses.activate
def test_sveltiacms_check_decodes_script_as_utf8(client, app, tmp_path):
    """The script is served with no charset; non-ASCII names must survive."""
    app.config["SVELTIACMS_SITES_PATH"] = str(tmp_path / "sveltiacms-sites.json")
    sites = [{"name": "Mat på Fat", "url": "https://matpafat.example/",
              "framework": "eleventy", "description": "Café"}]
    responses.add(responses.GET, SHOWCASE_URL, body=SHOWCASE_PAGE, status=200)
    responses.add(
        responses.GET,
        "https://sveltiacms.app" + SCRIPT_PATH,
        body=_script_for(sites).encode("utf-8"),
        content_type="text/javascript",
        status=200,
    )

    resp = client.post("/db-mgmt/sveltiacms-check")
    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert resp.get_json()["sites"][0]["name"] == "Mat på Fat"


@responses.activate
def test_sveltiacms_check_errors_when_script_missing(client, app, tmp_path):
    app.config["SVELTIACMS_SITES_PATH"] = str(tmp_path / "sveltiacms-sites.json")
    responses.add(responses.GET, SHOWCASE_URL,
                  body="<html><body>No scripts</body></html>", status=200)

    resp = client.post("/db-mgmt/sveltiacms-check")
    assert resp.status_code == 502
    assert "ShowcaseList" in resp.get_json()["error"]


@responses.activate
def test_sveltiacms_check_errors_when_data_missing_from_script(client, app, tmp_path):
    app.config["SVELTIACMS_SITES_PATH"] = str(tmp_path / "sveltiacms-sites.json")
    _register(script_body="customElements.define(`showcase-list`,h);")

    resp = client.post("/db-mgmt/sveltiacms-check")
    assert resp.status_code == 502
    assert "site data" in resp.get_json()["error"]


@responses.activate
def test_sveltiacms_check_filters_sites_already_in_bundledb(client, app, tmp_path):
    """A site in bundledb.json but not showcase-data.json is not proposed as new."""
    app.config["SVELTIACMS_SITES_PATH"] = str(tmp_path / "sveltiacms-sites.json")
    with open(app.config["BUNDLEDB_PATH"], "w") as f:
        json.dump([{"Type": "site", "Title": "Eleventy Site",
                    "Link": "http://www.elev.example"}], f)
    with open(app.config["SHOWCASE_PATH"], "w") as f:
        json.dump([], f)
    _register()

    resp = client.post("/db-mgmt/sveltiacms-check")
    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert resp.get_json()["sites"] == []


@responses.activate
def test_sveltiacms_check_filters_sites_already_in_showcase(client, app, tmp_path):
    app.config["SVELTIACMS_SITES_PATH"] = str(tmp_path / "sveltiacms-sites.json")
    with open(app.config["SHOWCASE_PATH"], "w") as f:
        json.dump([{"title": "Eleventy Site", "link": "https://elev.example"}], f)
    _register()

    resp = client.post("/db-mgmt/sveltiacms-check")
    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert resp.get_json()["sites"] == []


@responses.activate
def test_sveltiacms_check_errors_when_showcase_file_missing(client, app, tmp_path):
    """Without the showcase data, duplicates can't be ruled out -- fail loudly."""
    queue_path = tmp_path / "sveltiacms-sites.json"
    app.config["SVELTIACMS_SITES_PATH"] = str(queue_path)
    os.remove(app.config["SHOWCASE_PATH"])
    _register()

    resp = client.post("/db-mgmt/sveltiacms-check")
    assert resp.status_code == 500
    assert "showcase-data.json" in resp.get_json()["error"]
    assert not queue_path.exists()


@responses.activate
def test_sveltiacms_check_errors_when_bundledb_malformed(client, app, tmp_path):
    app.config["SVELTIACMS_SITES_PATH"] = str(tmp_path / "sveltiacms-sites.json")
    with open(app.config["BUNDLEDB_PATH"], "w") as f:
        f.write('[{"Link": "https://half-writ')
    _register()

    resp = client.post("/db-mgmt/sveltiacms-check")
    assert resp.status_code == 500
    assert "bundledb.json" in resp.get_json()["error"]


@responses.activate
def test_sveltiacms_check_skips_queued_sites_already_in_db(client, app, tmp_path):
    """Queued sites that have since landed in either DB are marked skip."""
    queue_path = tmp_path / "sveltiacms-sites.json"
    app.config["SVELTIACMS_SITES_PATH"] = str(queue_path)
    queue_path.write_text(json.dumps([
        {"name": "In Bundledb", "url": "https://www.in-bundledb.example/"},
        {"name": "In Showcase", "url": "https://in-showcase.example"},
        {"name": "Still New", "url": "https://still-new.example/"},
    ]))
    with open(app.config["BUNDLEDB_PATH"], "w") as f:
        json.dump([{"Type": "site", "Link": "https://in-bundledb.example/"}], f)
    with open(app.config["SHOWCASE_PATH"], "w") as f:
        json.dump([{"link": "http://in-showcase.example/"}], f)
    _register()

    resp = client.post("/db-mgmt/sveltiacms-check")
    assert resp.status_code == 200, resp.get_data(as_text=True)
    data = resp.get_json()
    assert data["stale_skipped"] == 2
    assert data["queue_remaining"] == 1

    queue = json.loads(queue_path.read_text())
    skips = {e["name"]: bool(e.get("skip")) for e in queue}
    assert skips == {"In Bundledb": True, "In Showcase": True, "Still New": False}
