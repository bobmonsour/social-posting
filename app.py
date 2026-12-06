import json
import os
import re
import shutil
import subprocess
import threading
import uuid
from datetime import date, datetime, timezone
from urllib.parse import urlparse

from flask import Flask, redirect, render_template, request, jsonify, url_for, send_from_directory

import copy

import config
from modes import all_modes, get_mode
from platforms import get_platform
from platforms.base import LinkCard, MediaAttachment
from services.media import process_uploads, cleanup_uploads, compress_for_bluesky, get_mime_type
from services.link_card import fetch_og_metadata
from services.social_links import extract_social_links
from services.bwe_list import get_bwe_lists, mark_bwe_posted, update_bwe_after_post, delete_bwe_posted, delete_bwe_to_post, add_bwe_to_post
from services.issue_counts import get_latest_issue_counts, get_last_published_issue
from services.insights import generate_insights
from services.issue_records import generate_issue_records
from services.latest_data import generate_latest_data
from services.blog_post import create_blog_post, summarize_blog_post, blog_post_exists
from services.og_image import derive_og_image_path
from services.slugify import slugify
from services.showcase_output import (
    delete_showcase_output,
    showcase_output_path,
    showcase_slug_for_site,
)
from services import showcase_links
from services import entry_assets

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 16 * 1024 * 1024  # 16MB upload limit


@app.template_filter("friendly_time")
def friendly_time(iso_timestamp):
    """Convert ISO timestamp to 'Feb 14, 2026 15:43' format."""
    try:
        dt = datetime.fromisoformat(iso_timestamp)
        return dt.strftime("%b %-d, %Y %H:%M")
    except (ValueError, TypeError):
        return iso_timestamp[:16].replace("T", " ") if iso_timestamp else ""


@app.context_processor
def cache_busting():
    """Provide static asset cache-busting timestamps to templates."""
    static_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
    versions = {}
    for key, rel_path in [("css_version", "css/style.css"), ("js_version", "js/editor.js"), ("dbmgmt_js_version", "js/db_mgmt.js"), ("linkreport_js_version", "js/link_report.js"), ("favicon_version", "img/favicon.svg")]:
        try:
            versions[key] = int(os.path.getmtime(os.path.join(static_dir, rel_path)))
        except OSError:
            versions[key] = 0
    return versions

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
HISTORY_FILE = os.path.join(_BASE_DIR, "posts", "history.json")
DRAFT_IMAGES_DIR = os.path.join(_BASE_DIR, "posts", "draft_images")

BUNDLEDB_PATH = "/Users/Bob/Dropbox/Docs/Sites/11tybundle/11tybundledb/bundledb.json"
BUNDLEDB_BACKUP_DIR = "/Users/Bob/Dropbox/Docs/Sites/11tybundle/11tybundledb/bundledb-backups"
SHOWCASE_BACKUP_DIR = "/Users/Bob/Dropbox/Docs/Sites/11tybundle/11tybundledb/showcase-data-backups"
SHOWCASE_PATH = "/Users/Bob/Dropbox/Docs/Sites/11tybundle/11tybundledb/showcase-data.json"
BUNDLEDB_DIR = "/Users/Bob/Dropbox/Docs/Sites/11tybundle/11tybundledb"
SCREENSHOT_DIR = os.path.join(BUNDLEDB_DIR, "screenshots")
SCREENSHOT_SCRIPT = os.path.join(_BASE_DIR, "scripts", "capture-screenshot.js")
SVELTIACMS_SITES_PATH = os.path.join(_BASE_DIR, "data", "sveltiacms-sites.json")
STASH_PATH = os.path.join(_BASE_DIR, "data", "stashed-entries.json")
LINK_RESULTS_PATH = str(showcase_links.DEFAULT_RESULTS_PATH)
LINK_REPORT_HTML_PATH = str(showcase_links.DEFAULT_OUTPUT_PATH)
TRASH_DIR = os.path.expanduser("~/.Trash")


def _get_path(key):
    """Get a path from app.config, falling back to the module-level constant."""
    defaults = {
        "HISTORY_FILE": HISTORY_FILE,
        "DRAFT_IMAGES_DIR": DRAFT_IMAGES_DIR,
        "BUNDLEDB_PATH": BUNDLEDB_PATH,
        "BUNDLEDB_BACKUP_DIR": BUNDLEDB_BACKUP_DIR,
        "SHOWCASE_BACKUP_DIR": SHOWCASE_BACKUP_DIR,
        "SHOWCASE_PATH": SHOWCASE_PATH,
        "BUNDLEDB_DIR": BUNDLEDB_DIR,
        "SVELTIACMS_SITES_PATH": SVELTIACMS_SITES_PATH,
        "STASH_PATH": STASH_PATH,
        "LINK_RESULTS_PATH": LINK_RESULTS_PATH,
        "LINK_REPORT_HTML_PATH": LINK_REPORT_HTML_PATH,
        "TRASH_DIR": TRASH_DIR,
        "ENTRY_ASSET_DIRS": entry_assets.DEFAULT_ASSET_DIRS,
    }
    return app.config.get(key, defaults.get(key, ""))


def _create_backup_with_pruning(source_path, backup_dir, prefix, max_backups=25):
    """Create a timestamped backup and prune old backups beyond max_backups."""
    os.makedirs(backup_dir, exist_ok=True)
    timestamp = datetime.now().strftime("%Y-%m-%d--%H%M%S")
    backup_path = os.path.join(backup_dir, f"{prefix}-{timestamp}.json")
    shutil.copy2(source_path, backup_path)

    # Prune oldest backups if over limit
    backups = sorted(f for f in os.listdir(backup_dir) if f.startswith(prefix) and f.endswith(".json"))
    while len(backups) > max_backups:
        os.remove(os.path.join(backup_dir, backups.pop(0)))


def _read_history():
    path = _get_path("HISTORY_FILE")
    if not os.path.exists(path):
        return []
    with open(path, "r") as f:
        return json.load(f)


def _write_history(entries):
    path = _get_path("HISTORY_FILE")
    with open(path, "w") as f:
        json.dump(entries, f, indent=2)


def save_post(text, platforms, link_url=None, image_count=0, is_draft=False, images=None,
              mode=None, platform_texts=None):
    """Prepend a new entry to history and write back."""
    entry = {
        "id": str(uuid.uuid4()),
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "text": text,
        "platforms": platforms,  # list of {name, post_url}
        "link_url": link_url or None,
        "image_count": image_count,
        "is_draft": is_draft,
        "images": images or [],
    }
    if mode:
        entry["mode"] = mode
        entry["platform_texts"] = platform_texts
    history = _read_history()
    history.insert(0, entry)
    _write_history(history)
    return entry


def load_recent_posts(n=10):
    return _read_history()[:n]


def showcase_url_for_site(site_url):
    """Build the 11tybundle.dev per-site Showcase page URL for *site_url*.

    Returns None if the URL has no parseable hostname. The slug comes from
    ``services.showcase_output``, which also uses it to locate the generated
    page directory in ``_site``.
    """
    slug = showcase_slug_for_site(site_url)
    if not slug:
        return None
    return f"https://11tybundle.dev/showcase/{slug}/"


def _annotate_bwe_with_drafts(bwe_to_post, history):
    """Tag each BWE site with its draft_id (if a matching draft exists) and the
    11tybundle.dev Showcase page URL used as the link-card default."""
    for site in bwe_to_post:
        site["draft_id"] = None
        site["showcase_url"] = showcase_url_for_site(site["url"])
        for entry in history:
            if (entry.get("is_draft") and entry.get("mode") == "11ty-bwe"
                    and entry.get("link_url") == site["url"]):
                site["draft_id"] = entry["id"]
                break


def _resolve_modes(issue_number):
    """Deep-copy modes and substitute {issue_number} placeholder in prefixes/suffixes."""
    modes = copy.deepcopy(all_modes())
    for mode_name, mode in modes.items():
        # 11ty-bundle-issue posts announce the issue that just published,
        # so the placeholder resolves to one less than the next-issue number.
        if mode_name == "11ty-bundle-issue" and isinstance(issue_number, int):
            value = str(issue_number - 1)
        else:
            value = str(issue_number)
        for key in ("prefixes", "suffixes"):
            mapping = mode.get(key)
            if mapping:
                for platform, text in mapping.items():
                    mapping[platform] = text.replace("{issue_number}", value)
    return modes


@app.route("/social")
def compose():
    bwe_to_post, bwe_posted = get_bwe_lists()
    recent = load_recent_posts()
    _annotate_bwe_with_drafts(bwe_to_post, recent)
    issue_counts = get_latest_issue_counts()
    issue_number = issue_counts["issue_number"] if issue_counts else ""
    return render_template(
        "compose.html",
        mastodon_available=config.mastodon_configured(),
        bluesky_available=config.bluesky_configured(),
        discord_available=config.discord_configured(),
        discord_content_available=config.discord_content_configured(),
        recent_posts=recent,
        modes=_resolve_modes(issue_number),
        bwe_to_post=bwe_to_post,
        bwe_posted=bwe_posted,
        issue_counts=issue_counts,
    )


