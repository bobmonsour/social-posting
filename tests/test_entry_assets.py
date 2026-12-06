import json
from pathlib import Path

import pytest

from services import entry_assets
from services.entry_assets import (
    delete_asset_files,
    delete_unreferenced,
    entry_refs,
    find_orphans,
    plan_asset_deletion,
    split_entries,
)


def site_bundledb(link, slug, favicon=None, **extra):
    return {"Type": "site", "Title": slug, "Link": link,
            "favicon": favicon if favicon is not None else f"/img/favicons/{slug}-favicon.png", **extra}


def site_showcase(link, slug, favicon=None):
    return {"title": slug, "link": link,
            "favicon": favicon if favicon is not None else f"/img/favicons/{slug}-favicon.png",
            "screenshotpath": f"/screenshots/{slug}-large.jpg",
            "ogImagePath": f"/og-images/{slug}-og.jpg"}


@pytest.fixture
def env(tmp_path):
    dirs = {
        "favicon": [str(tmp_path / "src-fav"), str(tmp_path / "site-fav")],
        "screenshot": [str(tmp_path / "src-shot"), str(tmp_path / "content-shot"), str(tmp_path / "site-shot")],
        "og-image": [str(tmp_path / "src-og"), str(tmp_path / "content-og"), str(tmp_path / "site-og")],
    }
    for ds in dirs.values():
        for d in ds:
            Path(d).mkdir()
    return {"dirs": dirs, "bundledb": tmp_path / "bundledb.json", "showcase": tmp_path / "showcase.json"}


def write(env, bundledb, showcase):
    env["bundledb"].write_text(json.dumps(bundledb))
    env["showcase"].write_text(json.dumps(showcase))


def touch_all(env, kind, filename):
    paths = []
    for d in env["dirs"][kind]:
        p = Path(d) / filename
        p.write_text("x")
        paths.append(str(p))
    return paths


def plan(env, link, showcase_only=False):
    return plan_asset_deletion(link, showcase_only, env["bundledb"], env["showcase"], dirs=env["dirs"])


def by_kind(p):
    return {item["kind"]: item for item in p}


class TestRefs:
    def test_ignores_icons_and_empty(self):
        assert entry_refs({"favicon": "#icon-globe", "screenshotpath": "", "ogImagePath": None}) == set()

    def test_collects_filenames(self):
        assert entry_refs(site_showcase("https://a.com", "a")) == {
            ("favicon", "a-favicon.png"), ("screenshot", "a-large.jpg"), ("og-image", "a-og.jpg")}


class TestSplitEntries:
    def test_site_takes_both(self):
        b = [site_bundledb("https://a.com", "a"), site_bundledb("https://b.com", "b")]
        s = [site_showcase("https://a.com", "a")]
        doomed, remaining = split_entries(b, s, "https://a.com")
        assert len(doomed) == 2 and len(remaining) == 1

    def test_blog_post_keeps_showcase(self):
        b = [{"Type": "blog post", "Link": "https://a.com", "favicon": "/img/favicons/a.png"}]
        s = [site_showcase("https://a.com", "a")]
        doomed, remaining = split_entries(b, s, "https://a.com")
        assert doomed == b and remaining == s

    def test_showcase_only(self):
        b = [site_bundledb("https://a.com", "a")]
        s = [site_showcase("https://a.com", "a")]
        doomed, remaining = split_entries(b, s, "https://a.com", showcase_only=True)
        assert doomed == s and remaining == b