@app.route("/post", methods=["POST"])
def post():
    text = request.form.get("text", "").strip()
    is_draft = request.form.get("is_draft") == "on"
    platforms_selected = request.form.getlist("platforms")
    link_url = request.form.get("link_url", "").strip()

    # Mode support: read per-platform texts (always, since UI uses per-platform textareas)
    mode = request.form.get("mode", "").strip() or None
    platform_texts = {}
    for pname in ["mastodon", "bluesky", "discord", "discord_content"]:
        pt = request.form.get(f"text_{pname}", "").strip()
        if pt:
            platform_texts[pname] = pt
    if not platform_texts:
        platform_texts = None

    if not text and not platform_texts:
        return render_template(
            "result.html",
            results=[{"platform": "error", "success": False, "error": "No text provided"}],
        )

    draft_images_dir = _get_path("DRAFT_IMAGES_DIR")

    # --- Draft path: save and redirect, skip posting ---
    if is_draft:
        # Process any newly uploaded images
        files = request.files.getlist("images")
        alt_texts = [request.form.get(f"alt_text_{i}", "") for i in range(4)]
        attachments = process_uploads(files, alt_texts)

        # Generate draft ID and save images to persistent storage
        draft_id = str(uuid.uuid4())
        draft_images = []
        draft_dir = os.path.join(draft_images_dir, draft_id)

        # Carry over any existing draft images
        old_draft_id = None
        draft_image_data = request.form.get("draft_image_data", "").strip()
        if draft_image_data:
            try:
                draft_items = json.loads(draft_image_data)
                for item in draft_items:
                    if len(draft_images) + len(attachments) >= config.MAX_IMAGES:
                        break
                    old_did = item["draft_id"]
                    old_draft_id = old_did
                    fname = item["filename"]
                    src = os.path.join(draft_images_dir, old_did, fname)
                    if os.path.exists(src):
                        os.makedirs(draft_dir, exist_ok=True)
                        dest = os.path.join(draft_dir, fname)
                        shutil.copy2(src, dest)
                        draft_images.append({
                            "filename": fname,
                            "alt_text": item.get("alt_text", ""),
                            "mime_type": item.get("mime_type", get_mime_type(src)),
                        })
            except (json.JSONDecodeError, KeyError):
                pass

        # Save newly uploaded images
        if attachments:
            os.makedirs(draft_dir, exist_ok=True)
            for att in attachments:
                filename = os.path.basename(att.file_path)
                dest = os.path.join(draft_dir, filename)
                shutil.copy2(att.file_path, dest)
                draft_images.append({
                    "filename": filename,
                    "alt_text": att.alt_text,
                    "mime_type": att.mime_type,
                })
            cleanup_uploads(attachments)

        # Clean up old draft images directory
        if old_draft_id:
            old_dir = os.path.join(draft_images_dir, old_draft_id)
            shutil.rmtree(old_dir, ignore_errors=True)

        bwe_name = request.form.get("bwe_site_name", "").strip()
        bwe_url = request.form.get("bwe_site_url", "").strip()

        entry = {
            "id": draft_id,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "text": text,
            "platforms": [],
            "link_url": link_url or None,
            "image_count": len(draft_images),
            "is_draft": True,
            "images": draft_images,
        }
        if mode:
            entry["mode"] = mode
            entry["platform_texts"] = platform_texts
        if bwe_name and bwe_url:
            entry["bwe_site_name"] = bwe_name
            entry["bwe_site_url"] = bwe_url

        history = _read_history()

        # Remove any existing BWE draft with the same URL
        if mode == "11ty-bwe" and link_url:
            for old in history:
                if (old.get("is_draft") and old.get("mode") == "11ty-bwe"
                        and old.get("link_url") == link_url):
                    img_dir = os.path.join(draft_images_dir, old["id"])
                    shutil.rmtree(img_dir, ignore_errors=True)
            history = [e for e in history
                       if not (e.get("is_draft") and e.get("mode") == "11ty-bwe"
                               and e.get("link_url") == link_url)]

        history.insert(0, entry)
        _write_history(history)
        return redirect(url_for("compose"))

    # --- Normal post path ---
    if not platforms_selected:
        return render_template(
            "result.html",
            results=[{"platform": "error", "success": False, "error": "No platform selected"}],
        )

    # Process image uploads (newly selected files)
    files = request.files.getlist("images")
    alt_texts = []
    for i in range(4):
        alt_texts.append(request.form.get(f"alt_text_{i}", ""))
    attachments = process_uploads(files, alt_texts)

    # Process draft images carried over from a saved draft
    draft_image_data = request.form.get("draft_image_data", "").strip()
    draft_id_to_clean = None
    if draft_image_data:
        try:
            draft_items = json.loads(draft_image_data)
            for item in draft_items:
                if len(attachments) >= config.MAX_IMAGES:
                    break
                did = item["draft_id"]
                fname = item["filename"]
                alt = item.get("alt_text", "")
                fpath = os.path.join(draft_images_dir, did, fname)
                if os.path.exists(fpath):
                    mime = get_mime_type(fpath)
                    attachments.append(MediaAttachment(
                        file_path=fpath,
                        mime_type=mime,
                        alt_text=alt,
                    ))
                    draft_id_to_clean = did
        except (json.JSONDecodeError, KeyError):
            pass

    # Process link card
    link_card = None
    if link_url and not attachments:
        link_card = fetch_og_metadata(link_url)

    results = []
    for platform_name in platforms_selected:
        try:
            client = get_platform(platform_name)
            if not client.validate_credentials():
                results.append({
                    "platform": platform_name,
                    "success": False,
                    "error": f"{platform_name} credentials not configured",
                })
                continue

            # Platform-specific content warning
            cw = None
            if platform_name == "mastodon":
                cw = request.form.get("cw_mastodon", "").strip() or None
            elif platform_name == "bluesky":
                cw = request.form.get("cw_bluesky", "").strip() or None
            elif platform_name == "discord":
                cw = request.form.get("cw_discord", "").strip() or None
            elif platform_name == "discord_content":
                cw = request.form.get("cw_discord_content", "").strip() or None

            # For Bluesky, compress images if needed
            media = attachments
            if platform_name == "bluesky" and attachments:
                for att in attachments:
                    compressed_path = compress_for_bluesky(att.file_path, att.mime_type)
                    if compressed_path != att.file_path:
                        att.file_path = compressed_path

            # Use per-platform text when mode is active
            post_text = (platform_texts or {}).get(platform_name, text)
            if platform_name == "mastodon" and link_card and link_card.url:
                if link_card.url not in post_text:
                    post_text = f"{post_text}\n\n{link_card.url}"

            result = client.post(
                text=post_text,
                media=media if media else None,
                content_warning=cw,
                link_card=link_card if platform_name != "mastodon" else None,
            )
            results.append({
                "platform": result.platform,
                "success": result.success,
                "post_url": result.post_url,
                "error": result.error,
            })
        except Exception as e:
            results.append({
                "platform": platform_name,
                "success": False,
                "error": str(e),
            })

    # Determine success/failure
    any_failed = any(not r["success"] for r in results)
    platform_entries = []
    for r in results:
        if r["success"]:
            platform_entries.append({"name": r["platform"], "post_url": r.get("post_url", "")})

    if any_failed and attachments:
        # Persist images for retry (same as draft image flow)
        failed_id = str(uuid.uuid4())
        failed_dir = os.path.join(draft_images_dir, failed_id)
        failed_images = []

        # Carry over draft images if present
        if draft_id_to_clean:
            src_dir = os.path.join(draft_images_dir, draft_id_to_clean)
            for att in attachments:
                if att.file_path.startswith(src_dir):
                    fname = os.path.basename(att.file_path)
                    os.makedirs(failed_dir, exist_ok=True)
                    dest = os.path.join(failed_dir, fname)
                    shutil.copy2(att.file_path, dest)
                    failed_images.append({
                        "filename": fname,
                        "alt_text": att.alt_text,
                        "mime_type": att.mime_type,
                    })

        # Save newly uploaded images
        for att in attachments:
            if att.file_path.startswith(config.UPLOAD_FOLDER):
                fname = os.path.basename(att.file_path)
                os.makedirs(failed_dir, exist_ok=True)
                dest = os.path.join(failed_dir, fname)
                shutil.copy2(att.file_path, dest)
                failed_images.append({
                    "filename": fname,
                    "alt_text": att.alt_text,
                    "mime_type": att.mime_type,
                })

        # Clean up originals
        newly_uploaded = [a for a in attachments if a.file_path.startswith(config.UPLOAD_FOLDER)]
        cleanup_uploads(newly_uploaded)
        if draft_id_to_clean:
            old_dir = os.path.join(draft_images_dir, draft_id_to_clean)
            shutil.rmtree(old_dir, ignore_errors=True)

        # Save failed entry with images for retry
        entry = {
            "id": failed_id,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "text": text,
            "platforms": platform_entries,
            "link_url": link_url or None,
            "image_count": len(failed_images),
            "is_draft": False,
            "is_failed": True,
            "images": failed_images,
        }
        if mode:
            entry["mode"] = mode
            entry["platform_texts"] = platform_texts
        history = _read_history()
        history.insert(0, entry)
        _write_history(history)
    else:
        # Clean up uploaded files (skip draft images — removed separately)
        newly_uploaded = [a for a in attachments if a.file_path.startswith(config.UPLOAD_FOLDER)]
        cleanup_uploads(newly_uploaded)

        # Clean up draft images directory if we used any
        if draft_id_to_clean:
            draft_dir = os.path.join(draft_images_dir, draft_id_to_clean)
            shutil.rmtree(draft_dir, ignore_errors=True)

        # Save to history with platform results
        save_post(
            text=text,
            platforms=platform_entries,
            link_url=link_url,
            image_count=len(attachments),
            is_draft=False,
            mode=mode,
            platform_texts=platform_texts,
        )

    # Update BWE list if this was a BWE mode post
    bwe_name = request.form.get("bwe_site_name", "").strip()
    bwe_url = request.form.get("bwe_site_url", "").strip()
    if mode == "11ty-bwe" and bwe_name and bwe_url:
        platform_letter_map = {"mastodon": "M", "bluesky": "B", "discord": "D", "discord_content": "C"}
        posted_platforms = [
            platform_letter_map[r["platform"]]
            for r in results
            if r["success"] and r["platform"] in platform_letter_map
        ]
        if posted_platforms:
            timestamp = datetime.now(timezone.utc).isoformat()
            update_bwe_after_post(bwe_name, bwe_url, posted_platforms, timestamp)

    return render_template("result.html", results=results)


@app.route("/draft-image/<draft_id>/<filename>")
def draft_image(draft_id, filename):
    draft_dir = os.path.join(_get_path("DRAFT_IMAGES_DIR"), draft_id)
    return send_from_directory(draft_dir, filename)


@app.route("/draft/<draft_id>")
def use_draft(draft_id):
    history = _read_history()
    draft = None
    remaining = []
    for entry in history:
        if entry["id"] == draft_id and entry.get("is_draft"):
            draft = entry
        else:
            remaining.append(entry)
    if draft is None:
        return redirect(url_for("compose"))
    # Remove the draft from history
    _write_history(remaining)
    bwe_to_post, bwe_posted = get_bwe_lists()
    recent = load_recent_posts()
    _annotate_bwe_with_drafts(bwe_to_post, recent)
    issue_counts = get_latest_issue_counts()
    issue_number = issue_counts["issue_number"] if issue_counts else ""
    return render_template(
        "compose.html",
        mastodon_available=config.mastodon_configured(),
        bluesky_available=config.bluesky_configured(),
        discord_available=config.discord_configured(),
        discord_content_available=config.discord_content_configured(),
        recent_posts=recent,
        draft=draft,
        modes=_resolve_modes(issue_number),
        bwe_to_post=bwe_to_post,
        bwe_posted=bwe_posted,
    )


@app.route("/retry/<post_id>")
def retry_post(post_id):
    history = _read_history()
    failed = None
    remaining = []
    for entry in history:
        if entry["id"] == post_id and (entry.get("is_failed") or (not entry.get("is_draft") and not entry.get("platforms"))):
            failed = entry
        else:
            remaining.append(entry)
    if failed is None:
        return redirect(url_for("compose"))
    # Remove the failed entry from history
    _write_history(remaining)
    bwe_to_post, bwe_posted = get_bwe_lists()
    recent = load_recent_posts()
    _annotate_bwe_with_drafts(bwe_to_post, recent)
    issue_counts = get_latest_issue_counts()
    issue_number = issue_counts["issue_number"] if issue_counts else ""
    return render_template(
        "compose.html",
        mastodon_available=config.mastodon_configured(),
        bluesky_available=config.bluesky_configured(),
        discord_available=config.discord_configured(),
        discord_content_available=config.discord_content_configured(),
        recent_posts=recent,
        draft=failed,
        modes=_resolve_modes(issue_number),
        bwe_to_post=bwe_to_post,
        bwe_posted=bwe_posted,
    )


@app.route("/draft/<draft_id>/delete", methods=["POST"])
def delete_draft(draft_id):
    return _delete_entry(draft_id)


@app.route("/post/<post_id>/delete", methods=["POST"])
def delete_post(post_id):
    return _delete_entry(post_id)


def _delete_entry(entry_id):
    history = _read_history()
    remaining = []
    for entry in history:
        if entry["id"] == entry_id:
            # Clean up any persisted images
            img_dir = os.path.join(_get_path("DRAFT_IMAGES_DIR"), entry_id)
            shutil.rmtree(img_dir, ignore_errors=True)
        else:
            remaining.append(entry)
    _write_history(remaining)
    return redirect(url_for("compose"))


@app.route("/link-preview", methods=["POST"])
def link_preview():
    data = request.get_json()
    url = data.get("url", "").strip() if data else ""
    if not url:
        return jsonify({"error": "No URL provided"}), 400

    card = fetch_og_metadata(url)
    result = {
        "title": card.title,
        "description": card.description,
        "image_url": card.image_url,
    }

    # Verify OG image dimensions for bobmonsour.com links
    if "bobmonsour.com" in url and card.image_data:
        from io import BytesIO
        from PIL import Image as PILImage
        try:
            img = PILImage.open(BytesIO(card.image_data))
            w, h = img.size
            if abs(w - 1200) > 50 or abs(h - 630) > 50:
                result["og_warning"] = (
                    f"OG image is {w}x{h}px (expected ~1200x630)"
                )
        except Exception:
            result["og_warning"] = "Could not read OG image dimensions"

    return jsonify(result)


def _lookup_social_links_from_bundledb(site_url):
    """Check bundledb for social links matching a site URL via AuthorSite.

    Normalizes URLs (lowercase, strip trailing slash, strip www.) for matching.
    Returns {"mastodon": "@user@instance", "bluesky": "@handle"} or None if no match.
    """
    from services.social_links import _url_to_mastodon_mention, _url_to_bluesky_mention

    def _normalize(u):
        u = u.lower().rstrip("/")
        if not u.startswith(("http://", "https://")):
            u = "https://" + u
        from urllib.parse import urlparse
        parsed = urlparse(u)
        host = (parsed.hostname or "").lstrip("www.")
        return f"{parsed.scheme}://{host}{parsed.path.rstrip('/')}"

    normalized_site = _normalize(site_url)

    try:
        with open(_get_path("BUNDLEDB_PATH"), "r") as f:
            data = json.load(f)
    except Exception:
        return None

    for item in data:
        author_site = item.get("AuthorSite", "")
        if not author_site:
            continue
        if _normalize(author_site) == normalized_site:
            sl = item.get("socialLinks", {})
            mastodon_url = sl.get("mastodon", "")
            bluesky_url = sl.get("bluesky", "")
            if mastodon_url or bluesky_url:
                result = {"mastodon": "", "bluesky": ""}
                if mastodon_url:
                    result["mastodon"] = _url_to_mastodon_mention(mastodon_url)
                if bluesky_url:
                    result["bluesky"] = _url_to_bluesky_mention(bluesky_url)
                if result["mastodon"] or result["bluesky"]:
                    return result

    return None


@app.route("/social-links", methods=["POST"])
def social_links():
    data = request.get_json()
    url = data.get("url", "").strip() if data else ""
    if not url:
        return jsonify({"error": "No URL"}), 400
    # Check bundledb first for existing social links via AuthorSite match
    links = _lookup_social_links_from_bundledb(url)
    if links:
        return jsonify(links)
    # Fall back to scraping the site's HTML
    links = extract_social_links(url)
    return jsonify(links)


@app.route("/create-blog-post/check", methods=["POST"])
def check_blog_post_exists_route():
    data = request.get_json()
    issue_number = data.get("issue_number") if data else None
    if not issue_number:
        return jsonify({"exists": False})
    return jsonify({"exists": blog_post_exists(issue_number)})


@app.route("/create-blog-post", methods=["POST"])
def create_blog_post_route():
    data = request.get_json()
    issue_number = data.get("issue_number") if data else None
    publication_date = data.get("date") if data else None
    if not issue_number:
        return jsonify({"success": False, "error": "No issue number"}), 400
    highlights = data.get("highlights") if data else None
    overwrite = data.get("overwrite", False) if data else False
    result = create_blog_post(issue_number, publication_date, highlights=highlights, overwrite=overwrite)
    return jsonify(result)


@app.route("/create-blog-post/summarize", methods=["POST"])
def summarize_blog_posts_route():
    data = request.get_json()
    posts = data.get("posts", []) if data else []
    summaries = {}
    for post in posts:
        link = post.get("link", "")
        if link:
            summaries[link] = summarize_blog_post(link)
    return jsonify({"summaries": summaries})


@app.route("/bwe-to-post/delete", methods=["POST"])
def delete_bwe_to_post_entry():
    name = request.form.get("name", "").strip()
    url = request.form.get("url", "").strip()
    if name and url:
        delete_bwe_to_post(name, url)
    return redirect(url_for("compose"))


@app.route("/bwe-posted/delete", methods=["POST"])
def delete_bwe_posted_entry():
    name = request.form.get("name", "").strip()
    url = request.form.get("url", "").strip()
    if name and url:
        delete_bwe_posted(name, url)
    return redirect(url_for("compose"))


@app.route("/")
def home():
    issue_counts = get_latest_issue_counts()
    sveltiacms_prefill = None
    if request.args.get("sveltiacms") == "1":
        try:
            with open(_get_path("SVELTIACMS_SITES_PATH"), "r") as f:
                queue = json.load(f)
            for entry in queue:
                if not entry.get("skip"):
                    sveltiacms_prefill = entry
                    break
        except (FileNotFoundError, json.JSONDecodeError):
            pass
    stash_count = 0
    try:
        with open(_get_path("STASH_PATH"), "r") as f:
            stash_count = len(json.load(f))
    except (FileNotFoundError, json.JSONDecodeError):
        pass
    return render_template("editor.html", issue_counts=issue_counts, sveltiacms_prefill=sveltiacms_prefill, stash_count=stash_count)


@app.route("/editor/stash", methods=["POST"])
def editor_stash():
    """Stash an entry (title + link + type + optional date) for later processing."""
    payload = request.get_json()
    if not payload:
        return jsonify({"error": "No data provided"}), 400
    title = (payload.get("title") or "").strip()
    link = (payload.get("link") or "").strip()
    entry_type = (payload.get("type") or "").strip()
    date = (payload.get("date") or "").strip()
    if not title or not link or not entry_type:
        return jsonify({"error": "Title, link, and type are required"}), 400

    stash_path = _get_path("STASH_PATH")
    try:
        with open(stash_path, "r") as f:
            stash = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        stash = []

    entry = {"title": title, "link": link, "type": entry_type}
    if date:
        entry["date"] = date
    stash.append(entry)
    with open(stash_path, "w") as f:
        json.dump(stash, f, indent=2)

    return jsonify({"success": True, "count": len(stash)})


@app.route("/editor/stash/next")
def editor_stash_next():
    """Return the first stashed entry (FIFO)."""
    stash_path = _get_path("STASH_PATH")
    try:
        with open(stash_path, "r") as f:
            stash = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        stash = []

    if not stash:
        return jsonify({"entry": None, "count": 0})
    return jsonify({"entry": stash[0], "count": len(stash)})


@app.route("/editor/stash/remove", methods=["POST"])
def editor_stash_remove():
    """Remove a stashed entry by link."""
    payload = request.get_json()
    link = (payload.get("link") or "").strip() if payload else ""
    if not link:
        return jsonify({"error": "Link is required"}), 400

    stash_path = _get_path("STASH_PATH")
    try:
        with open(stash_path, "r") as f:
            stash = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        stash = []

    stash = [e for e in stash if e.get("link") != link]
    with open(stash_path, "w") as f:
        json.dump(stash, f, indent=2)

    return jsonify({"success": True, "count": len(stash)})


@app.route("/editor/check-url", methods=["POST"])
def editor_check_url():
    url = request.json.get("url", "").strip()
    if not url:
        return jsonify({"error": "No URL provided"}), 400

    # Normalize: lowercase, strip trailing slashes, ensure protocol, strip www.
    normalized = url.lower().rstrip("/")
    if not normalized.startswith(("http://", "https://")):
        normalized = "https://" + normalized
    normalized = re.sub(r"^(https?://)www\.", r"\1", normalized)

    results = []

    # Check bundledb.json
    try:
        with open(_get_path("BUNDLEDB_PATH"), "r") as f:
            bundledb = json.load(f)
        for entry in bundledb:
            entry_link = (entry.get("Link") or "").strip().lower().rstrip("/")
            if not entry_link.startswith(("http://", "https://")):
                entry_link = "https://" + entry_link
            entry_link = re.sub(r"^(https?://)www\.", r"\1", entry_link)
            if entry_link == normalized:
                results.append({
                    "source": "bundledb.json",
                    "type": entry.get("Type", ""),
                    "title": entry.get("Title", ""),
                    "link": entry.get("Link", ""),
                })
    except Exception:
        pass

    # Check showcase-data.json
    try:
        with open(_get_path("SHOWCASE_PATH"), "r") as f:
            showcase = json.load(f)
        for entry in showcase:
            entry_link = (entry.get("link") or "").strip().lower().rstrip("/")
            if not entry_link.startswith(("http://", "https://")):
                entry_link = "https://" + entry_link
            entry_link = re.sub(r"^(https?://)www\.", r"\1", entry_link)
            if entry_link == normalized:
                results.append({
                    "source": "showcase-data.json",
                    "title": entry.get("title", ""),
                    "link": entry.get("link", ""),
                })
    except Exception:
        pass

    return jsonify({"url": url, "found": results})