class TestPlan:
    def test_unique_assets_all_copies(self, env):
        write(env, [site_bundledb("https://a.com", "a")], [site_showcase("https://a.com", "a")])
        fav = touch_all(env, "favicon", "a-favicon.png")
        shot = touch_all(env, "screenshot", "a-large.jpg")
        og = touch_all(env, "og-image", "a-og.jpg")
        p = by_kind(plan(env, "https://a.com"))
        assert p["favicon"]["status"] == "delete" and p["favicon"]["paths"] == fav
        assert p["screenshot"]["paths"] == shot
        assert p["og-image"]["paths"] == og

    def test_shared_favicon_kept(self, env):
        shared = "/img/favicons/author-favicon.png"
        write(env,
              [site_bundledb("https://a.com", "a", favicon=shared),
               {"Type": "blog post", "Title": "Post", "Link": "https://a.com/post", "favicon": shared},
               {"Type": "blog post", "Title": "Post 2", "Link": "https://a.com/post2", "favicon": shared}],
              [site_showcase("https://a.com", "a", favicon=shared)])
        touch_all(env, "favicon", "author-favicon.png")
        p = by_kind(plan(env, "https://a.com"))
        assert p["favicon"]["status"] == "shared"
        assert p["favicon"]["shared_by"] == 2
        assert p["favicon"]["paths"] == []

    def test_shared_screenshot_kept(self, env):
        other = site_showcase("https://www.a.com", "other")
        other["screenshotpath"] = "/screenshots/a-large.jpg"
        write(env, [], [site_showcase("https://a.com", "a"), other])
        touch_all(env, "screenshot", "a-large.jpg")
        p = by_kind(plan(env, "https://a.com", showcase_only=True))
        assert p["screenshot"]["status"] == "shared"

    def test_skipped_entry_still_counts(self, env):
        other = site_showcase("https://b.com", "b")
        other["ogImagePath"] = "/og-images/a-og.jpg"
        other["skip"] = True
        write(env, [], [site_showcase("https://a.com", "a"), other])
        assert by_kind(plan(env, "https://a.com", True))["og-image"]["status"] == "shared"

    def test_no_copies_on_disk(self, env):
        write(env, [], [site_showcase("https://a.com", "a")])
        p = by_kind(plan(env, "https://a.com", True))
        assert p["og-image"]["status"] == "none"

    def test_partial_copies(self, env):
        write(env, [], [site_showcase("https://a.com", "a")])
        src = Path(env["dirs"]["og-image"][0]) / "a-og.jpg"
        src.write_text("x")
        assert by_kind(plan(env, "https://a.com", True))["og-image"]["paths"] == [str(src)]

    def test_icon_favicon_not_listed(self, env):
        write(env, [], [site_showcase("https://a.com", "a", favicon="#icon-globe")])
        assert "favicon" not in by_kind(plan(env, "https://a.com", True))

    def test_unknown_link(self, env):
        write(env, [site_bundledb("https://a.com", "a")], [site_showcase("https://a.com", "a")])
        assert plan(env, "https://nope.com") == []


class TestDelete:
    def test_deletes_only_delete_items(self, env):
        write(env, [], [site_showcase("https://a.com", "a")])
        og = touch_all(env, "og-image", "a-og.jpg")
        p = [{"status": "delete", "paths": og}, {"status": "shared", "paths": ["/nope"]}]
        result = delete_asset_files(p)
        assert result == {"deleted": og, "errors": []}
        assert not any(Path(x).exists() for x in og)

    def test_missing_file_is_not_an_error(self, env):
        assert delete_asset_files([{"status": "delete", "paths": ["/no/such/file"]}]) == {"deleted": [], "errors": []}


class TestOrphans:
    def test_finds_unreferenced_files(self, env):
        write(env, [site_bundledb("https://a.com", "a")], [site_showcase("https://a.com", "a")])
        touch_all(env, "og-image", "a-og.jpg")
        stray = touch_all(env, "og-image", "gone-og.jpg")
        (Path(env["dirs"]["og-image"][0]) / ".DS_Store").write_text("x")
        orphans = find_orphans(env["bundledb"], env["showcase"], dirs=env["dirs"])
        assert orphans["og-image"] == {"gone-og.jpg": stray}
        assert orphans["favicon"] == {} and orphans["screenshot"] == {}

    def test_delete_unreferenced_refuses_referenced(self, env):
        write(env, [], [site_showcase("https://a.com", "a")])
        keep = touch_all(env, "og-image", "a-og.jpg")
        gone = touch_all(env, "og-image", "gone-og.jpg")
        result = delete_unreferenced([("og-image", "a-og.jpg"), ("og-image", "gone-og.jpg")],
                                     env["bundledb"], env["showcase"], dirs=env["dirs"])
        assert result["deleted"] == gone
        assert result["refused"] == [("og-image", "a-og.jpg", 1)]
        assert all(Path(x).exists() for x in keep)