@app.route("/editor/data")
def editor_data():
    with open(_get_path("BUNDLEDB_PATH"), "r") as f:
        data = json.load(f)

    # Load showcase data
    try:
        with open(_get_path("SHOWCASE_PATH"), "r") as f:
            showcase_list = json.load(f)
    except Exception:
        showcase_list = []

    # Build normalized link set from bundledb for matching
    def _normalize_link(url):
        s = (url or "").strip().lower().rstrip("/")
        if s and not s.startswith(("http://", "https://")):
            s = "https://" + s
        s = re.sub(r"^(https?://)www\.", r"\1", s)
        return s

    bundledb_links = set()
    for item in data:
        link = _normalize_link(item.get("Link", ""))
        if link:
            bundledb_links.add(link)

    # Tag bundledb entries with _origin and merge showcase fields for sites
    showcase_by_link = {_normalize_link(e.get("link", "")): e for e in showcase_list if e.get("link")}
    for item in data:
        if item.get("Type") == "site" and item.get("Link"):
            sc = showcase_by_link.get(_normalize_link(item["Link"]))
            if sc:
                item["screenshotpath"] = sc.get("screenshotpath", "")
                item["leaderboardLink"] = sc.get("leaderboardLink", "")
                item["_origin"] = "both"
            else:
                item["_origin"] = "bundledb"
        else:
            item["_origin"] = "bundledb"

    # Build showcase_only array: entries in showcase not in bundledb
    showcase_only = []
    for i, sc in enumerate(showcase_list):
        sc_link = _normalize_link(sc.get("link", ""))
        if sc_link and sc_link not in bundledb_links:
            entry = {
                "Title": sc.get("title", ""),
                "Link": sc.get("link", ""),
                "Date": sc.get("date", ""),
                "formattedDate": sc.get("formattedDate", ""),
                "description": sc.get("description", ""),
                "favicon": sc.get("favicon", ""),
                "screenshotpath": sc.get("screenshotpath", ""),
                "leaderboardLink": sc.get("leaderboardLink", ""),
                "Type": "site",
                "_origin": "showcase",
                "_showcaseIndex": i,
            }
            if sc.get("Skip"):
                entry["Skip"] = True
            showcase_only.append(entry)

    # Load showcase review results for flagged/error badges
    review_flags = {}
    try:
        review_path = os.path.join(_BASE_DIR, "showcase-review-results.json")
        with open(review_path, "r") as f:
            review_data = json.load(f)
        for url, result in review_data.get("reviewed", {}).items():
            if result.get("flagged"):
                review_flags[url] = "flagged"
            elif "error" in result:
                review_flags[url] = "error"
    except Exception:
        pass

    # Scan blog directories for published issue numbers
    published_issues = []
    blog_base = "/Users/Bob/Dropbox/Docs/Sites/11tybundle/11tybundle.dev/content/blog"
    try:
        for year_dir in os.listdir(blog_base):
            year_path = os.path.join(blog_base, year_dir)
            if os.path.isdir(year_path):
                for fname in os.listdir(year_path):
                    m = re.match(r"11ty-bundle-(\d+)\.md$", fname)
                    if m:
                        published_issues.append(int(m.group(1)))
    except Exception:
        pass

    return jsonify({"bundledb": data, "showcase_only": showcase_only, "showcase": showcase_list, "review_flags": review_flags, "published_issues": published_issues})


@app.route("/editor/save", methods=["POST"])
def editor_save():
    payload = request.get_json()
    if not payload:
        return jsonify({"success": False, "error": "No data provided"}), 400

    item = payload.get("item")
    is_create = payload.get("create", False)
    backup_created = payload.get("backup_created", False)
    showcase_only = payload.get("showcase_only", False)

    if item is None:
        return jsonify({"success": False, "error": "Missing item"}), 400

    # Create backup if this is the first save in the session
    if not backup_created:
        _create_backup_with_pruning(_get_path("BUNDLEDB_PATH"), _get_path("BUNDLEDB_BACKUP_DIR"), "bundledb")
        _create_backup_with_pruning(_get_path("SHOWCASE_PATH"), _get_path("SHOWCASE_BACKUP_DIR"), "showcase-data")

    result = {"success": True, "backup_created": True, "propagated": 0}

    # Showcase-only save: update showcase-data.json directly
    if showcase_only:
        link = payload.get("link")
        if not link:
            return jsonify({"success": False, "error": "Missing link"}), 400
        with open(_get_path("SHOWCASE_PATH"), "r") as f:
            showcase_data = json.load(f)
        sc_entry = next((e for e in showcase_data if e.get("link") == link), None)
        if sc_entry is None:
            return jsonify({"success": False, "error": f"Showcase entry not found for link: {link}"}), 404
        # Convert PascalCase back to lowercase for showcase-data.json
        sc_entry["title"] = item.get("Title", "")
        sc_entry["link"] = item.get("Link", "")
        sc_entry["date"] = item.get("Date", "")[:10] if item.get("Date") else ""
        sc_entry["formattedDate"] = item.get("formattedDate", "")
        sc_entry["description"] = item.get("description", "")
        sc_entry["favicon"] = item.get("favicon", "")
        sc_entry["screenshotpath"] = item.get("screenshotpath", "")
        sc_entry["ogImagePath"] = derive_og_image_path(sc_entry["screenshotpath"])
        if item.get("leaderboardLink"):
            sc_entry["leaderboardLink"] = item["leaderboardLink"]
        else:
            sc_entry.pop("leaderboardLink", None)
        if item.get("Skip"):
            sc_entry["Skip"] = True
        else:
            sc_entry.pop("Skip", None)
        with open(_get_path("SHOWCASE_PATH"), "w") as f:
            json.dump(showcase_data, f, indent=2)
        return jsonify(result)

    with open(_get_path("BUNDLEDB_PATH"), "r") as f:
        data = json.load(f)

    if is_create:
        # For site type: add to BWE list and showcase-data.json
        if item.get("Type") == "site":
            title = item.get("Title", "")
            link = item.get("Link", "")
            screenshotpath = item.pop("screenshotpath", "")
            leaderboard_link = item.pop("leaderboardLink", "")

            if title and link:
                try:
                    add_bwe_to_post(title, link)
                    result["bwe_added"] = True
                except Exception:
                    pass

                try:
                    showcase_entry = {
                        "title": title,
                        "description": item.get("description", ""),
                        "link": link,
                        "date": item.get("Date", "")[:10],
                        "formattedDate": item.get("formattedDate", ""),
                        "favicon": item.get("favicon", ""),
                        "screenshotpath": screenshotpath,
                        "ogImagePath": derive_og_image_path(screenshotpath),
                    }
                    if leaderboard_link:
                        showcase_entry["leaderboardLink"] = leaderboard_link
                    with open(_get_path("SHOWCASE_PATH"), "r") as f:
                        showcase_data = json.load(f)
                    showcase_data.insert(0, showcase_entry)
                    with open(_get_path("SHOWCASE_PATH"), "w") as f:
                        json.dump(showcase_data, f, indent=2)
                    result["showcase_added"] = True
                except Exception:
                    pass

        data.append(item)
        result["new_index"] = len(data) - 1

        # Remove site from SveltiaCMS queue if it was pre-filled from there
        sveltiacms_link = payload.get("sveltiacms_link")
        if sveltiacms_link:
            try:
                queue_path = _get_path("SVELTIACMS_SITES_PATH")
                with open(queue_path, "r") as f:
                    queue = json.load(f)
                normalized = sveltiacms_link.lower().rstrip("/")
                queue = [s for s in queue if s.get("url", "").lower().rstrip("/") != normalized]
                with open(queue_path, "w") as f:
                    json.dump(queue, f, indent=2)
                result["sveltiacms_removed"] = True
            except (FileNotFoundError, json.JSONDecodeError):
                pass
    else:
        link = payload.get("link")
        if not link:
            return jsonify({"success": False, "error": "Missing link"}), 400
        index = next((i for i, e in enumerate(data) if e.get("Link") == link), None)
        if index is None:
            return jsonify({"success": False, "error": f"Entry not found for link: {link}"}), 404

        # For site edits: strip screenshotpath/leaderboardLink from bundledb, sync to showcase-data.json
        if item.get("Type") == "site":
            screenshotpath = item.pop("screenshotpath", "")
            leaderboard_link = item.pop("leaderboardLink", "")
            link = item.get("Link", "")
            if link:
                try:
                    with open(_get_path("SHOWCASE_PATH"), "r") as f:
                        showcase_data = json.load(f)
                    for sc_entry in showcase_data:
                        if sc_entry.get("link") == link:
                            for key in ("title", "description", "favicon"):
                                bundledb_key = "Title" if key == "title" else key
                                sc_entry[key] = item.get(bundledb_key, "")
                            sc_entry["screenshotpath"] = screenshotpath
                            sc_entry["ogImagePath"] = derive_og_image_path(screenshotpath)
                            if leaderboard_link:
                                sc_entry["leaderboardLink"] = leaderboard_link
                            else:
                                sc_entry.pop("leaderboardLink", None)
                            sc_entry["date"] = item.get("Date", "")[:10]
                            sc_entry["formattedDate"] = item.get("formattedDate", "")
                            if item.get("Skip"):
                                sc_entry["Skip"] = True
                            else:
                                sc_entry.pop("Skip", None)
                            break
                    with open(_get_path("SHOWCASE_PATH"), "w") as f:
                        json.dump(showcase_data, f, indent=2)
                    result["showcase_updated"] = True
                except Exception:
                    pass

        data[index] = item

        # Handle author-level field propagation
        propagate = payload.get("propagate", [])
        propagated = 0
        for entry in propagate:
            p_link = entry.get("link")
            p_field = entry.get("field", "")
            p_value = entry.get("value", "")
            p_index = next((i for i, e in enumerate(data) if e.get("Link") == p_link), None) if p_link else None
            if p_index is None:
                continue
            if p_field.startswith("socialLinks."):
                subkey = p_field.split(".", 1)[1]
                if "socialLinks" not in data[p_index]:
                    data[p_index]["socialLinks"] = {}
                data[p_index]["socialLinks"][subkey] = p_value
            else:
                data[p_index][p_field] = p_value
            propagated += 1
        result["propagated"] = propagated

    with open(_get_path("BUNDLEDB_PATH"), "w") as f:
        json.dump(data, f, indent=2)

    return jsonify(result)


def _resolve_delete_plan(link, showcase_only=False):
    """Describe what deleting *link* will touch, without touching anything.

    Mirrors ``editor_delete``'s matching exactly, so the confirmation dialog
    cannot promise something the delete won't do. Each target carries a
    ``status``: ``delete`` (will be removed), ``none`` (nothing there to
    remove), or ``n/a`` (this target is not in play for this kind of entry).
    """
    plan = {
        "link": link,
        "bundledb": {"status": "n/a"},
        "showcase": {"status": "n/a"},
        "showcase_output": {"status": "n/a"},
    }

    bundledb_item = None
    if not showcase_only:
        with open(_get_path("BUNDLEDB_PATH"), "r") as f:
            data = json.load(f)
        bundledb_item = next((e for e in data if e.get("Link") == link), None)
        if bundledb_item is None:
            plan["bundledb"] = {"status": "none"}
        else:
            issue = bundledb_item.get("Issue")
            if isinstance(issue, str) and not issue.strip():
                issue = None
            plan["bundledb"] = {
                "status": "delete",
                "title": bundledb_item.get("Title"),
                "type": bundledb_item.get("Type"),
                "issue": issue,
                "link": bundledb_item.get("Link"),
            }

    # showcase-data.json and the build output are only in play for site entries
    is_site = showcase_only or (
        bundledb_item is not None and bundledb_item.get("Type") == "site"
    )
    if is_site:
        try:
            with open(_get_path("SHOWCASE_PATH"), "r") as f:
                showcase_data = json.load(f)
        except Exception:
            showcase_data = []
        entry = next((e for e in showcase_data if e.get("link") == link), None)
        if entry is None:
            plan["showcase"] = {"status": "none"}
        else:
            plan["showcase"] = {
                "status": "delete",
                "title": entry.get("title"),
                "link": entry.get("link"),
            }

        target = showcase_output_path(link)
        if target is None:
            plan["showcase_output"] = {"status": "none", "slug": None, "path": None}
        else:
            plan["showcase_output"] = {
                "status": "delete" if target.is_dir() else "none",
                "slug": target.name,
                "path": str(target),
            }

    plan["assets"] = _plan_entry_assets(link, showcase_only)
    return plan