class TestEditorDeleteRoutes:
    """The editor's delete endpoints remove image copies (temp dirs from conftest)."""

    def _setup(self, app, bundledb, showcase):
        Path(app.config["BUNDLEDB_PATH"]).write_text(json.dumps(bundledb))
        Path(app.config["SHOWCASE_PATH"]).write_text(json.dumps(showcase))
        dirs = app.config["ENTRY_ASSET_DIRS"]
        for ds in dirs.values():
            for d in ds:
                Path(d).mkdir(parents=True, exist_ok=True)
        return dirs

    def _touch(self, dirs, kind, filename):
        paths = [Path(d) / filename for d in dirs[kind]]
        for p in paths:
            p.write_text("x")
        return paths

    def test_preview_lists_assets(self, app, client, monkeypatch):
        dirs = self._setup(app, [site_bundledb("https://a.com", "a")], [site_showcase("https://a.com", "a")])
        self._touch(dirs, "screenshot", "a-large.jpg")
        res = client.post("/editor/delete-preview", json={"link": "https://a.com"}).get_json()
        assets = {a["kind"]: a for a in res["assets"]}
        assert assets["screenshot"]["status"] == "delete"
        assert len(assets["screenshot"]["paths"]) == 3
        assert assets["favicon"]["status"] == "none"

    def test_delete_removes_unique_keeps_shared(self, app, client, monkeypatch):
        monkeypatch.setattr("app.delete_showcase_output", lambda link: {"status": "not_found"})
        shared = "/img/favicons/author-favicon.png"
        dirs = self._setup(app,
                           [site_bundledb("https://a.com", "a", favicon=shared),
                            {"Type": "blog post", "Title": "P", "Link": "https://a.com/p", "favicon": shared}],
                           [site_showcase("https://a.com", "a", favicon=shared)])
        fav = self._touch(dirs, "favicon", "author-favicon.png")
        shot = self._touch(dirs, "screenshot", "a-large.jpg")
        og = self._touch(dirs, "og-image", "a-og.jpg")
        res = client.post("/editor/delete", json={"link": "https://a.com", "backup_created": True}).get_json()
        assert res["success"] is True
        assert sorted(res["assets"]["deleted"]) == sorted(str(p) for p in shot + og)
        assert not any(p.exists() for p in shot + og)
        assert all(p.exists() for p in fav)

    def test_showcase_only_delete_removes_assets(self, app, client, monkeypatch):
        monkeypatch.setattr("app.delete_showcase_output", lambda link: {"status": "not_found"})
        dirs = self._setup(app, [], [site_showcase("https://a.com", "a")])
        og = self._touch(dirs, "og-image", "a-og.jpg")
        res = client.post("/editor/delete", json={"link": "https://a.com", "showcase_only": True,
                                                  "backup_created": True}).get_json()
        assert res["success"] is True
        assert not any(p.exists() for p in og)

    def test_not_found_deletes_nothing(self, app, client):
        dirs = self._setup(app, [site_bundledb("https://a.com", "a")], [site_showcase("https://a.com", "a")])
        og = self._touch(dirs, "og-image", "a-og.jpg")
        res = client.post("/editor/delete", json={"link": "https://nope.com", "backup_created": True})
        assert res.status_code == 404
        assert all(p.exists() for p in og)


class TestAssetScanRoute:
    def test_lists_unreferenced(self, app, client):
        Path(app.config["BUNDLEDB_PATH"]).write_text("[]")
        Path(app.config["SHOWCASE_PATH"]).write_text(json.dumps([site_showcase("https://a.com", "a")]))
        dirs = app.config["ENTRY_ASSET_DIRS"]
        for ds in dirs.values():
            for d in ds:
                Path(d).mkdir(parents=True, exist_ok=True)
        for d in dirs["og-image"]:
            (Path(d) / "a-og.jpg").write_text("x")
            (Path(d) / "gone-og.jpg").write_text("x")
        data = client.get("/db-mgmt/asset-scan").get_json()
        assert data["total_images"] == 1
        assert data["total_copies"] == 3
        assert data["images"][0]["kind"] == "og-image"
        assert data["images"][0]["filename"] == "gone-og.jpg"
        # Read-only
        assert all((Path(d) / "gone-og.jpg").exists() for d in dirs["og-image"])

    def test_nothing_unreferenced(self, app, client):
        data = client.get("/db-mgmt/asset-scan").get_json()
        assert data == {"images": [], "total_images": 0, "total_copies": 0}

    def test_button_on_page(self, client):
        assert 'id="btn-asset-scan"' in client.get("/db-mgmt").get_data(as_text=True)