def _plan_entry_assets(link, showcase_only):
    """The entry's image files: which will be deleted, which are shared. Read-only."""
    try:
        return entry_assets.plan_asset_deletion(
            link, showcase_only, _get_path("BUNDLEDB_PATH"), _get_path("SHOWCASE_PATH"),
            dirs=_get_path("ENTRY_ASSET_DIRS"),
        )
    except (OSError, json.JSONDecodeError):
        return []


@app.route("/editor/delete-preview", methods=["POST"])
def editor_delete_preview():
    """What would `/editor/delete` remove? Read-only; nothing is modified."""
    payload = request.get_json() or {}
    link = payload.get("link")
    showcase_only = payload.get("showcase_only", False)

    if not link:
        return jsonify({"success": False, "error": "Missing link"}), 400

    plan = _resolve_delete_plan(link, showcase_only)

    # Match editor_delete's not-found rules: showcase-only deletes key off
    # showcase-data.json, everything else off bundledb.json
    missing = (
        plan["showcase"]["status"] != "delete" if showcase_only
        else plan["bundledb"]["status"] != "delete"
    )
    if missing:
        return jsonify({"success": False,
                        "error": f"Entry not found for link: {link}"}), 404

    plan["success"] = True
    return jsonify(plan)


@app.route("/editor/delete", methods=["POST"])
def editor_delete():
    payload = request.get_json()
    link = payload.get("link") if payload else None
    backup_created = payload.get("backup_created", False) if payload else False
    showcase_only = payload.get("showcase_only", False) if payload else False

    if not link:
        return jsonify({"success": False, "error": "Missing link"}), 400

    # Create backup if this is the first modification in the session
    if not backup_created:
        _create_backup_with_pruning(_get_path("BUNDLEDB_PATH"), _get_path("BUNDLEDB_BACKUP_DIR"), "bundledb")
        _create_backup_with_pruning(_get_path("SHOWCASE_PATH"), _get_path("SHOWCASE_BACKUP_DIR"), "showcase-data")

    # Work out the entry's image files while it is still in the data; they are
    # deleted only after the data files have been written.
    asset_plan = _plan_entry_assets(link, showcase_only)

    # Showcase-only delete: remove from showcase-data.json only
    if showcase_only:
        with open(_get_path("SHOWCASE_PATH"), "r") as f:
            showcase_data = json.load(f)
        original_len = len(showcase_data)
        showcase_data = [e for e in showcase_data if e.get("link") != link]
        if len(showcase_data) == original_len:
            return jsonify({"success": False, "error": f"Showcase entry not found for link: {link}"}), 404
        with open(_get_path("SHOWCASE_PATH"), "w") as f:
            json.dump(showcase_data, f, indent=2)
        return jsonify({
            "success": True,
            "backup_created": True,
            "showcase_output": delete_showcase_output(link),
            "assets": entry_assets.delete_asset_files(asset_plan),
        })

    with open(_get_path("BUNDLEDB_PATH"), "r") as f:
        data = json.load(f)

    index = next((i for i, e in enumerate(data) if e.get("Link") == link), None)
    if index is None:
        return jsonify({"success": False, "error": f"Entry not found for link: {link}"}), 404

    item = data[index]

    # For sites, also remove from showcase-data.json and drop the generated
    # Showcase page from the build output (Eleventy never prunes _site)
    showcase_output_result = None
    if item.get("Type") == "site" and item.get("Link"):
        try:
            with open(_get_path("SHOWCASE_PATH"), "r") as f:
                showcase_data = json.load(f)
            showcase_data = [e for e in showcase_data if e.get("link") != item["Link"]]
            with open(_get_path("SHOWCASE_PATH"), "w") as f:
                json.dump(showcase_data, f, indent=2)
        except Exception:
            pass
        showcase_output_result = delete_showcase_output(item["Link"])

    del data[index]

    with open(_get_path("BUNDLEDB_PATH"), "w") as f:
        json.dump(data, f, indent=2)

    return jsonify({
        "success": True,
        "backup_created": True,
        "showcase_output": showcase_output_result,
        "assets": entry_assets.delete_asset_files(asset_plan),
    })


@app.route("/editor/delete-test-entries", methods=["POST"])
def editor_delete_test_entries():
    payload = request.get_json() or {}
    backup_created = payload.get("backup_created", False)
    marker = "bobdemo99"

    with open(_get_path("BUNDLEDB_PATH"), "r") as f:
        data = json.load(f)

    test_entries = [e for e in data if marker in (e.get("Title") or "").lower()]
    if not test_entries:
        return jsonify({"success": True, "backup_created": backup_created, "deleted": 0})

    # Create backup if first modification in session
    if not backup_created:
        _create_backup_with_pruning(_get_path("BUNDLEDB_PATH"), _get_path("BUNDLEDB_BACKUP_DIR"), "bundledb")
        _create_backup_with_pruning(_get_path("SHOWCASE_PATH"), _get_path("SHOWCASE_BACKUP_DIR"), "showcase-data")

    # Collect links of test site entries for showcase-data cleanup
    test_site_links = {
        e["Link"] for e in test_entries
        if e.get("Type") == "site" and e.get("Link")
    }

    # Remove test entries from bundledb
    remaining = [e for e in data if marker not in (e.get("Title") or "").lower()]
    with open(_get_path("BUNDLEDB_PATH"), "w") as f:
        json.dump(remaining, f, indent=2)

    # Remove matching entries from showcase-data
    if test_site_links:
        try:
            with open(_get_path("SHOWCASE_PATH"), "r") as f:
                showcase_data = json.load(f)
            showcase_data = [
                e for e in showcase_data
                if e.get("link") not in test_site_links
                and marker not in (e.get("title") or "").lower()
            ]
            with open(_get_path("SHOWCASE_PATH"), "w") as f:
                json.dump(showcase_data, f, indent=2)
        except Exception:
            pass

    return jsonify({
        "success": True,
        "backup_created": True,
        "deleted": len(test_entries)
    })


@app.route("/editor/favicon", methods=["POST"])
def editor_favicon():
    data = request.get_json()
    url = data.get("url", "").strip() if data else ""
    if not url:
        return jsonify({"success": False, "error": "No URL provided"}), 400

    from services.favicon import fetch_favicon
    result = fetch_favicon(url)
    if result:
        return jsonify({"success": True, "favicon": result})
    return jsonify({"success": False, "error": "Could not fetch favicon"})


@app.route("/editor/author-info", methods=["POST"])
def editor_author_info():
    """Fetch author site description, social links, favicon, and RSS link."""
    data = request.get_json()
    url = data.get("url", "").strip() if data else ""
    if not url:
        return jsonify({"success": False, "error": "No URL provided"}), 400

    from services.description import extract_description
    from services.social_links import extract_social_links
    from services.favicon import fetch_favicon
    from services.rss_link import extract_rss_link

    result = {"success": True}
    result["description"] = extract_description(url) or ""
    result["socialLinks"] = extract_social_links(url) or {}
    result["favicon"] = fetch_favicon(url) or ""
    result["rssLink"] = extract_rss_link(url) or ""
    return jsonify(result)


@app.route("/editor/description", methods=["POST"])
def editor_description():
    data = request.get_json()
    url = data.get("url", "").strip() if data else ""
    if not url:
        return jsonify({"success": False, "error": "No URL provided"}), 400

    from services.description import extract_description
    description = extract_description(url)
    if description:
        return jsonify({"success": True, "description": description})
    return jsonify({"success": False, "error": "Could not extract description"})


@app.route("/editor/content-review", methods=["POST"])
def editor_content_review():
    data = request.get_json()
    url = data.get("url", "").strip() if data else ""
    title = data.get("title", "").strip() if data else ""
    if not url:
        return jsonify({"success": False, "error": "No URL provided"}), 400

    from services.content_review import review_content
    result = review_content(url)

    # Add to allowlist if cleared (not flagged, no error)
    if not result.get("flagged") and not result.get("error"):
        from services.showcase_review import load_allowlist, save_allowlist
        allowlist = load_allowlist()
        allowlist[url] = {"cleared": date.today().isoformat(), "title": title or url}
        save_allowlist(allowlist)

    return jsonify({"success": True, **result})


@app.route("/editor/leaderboard", methods=["POST"])
def editor_leaderboard():
    data = request.get_json()
    url = data.get("url", "").strip() if data else ""
    if not url:
        return jsonify({"success": False, "error": "No URL provided"}), 400

    from services.leaderboard import check_leaderboard_link
    result = check_leaderboard_link(url)
    return jsonify({"success": True, "leaderboard_link": result})


@app.route("/editor/screenshot", methods=["POST"])
def editor_screenshot():
    data = request.get_json()
    url = data.get("url", "").strip() if data else ""
    if not url:
        return jsonify({"success": False, "error": "No URL provided"}), 400

    try:
        result = subprocess.run(
            ["node", SCREENSHOT_SCRIPT, url],
            capture_output=True,
            text=True,
            timeout=60,
        )
        output = json.loads(result.stdout.strip())
        return jsonify(output)
    except subprocess.TimeoutExpired:
        return jsonify({"success": False, "error": "Screenshot timed out"})
    except (json.JSONDecodeError, Exception) as e:
        return jsonify({"success": False, "error": str(e)})


@app.route("/editor/end-session", methods=["POST"])
def editor_end_session():
    """Run post-processing scripts to regenerate derived data files."""
    from concurrent.futures import ThreadPoolExecutor

    bundledb_path = _get_path("BUNDLEDB_PATH")
    showcase_path = _get_path("SHOWCASE_PATH")
    bundledb_dir = _get_path("BUNDLEDB_DIR")

    def run_issue_records():
        try:
            output_path = os.path.join(bundledb_dir, "issuerecords.json")
            records = generate_issue_records(bundledb_path, output_path)
            return {"success": True, "stdout": f"Wrote {len(records)} issue records to {output_path}", "stderr": ""}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def run_latest_data():
        try:
            bundledb_out = os.path.join(bundledb_dir, "bundledb-latest-issue.json")
            showcase_out = os.path.join(bundledb_dir, "showcase-data-latest-issue.json")
            result = generate_latest_data(bundledb_path, showcase_path, bundledb_out, showcase_out,
                                          from_issue=get_last_published_issue() or None)
            issues_label = ", #".join(str(i) for i in result["issues"])
            return {"success": True, "stdout": f"Latest issue #{issues_label}: {result['bundledb_count']} bundle entries, {result['showcase_count']} showcase entries", "stderr": ""}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def run_insights():
        try:
            result = generate_insights(
                bundledb_path=bundledb_path,
                showcase_path=showcase_path,
                exclusions_path=os.path.join(_BASE_DIR, "data", "insights-exclusions.json"),
                insights_output_path=os.path.join(bundledb_dir, "insightsdata.json"),
                csv_entry_output_path=os.path.join(ELEVENTY_PROJECT_DIR, "content", "_data", "charts", "entry-growth.csv"),
                csv_author_output_path=os.path.join(ELEVENTY_PROJECT_DIR, "content", "_data", "charts", "author-growth.csv"),
            )
            return {"success": True, "stdout": f"Insights: {result['totalEntries']} entries, {result['blogPosts']} posts, {result['sites']} sites, {result['releases']} releases, {result['totalAuthors']} authors", "stderr": ""}
        except Exception as e:
            return {"success": False, "error": str(e)}

    with ThreadPoolExecutor(max_workers=3) as executor:
        f_issue = executor.submit(run_issue_records)
        f_insights = executor.submit(run_insights)
        f_latest = executor.submit(run_latest_data)

    return jsonify({
        "success": True,
        "genissuerecords": f_issue.result(),
        "generate_insights": f_insights.result(),
        "generate_latest_data": f_latest.result(),
    })


@app.route("/editor/prebuild-sync", methods=["POST"])
def editor_prebuild_sync():
    """Run git sync and file check before build."""
    from services.prebuild_sync import sync_bundledb_repo, check_and_copy_assets

    # Step 1: Git sync
    git_result = sync_bundledb_repo()
    if not git_result["success"]:
        return jsonify({"success": False, "error": git_result["message"], "stage": "git"})

    # Step 2: File check/copy
    file_result = check_and_copy_assets(from_issue=get_last_published_issue() or None)
    if not file_result["success"]:
        return jsonify({"success": False, "error": file_result["message"], "stage": "files"})

    return jsonify({
        "success": True,
        "git_message": git_result["message"],
        "files_copied": file_result.get("copied", []),
        "files_refreshed": file_result.get("refreshed", []),
        "files_warnings": file_result.get("warnings", []),
        "files_message": file_result["message"],
    })


ELEVENTY_PROJECT_DIR = "/Users/Bob/Dropbox/Docs/Sites/11tybundle/11tybundle.dev"


def _npm_env():
    """Return an environment whose PATH puts nvm's default Node first.

    The app doesn't inherit nvm's shell setup, so plain `npm` would otherwise
    resolve to the older system Node in /usr/local/bin. Resolved per call so a
    new `nvm alias default` takes effect without restarting the app.
    """
    env = os.environ.copy()
    versions_dir = os.path.expanduser("~/.nvm/versions/node")
    try:
        installed = [d for d in os.listdir(versions_dir) if d.startswith("v")]
    except OSError:
        return env
    if not installed:
        return env

    def version_key(name):
        return tuple(int(p) if p.isdigit() else 0 for p in name[1:].split("."))

    try:
        with open(os.path.expanduser("~/.nvm/alias/default")) as f:
            alias = f.read().strip().lstrip("v")
    except OSError:
        alias = ""
    matches = [d for d in installed if d[1:] == alias or d[1:].startswith(alias + ".")] if alias else []
    chosen = max(matches or installed, key=version_key)
    env["PATH"] = os.path.join(versions_dir, chosen, "bin") + os.pathsep + env.get("PATH", "")
    return env

@app.route("/editor/run-latest", methods=["POST"])
def editor_run_latest():
    """Start 'npm run latest' in the 11tybundle.dev project and wait for the server to be ready."""
    import select
    import threading

    try:
        # Kill any existing processes on ports 8080-8083
        for port in (8080, 8081, 8082, 8083):
            try:
                pids = subprocess.check_output(
                    ["lsof", "-ti", f":{port}"], text=True
                ).strip()
                if pids:
                    for pid in pids.split("\n"):
                        subprocess.run(["kill", pid.strip()], check=False)
            except subprocess.CalledProcessError:
                pass  # Nothing listening on this port

        proc = subprocess.Popen(
            ["npm", "run", "latest"],
            cwd=ELEVENTY_PROJECT_DIR,
            env=_npm_env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )

        # Watch stdout for Eleventy's server ready message
        deadline = 30  # seconds
        import time
        start = time.time()
        while time.time() - start < deadline:
            line = proc.stdout.readline()
            if not line:
                if proc.poll() is not None:
                    return jsonify({"success": False, "error": "Process exited unexpectedly"})
                continue
            if "Server at" in line:
                # Server is ready — drain stdout in a background thread to prevent blocking
                def drain():
                    try:
                        for _ in proc.stdout:
                            pass
                    except Exception:
                        pass
                threading.Thread(target=drain, daemon=True).start()
                return jsonify({"success": True})

        # Timed out waiting for server
        proc.kill()
        return jsonify({"success": False, "error": "Timed out waiting for Eleventy server"})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)})


@app.route("/editor/kill-server", methods=["POST"])
def editor_kill_server():
    """Kill any Eleventy dev server processes on ports 8080-8083."""
    killed = []
    for port in (8080, 8081, 8082, 8083):
        try:
            pids = subprocess.check_output(
                ["lsof", "-ti", f":{port}"], text=True
            ).strip()
            if pids:
                for pid in pids.split("\n"):
                    subprocess.run(["kill", pid.strip()], check=False)
                    killed.append(pid.strip())
        except subprocess.CalledProcessError:
            pass
    return jsonify({"success": True, "killed": killed})


@app.route("/editor/verify-site", methods=["POST"])
def editor_verify_site():
    """Run post-build verification for entries in the latest issue."""
    from services import prebuild_sync, verify_site

    try:
        report, success = verify_site.verify_latest_issue(get_last_published_issue() or None)
        git_result = None
        if success:
            git_result = prebuild_sync.sync_bundledb_repo("New entries saved after local build")
        return jsonify({"success": success, "report": report, "git_result": git_result})
    except Exception as e:
        return jsonify({"success": False, "report": f"Verification error: {e}"})


@app.route("/editor/deploy", methods=["POST"])
def editor_deploy():
    """Run 'npm run deploy' in the 11tybundle.dev project and capture output."""
    from services import prebuild_sync

    try:
        result = subprocess.run(
            ["npm", "run", "deploy"],
            cwd=ELEVENTY_PROJECT_DIR,
            env=_npm_env(),
            capture_output=True,
            text=True,
            timeout=120,
        )
        deploy_output = result.stdout + ("\n" + result.stderr if result.stderr else "")
        deploy_success = result.returncode == 0

        if deploy_success:
            git_result = prebuild_sync.sync_bundledb_repo("New entries saved on deploy")
        else:
            git_result = {"success": False, "message": "Deploy failed, skipping git."}

        return jsonify({
            "success": deploy_success,
            "output": deploy_output,
            "git_result": git_result,
        })
    except subprocess.TimeoutExpired:
        return jsonify({"success": False, "output": "Deploy timed out after 120 seconds."})
    except Exception as e:
        return jsonify({"success": False, "output": str(e)})


@app.route("/editor/screenshot-preview/<filename>")
def editor_screenshot_preview(filename):
    return send_from_directory(SCREENSHOT_DIR, filename)


# ===== Database Management =====

def _compute_db_stats():
    """Compute stats from bundledb.json and showcase-data.json."""
    stats = {"total": 0, "types": {}, "authors": 0, "categories": 0, "showcase_total": 0}
    try:
        with open(_get_path("BUNDLEDB_PATH"), "r") as f:
            data = json.load(f)
        stats["total"] = len(data)
        authors = set()
        categories = set()
        for item in data:
            t = item.get("Type", "unknown")
            stats["types"][t] = stats["types"].get(t, 0) + 1
            if item.get("Author"):
                authors.add(item["Author"])
            for cat in item.get("Categories", []):
                categories.add(cat)
        stats["authors"] = len(authors)
        stats["categories"] = len(categories)
    except Exception:
        pass
    try:
        with open(_get_path("SHOWCASE_PATH"), "r") as f:
            showcase = json.load(f)
        stats["showcase_total"] = len(showcase)
    except Exception:
        pass
    return stats


def _compute_backup_info():
    """Count backup files and find oldest date for each backup directory."""
    info = {}
    for key, prefix in [("bundledb", "bundledb"), ("showcase", "showcase-data")]:
        dir_key = "BUNDLEDB_BACKUP_DIR" if key == "bundledb" else "SHOWCASE_BACKUP_DIR"
        backup_dir = _get_path(dir_key)
        try:
            files = sorted(f for f in os.listdir(backup_dir) if f.startswith(prefix) and f.endswith(".json") and "--" in f)
            oldest = ""
            latest = ""
            if files:
                # Parse date from filename: prefix-YYYY-MM-DD--HHMMSS.json
                for fname, target in [(files[0], "oldest"), (files[-1], "latest")]:
                    name = fname.replace(prefix + "-", "").replace(".json", "")
                    parts = name.split("--")
                    if len(parts) == 2:
                        if target == "oldest":
                            oldest = parts[0]
                        else:
                            latest = parts[0]
            info[key] = {"count": len(files), "oldest": oldest, "latest": latest}
        except Exception:
            info[key] = {"count": 0, "oldest": ""}
    return info


def _find_added_entries(git_dir, sha, filename, title_key):
    """Compare a commit with its parent to find newly added entry titles."""
    try:
        current = subprocess.run(
            ["git", "show", f"{sha}:{filename}"],
            cwd=git_dir, capture_output=True, text=True, timeout=10
        )
        parent = subprocess.run(
            ["git", "show", f"{sha}~1:{filename}"],
            cwd=git_dir, capture_output=True, text=True, timeout=10
        )
        if current.returncode != 0:
            return []
        current_data = json.loads(current.stdout)
        current_titles = {item.get(title_key, "") for item in current_data if item.get(title_key)}
        if parent.returncode != 0:
            return sorted(current_titles)
        parent_data = json.loads(parent.stdout)
        parent_titles = {item.get(title_key, "") for item in parent_data if item.get(title_key)}
        return sorted(current_titles - parent_titles)
    except Exception:
        return []


def _get_commit_history(filename, title_key, count=10):
    """Get recent git commits for a file with added entry titles."""
    git_dir = BUNDLEDB_DIR
    remote_url = "https://github.com/bobmonsour/11tybundledb"
    try:
        result = subprocess.run(
            ["git", "log", f"--format=%H|%aI|%s", f"-{count}", "--", filename],
            cwd=git_dir, capture_output=True, text=True, timeout=15
        )
        if result.returncode != 0:
            return []
    except Exception:
        return []

    commits = []
    for line in result.stdout.strip().split("\n"):
        if not line:
            continue
        parts = line.split("|", 2)
        if len(parts) < 3:
            continue
        sha, date_str, subject = parts
        added = _find_added_entries(git_dir, sha, filename, title_key)
        commits.append({
            "sha": sha[:7],
            "url": f"{remote_url}/commit/{sha}",
            "date": date_str[:10],
            "subject": subject,
            "added": added,
        })
    return commits


@app.route("/db-mgmt")
def db_mgmt():
    stats = _compute_db_stats()
    backup_info = _compute_backup_info()
    sveltiacms_count = 0
    try:
        with open(_get_path("SVELTIACMS_SITES_PATH"), "r") as f:
            sveltiacms_count = sum(1 for s in json.load(f) if not s.get("skip"))
    except (FileNotFoundError, json.JSONDecodeError):
        pass
    return render_template(
        "db_mgmt.html", stats=stats, backup_info=backup_info,
        sveltiacms_count=sveltiacms_count,
        link_results_exist=os.path.exists(_get_path("LINK_RESULTS_PATH")),
        link_check=_link_check_snapshot(),
    )


@app.route("/db-mgmt/commits")
def db_mgmt_commits():
    bundledb_commits = _get_commit_history("bundledb.json", "Title", count=5)
    showcase_commits = _get_commit_history("showcase-data.json", "title", count=5)
    return jsonify({"bundledb": bundledb_commits, "showcase": showcase_commits})


@app.route("/db-mgmt/sveltiacms-check", methods=["POST"])
def db_mgmt_sveltiacms_check():
    """Fetch SveltiaCMS showcase, filter for Eleventy sites not already in bundledb or showcase."""
    import requests as req

    try:
        # Step 1: Fetch the showcase page. The site is built with Astro: the
        # HTML only server-renders the first batch of cards ("Load More" adds
        # the rest client-side), so the full dataset has to come from the
        # ShowcaseList client script the page loads.
        resp = req.get("https://sveltiacms.app/showcase", timeout=15)
        resp.raise_for_status()
        html = resp.text

        script_match = re.search(r'src="(/_astro/ShowcaseList[^"]*\.js)"', html)
        if not script_match:
            return jsonify({"error": "Could not find the ShowcaseList script in the SveltiaCMS showcase page. The site structure may have changed."}), 502

        # Step 2: Fetch the script and pull out the site array, which is
        # inlined as JSON.parse(`[...]`) -- a JS template literal.
        script_resp = req.get("https://sveltiacms.app" + script_match.group(1), timeout=15)
        script_resp.raise_for_status()
        # Served without a charset, so requests would guess Latin-1 and
        # mangle non-ASCII names (e.g. "på" -> "pÃ¥").
        script_resp.encoding = "utf-8"
        js_text = script_resp.text

        data_match = re.search(r"JSON\.parse\(`(\[(?:[^`\\]|\\.)*)`\)", js_text, re.DOTALL)
        if not data_match:
            return jsonify({"error": "Could not find the site data in the SveltiaCMS ShowcaseList script. The site structure may have changed."}), 502

        # A template literal only needs \\, \` and \$ escaped; undo those to
        # get the JSON text. (JSON's own escapes, e.g. \n, are written as \\n
        # in the literal, so they come out intact.)
        raw_json = re.sub(r"\\([\\`$])", r"\1", data_match.group(1))
        try:
            sites = json.loads(raw_json)
        except json.JSONDecodeError:
            return jsonify({"error": "Could not parse showcase site data JSON."}), 502

        # Step 3: Filter for Eleventy sites
        eleventy_sites = [s for s in sites if s.get("framework") == "eleventy"]

        # Step 4: Build normalized URL set from existing bundledb.json and showcase-data.json
        def _normalize_url(raw):
            """Lowercase, strip trailing slash, normalize to https://, strip www."""
            u = (raw or "").strip().lower().rstrip("/")
            if not u.startswith(("http://", "https://")):
                u = "https://" + u
            u = re.sub(r"^http://", "https://", u)
            u = re.sub(r"^(https://)www\.", r"\1", u)
            return u

        # If either file can't be read, stop: carrying on would offer sites
        # that are already in the Bundle as new.
        existing_urls = set()
        for path_key, field in (("SHOWCASE_PATH", "link"), ("BUNDLEDB_PATH", "Link")):
            path = _get_path(path_key)
            try:
                with open(path, "r") as f:
                    entries = json.load(f)
            except (OSError, json.JSONDecodeError) as e:
                return jsonify({"error": f"Could not read {os.path.basename(path)} to check for duplicates: {e}"}), 500
            for entry in entries:
                url = _normalize_url(entry.get(field))
                if url:
                    existing_urls.add(url)

        # Also filter out sites already in sveltiacms-sites.json queue, and
        # mark queued sites that have since been added to either DB as skipped
        queued_urls = set()
        stale_skipped = 0
        queue_path = _get_path("SVELTIACMS_SITES_PATH")
        queued = []
        try:
            with open(queue_path, "r") as f:
                queued = json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            pass
        for entry in queued:
            url = _normalize_url(entry.get("url"))
            if url:
                queued_urls.add(url)
                if not entry.get("skip") and url in existing_urls:
                    entry["skip"] = True
                    stale_skipped += 1
        if stale_skipped:
            with open(queue_path, "w") as f:
                json.dump(queued, f, indent=2)
        queue_remaining = sum(1 for s in queued if not s.get("skip"))

        # Step 5: Filter out already-known sites
        new_sites = []
        for site in eleventy_sites:
            url = _normalize_url(site.get("url"))
            if url and url not in existing_urls and url not in queued_urls:
                new_sites.append({
                    "name": site.get("name", ""),
                    "url": site.get("url", ""),
                    "description": site.get("description", ""),
                })

        return jsonify({
            "sites": new_sites,
            "stale_skipped": stale_skipped,
            "queue_remaining": queue_remaining,
        })

    except req.RequestException as e:
        return jsonify({"error": f"Network error fetching SveltiaCMS showcase: {e}"}), 502


@app.route("/db-mgmt/sveltiacms-save", methods=["POST"])
def db_mgmt_sveltiacms_save():
    """Save selected sites to the SveltiaCMS queue file."""
    payload = request.get_json()
    if not payload or "sites" not in payload:
        return jsonify({"error": "No sites provided"}), 400

    sites = payload["sites"]
    queue_path = _get_path("SVELTIACMS_SITES_PATH")

    # Merge with existing queue
    existing = []
    try:
        with open(queue_path, "r") as f:
            existing = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        pass

    existing_urls = {s.get("url", "").lower().rstrip("/") for s in existing}
    for site in sites:
        url = site.get("url", "").lower().rstrip("/")
        if url and url not in existing_urls:
            existing.append(site)
            existing_urls.add(url)

    with open(queue_path, "w") as f:
        json.dump(existing, f, indent=2)

    return jsonify({"ok": True, "count": len(existing)})


@app.route("/editor/sveltiacms-skip", methods=["POST"])
def editor_sveltiacms_skip():
    """Mark a SveltiaCMS queued site as skipped."""
    payload = request.get_json()
    if not payload or not payload.get("url"):
        return jsonify({"error": "Missing url"}), 400

    target = payload["url"].lower().replace("://www.", "://").rstrip("/")
    queue_path = _get_path("SVELTIACMS_SITES_PATH")

    try:
        with open(queue_path, "r") as f:
            queue = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        queue = []

    found = False
    for entry in queue:
        normalized = entry.get("url", "").lower().replace("://www.", "://").rstrip("/")
        if normalized == target:
            entry["skip"] = True
            found = True
            break

    if not found:
        queue.append({"url": payload["url"], "skip": True})

    with open(queue_path, "w") as f:
        json.dump(queue, f, indent=2)

    remaining = sum(1 for s in queue if not s.get("skip"))
    return jsonify({"ok": True, "remaining": remaining})


@app.route("/db-mgmt/sveltiacms-next")
def db_mgmt_sveltiacms_next():
    """Get the first queued SveltiaCMS site for editor pre-fill."""
    try:
        with open(_get_path("SVELTIACMS_SITES_PATH"), "r") as f:
            queue = json.load(f)
        for entry in queue:
            if not entry.get("skip"):
                return jsonify(entry)
    except (FileNotFoundError, json.JSONDecodeError):
        pass
    return jsonify({"error": "No queued sites"}), 404


# ===== Showcase link check (background run + report page) =====
#
# One check at a time, run in a background thread. Progress lives in memory
# only; the results file is written once, when the check finishes.

_link_check_lock = threading.Lock()
_link_check_state = {
    "running": False,
    "phase": None,       # "check" or "recheck"
    "done": 0,
    "total": 0,
    "summary": None,     # summarize() output of the last finished run
    "error": None,
    "finished_at": None,
}


def _link_check_snapshot():
    with _link_check_lock:
        return dict(_link_check_state)


def _run_link_check(showcase_path, results_path, report_path):
    def on_progress(phase, done, total):
        with _link_check_lock:
            _link_check_state.update(phase=phase, done=done, total=total)

    summary, error = None, None
    try:
        data = showcase_links.run_check(
            showcase_path, results_path, quiet=True, progress=on_progress,
        )
        summary = data["summary"]
        showcase_links.generate_report(results_path, report_path)
    except Exception as e:  # report any failure to the page instead of dying silently
        error = f"{type(e).__name__}: {e}"
    with _link_check_lock:
        _link_check_state.update(
            running=False, summary=summary, error=error,
            finished_at=datetime.now().isoformat(timespec="seconds"),
        )


@app.route("/db-mgmt/link-check", methods=["POST"])
def db_mgmt_link_check():
    """Start a showcase link check in the background."""
    with _link_check_lock:
        if _link_check_state["running"]:
            return jsonify({"error": "A link check is already running"}), 409
        _link_check_state.update(
            running=True, phase="check", done=0, total=0,
            summary=None, error=None, finished_at=None,
        )
    thread = threading.Thread(
        target=_run_link_check,
        args=(_get_path("SHOWCASE_PATH"), _get_path("LINK_RESULTS_PATH"),
              _get_path("LINK_REPORT_HTML_PATH")),
        daemon=True,
    )
    thread.start()
    return jsonify({"ok": True})


@app.route("/db-mgmt/link-check/status")
def db_mgmt_link_check_status():
    state = _link_check_snapshot()
    state["results_exist"] = os.path.exists(_get_path("LINK_RESULTS_PATH"))
    return jsonify(state)


def _move_to_trash(path, trash_dir):
    """Move *path* into the Trash, adding a time suffix if the name is taken."""
    os.makedirs(trash_dir, exist_ok=True)
    name = os.path.basename(path)
    dest = os.path.join(trash_dir, name)
    if os.path.exists(dest):
        stem, ext = os.path.splitext(name)
        dest = os.path.join(trash_dir, f"{stem} {datetime.now().strftime('%H-%M-%S-%f')}{ext}")
    shutil.move(path, dest)
    return dest


@app.route("/db-mgmt/link-check/reset", methods=["POST"])
def db_mgmt_link_check_reset():
    """Forget all prior link check runs: move the results file and HTML report
    to the Trash, so the next check runs as if it were the first."""
    with _link_check_lock:
        if _link_check_state["running"]:
            return jsonify({"error": "A link check is running; reset after it finishes"}), 409
        trashed = []
        try:
            for key in ("LINK_RESULTS_PATH", "LINK_REPORT_HTML_PATH"):
                path = _get_path(key)
                if os.path.exists(path):
                    _move_to_trash(path, _get_path("TRASH_DIR"))
                    trashed.append(os.path.basename(path))
        except OSError as e:
            return jsonify({"error": f"Could not move to Trash: {e}", "trashed": trashed}), 500
        # The last run's summary describes history that no longer exists.
        _link_check_state.update(phase=None, done=0, total=0, summary=None,
                                 error=None, finished_at=None)
    return jsonify({"ok": True, "trashed": trashed})


@app.route("/db-mgmt/asset-scan")
def db_mgmt_asset_scan():
    """Read-only: image files (favicon/screenshot/og-image) no entry references."""
    try:
        orphans = entry_assets.find_orphans(
            _get_path("BUNDLEDB_PATH"), _get_path("SHOWCASE_PATH"),
            dirs=_get_path("ENTRY_ASSET_DIRS"),
        )
    except (OSError, json.JSONDecodeError) as e:
        return jsonify({"error": f"Could not scan images: {e}"}), 500
    images = [
        {"kind": kind, "filename": name, "paths": [entry_assets.short_path(p) for p in paths]}
        for kind, files in orphans.items() for name, paths in files.items()
    ]
    return jsonify({
        "images": images,
        "total_images": len(images),
        "total_copies": sum(len(i["paths"]) for i in images),
    })


_LINK_REPORT_SECTIONS = [
    ("dead", "Dead", "Failed two or more runs in a row (after an in-run recheck)."),
    ("failing", "Failing (not yet confirmed)",
     "Failed this run, including the recheck. Counted as dead if it fails again next run."),
    ("review", "Offsite Redirects",
     "Works, but lands on a different site: a moved domain, or a parked, for-sale or hijacked one."),
    ("blocked", "Blocked (can't verify)",
     "Answered 403/429 or a bot challenge. Probably alive."),
]
_LINK_REPORT_REMOVABLE = {"dead", "failing", "review", "blocked"}


@app.route("/link-report")
def link_report():
    """In-app showcase link report, read from the link checker's results file."""
    results_path = _get_path("LINK_RESULTS_PATH")
    if not os.path.exists(results_path):
        return render_template("link_report.html", data=None, sections=[], summary=None)
    data = showcase_links.load_results(results_path)

    # Only report sites still in the showcase (they may have been deleted since
    # the run), and mark which ones also live in bundledb so Remove can pick
    # the right kind of delete.
    try:
        with open(_get_path("SHOWCASE_PATH"), "r") as f:
            showcase_urls = {showcase_links._normalize_url(e["link"])
                             for e in json.load(f) if e.get("link")}
    except (OSError, json.JSONDecodeError):
        showcase_urls = None
    try:
        with open(_get_path("BUNDLEDB_PATH"), "r") as f:
            bundledb_links = {e.get("Link") for e in json.load(f)}
    except (OSError, json.JSONDecodeError):
        bundledb_links = set()

    sites = {
        url: {**entry, "generator": showcase_links.effective_generator(entry)}
        for url, entry in data.get("sites", {}).items()
        if showcase_urls is None or url in showcase_urls
    }
    generator_order = {"eleventy": 0, "none": 1, "unknown": 2, "other": 3}
    sections = []
    for status, heading, blurb in _LINK_REPORT_SECTIONS:
        entries = sorted(
            ({**e, "url": u, "in_bundledb": e.get("link") in bundledb_links}
             for u, e in sites.items() if e.get("status") == status),
            key=lambda e: (generator_order.get(e.get("generator"), 2) if status == "review" else 0,
                           e.get("category") or "", (e.get("title") or "").casefold()),
        )
        sections.append({
            "status": status, "heading": heading, "blurb": blurb,
            "removable": status in _LINK_REPORT_REMOVABLE, "entries": entries,
        })
    return render_template(
        "link_report.html", data=data, sections=sections,
        summary=showcase_links.summarize(sites),
    )


def _loose_url(url):
    """Normalize for duplicate checks: lowercase, no scheme, no www., no trailing slash."""
    u = (url or "").strip().lower()
    u = re.sub(r"^https?://", "", u)
    u = re.sub(r"^www\.", "", u)
    return u.rstrip("/")


def _link_update_plan(link):
    """What /link-report/update-link would change for *link*. Read-only.

    Returns (plan, error, status_code). Only offsite redirects whose landing
    page has an Eleventy generator tag can be updated; the new link is the
    landing URL without query string or fragment.
    """
    results_path = _get_path("LINK_RESULTS_PATH")
    if not os.path.exists(results_path):
        return None, "No link check results", 404
    data = showcase_links.load_results(results_path)
    entry = data.get("sites", {}).get(showcase_links._normalize_url(link))
    if not entry or entry.get("category") != showcase_links.REVIEW_CATEGORY or not entry.get("final_url"):
        return None, "Not an offsite redirect in the latest link check", 400
    if showcase_links.effective_generator(entry) != "eleventy":
        return None, "Landing page has no Eleventy generator tag", 400
    new_link = showcase_links.strip_query(entry["final_url"])

    with open(_get_path("SHOWCASE_PATH")) as f:
        showcase = json.load(f)
    with open(_get_path("BUNDLEDB_PATH")) as f:
        bundledb = json.load(f)
    sc = next((e for e in showcase if e.get("link") == link), None)
    if sc is None:
        return None, f"Showcase entry not found for link: {link}", 404
    db = next((e for e in bundledb if e.get("Link") == link and e.get("Type") == "site"), None)

    new_key = _loose_url(new_link)
    clash = next((e.get("title") for e in showcase
                  if e is not sc and _loose_url(e.get("link")) == new_key), None)
    if clash is None:
        clash = next((e.get("Title") for e in bundledb
                      if e is not db and _loose_url(e.get("Link")) == new_key), None)
    if clash is not None:
        return None, f'{new_link} is already in the Bundle as "{clash}"', 409

    old_output = showcase_output_path(link)
    return {
        "link": link,
        "new_link": new_link,
        "title": sc.get("title"),
        "generator_name": entry.get("generator_name"),
        "showcase": True,
        "bundledb": db is not None,
        "old_output": {"slug": old_output.name, "exists": old_output.is_dir()} if old_output else None,
    }, None, 200


@app.route("/link-report/update-link-preview", methods=["POST"])
def link_report_update_link_preview():
    """Read-only: what updating an offsite redirect's link would change."""
    link = (request.get_json() or {}).get("link")
    if not link:
        return jsonify({"success": False, "error": "Missing link"}), 400
    plan, error, code = _link_update_plan(link)
    if error:
        return jsonify({"success": False, "error": error}), code
    return jsonify({"success": True, **plan})


@app.route("/link-report/update-link", methods=["POST"])
def link_report_update_link():
    """Point a moved Eleventy site's entry at its new URL.

    Updates showcase-data.json (and the bundledb site entry, if any), removes
    the stale _site/showcase/<old-slug>/ page, and moves the site's entry in
    the link check results to the new URL as ok. Images are kept.
    """
    payload = request.get_json() or {}
    link = payload.get("link")
    if not link:
        return jsonify({"success": False, "error": "Missing link"}), 400
    plan, error, code = _link_update_plan(link)
    if error:
        return jsonify({"success": False, "error": error}), code
    new_link = plan["new_link"]

    if not payload.get("backup_created", False):
        _create_backup_with_pruning(_get_path("BUNDLEDB_PATH"), _get_path("BUNDLEDB_BACKUP_DIR"), "bundledb")
        _create_backup_with_pruning(_get_path("SHOWCASE_PATH"), _get_path("SHOWCASE_BACKUP_DIR"), "showcase-data")

    with open(_get_path("SHOWCASE_PATH")) as f:
        showcase = json.load(f)
    for e in showcase:
        if e.get("link") == link:
            e["link"] = new_link
    with open(_get_path("SHOWCASE_PATH"), "w") as f:
        json.dump(showcase, f, indent=2)

    if plan["bundledb"]:
        with open(_get_path("BUNDLEDB_PATH")) as f:
            bundledb = json.load(f)
        for e in bundledb:
            if e.get("Link") == link and e.get("Type") == "site":
                e["Link"] = new_link
        with open(_get_path("BUNDLEDB_PATH"), "w") as f:
            json.dump(bundledb, f, indent=2)

    output = delete_showcase_output(link)

    # Results: the site now lives at its new URL and that URL works.
    results_path = _get_path("LINK_RESULTS_PATH")
    data = showcase_links.load_results(results_path)
    entry = data["sites"].pop(showcase_links._normalize_url(link), None) or {}
    entry.update(
        link=new_link, status="ok", category=None, detail=None, final_url=None,
        consecutive_failures=0, first_failed=None, link_updated_from=link,
    )
    data["sites"][showcase_links._normalize_url(new_link)] = entry
    data["summary"] = showcase_links.summarize(data["sites"])
    showcase_links.save_results(data, results_path)

    return jsonify({
        "success": True,
        "backup_created": True,
        "link": link,
        "new_link": new_link,
        "bundledb": plan["bundledb"],
        "showcase_output": output,
    })


@app.route("/link-report/forget", methods=["POST"])
def link_report_forget():
    """Drop a deleted site from the link check results file."""
    payload = request.get_json() or {}
    link = payload.get("link")
    if not link:
        return jsonify({"success": False, "error": "Missing link"}), 400
    results_path = _get_path("LINK_RESULTS_PATH")
    if not os.path.exists(results_path):
        return jsonify({"success": True, "removed": False})
    data = showcase_links.load_results(results_path)
    removed = data.get("sites", {}).pop(showcase_links._normalize_url(link), None) is not None
    if removed:
        data["summary"] = showcase_links.summarize(data["sites"])
        showcase_links.save_results(data, results_path)
    return jsonify({"success": True, "removed": removed})


if __name__ == "__main__":
    os.makedirs(config.UPLOAD_FOLDER, exist_ok=True)
    os.makedirs(os.path.join(_BASE_DIR, "posts"), exist_ok=True)
    os.makedirs(DRAFT_IMAGES_DIR, exist_ok=True)
    app.run(host="127.0.0.1", port=5555, debug=True)
