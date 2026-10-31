import re
from urllib.parse import urlparse

import requests

BASE = "https://www.speedlify.dev/site/"


def speedlify_slug(text):
    """Slugify the way speedlify.dev names its site pages.

    A literal hyphen becomes "--"; any other run of non-alphanumeric
    characters becomes a single "-". E.g. "nicolas-hoizey.com" ->
    "nicolas--hoizey-com", "alprado.com/icons" -> "alprado-com-icons".
    """
    parts = text.lower().split("-")
    parts = [re.sub(r"[^a-z0-9]+", "-", p) for p in parts]
    return "--".join(parts).strip("-")


def _candidates(url):
    parsed = urlparse(url if "://" in url else "https://" + url)
    host = (parsed.hostname or "").lower()
    if not host:
        return []
    path = parsed.path.strip("/")
    bare = host.removeprefix("www.")
    hosts = [host, bare] if host.startswith("www.") else [host, "www." + host]

    slugs = []
    for h in hosts:
        if path:
            slugs.append(speedlify_slug(f"{h}/{path}"))
        slugs.append(speedlify_slug(h))
    return list(dict.fromkeys(slugs))


def check_leaderboard_link(url):
    """Check if a site appears on the Speedlify leaderboard (speedlify.dev).

    Probes https://www.speedlify.dev/site/<slug>/ for the URL with and
    without www (and with its path, if any). Only a direct 200 counts:
    redirects are not followed, because unknown pages on the old
    11ty.dev/speedlify URLs redirect to a group page that returns 200.
    Returns the leaderboard URL string if found, or None.
    """
    try:
        candidates = _candidates(url) if url else []
    except Exception:
        return None

    for slug in candidates:
        probe_url = BASE + slug + "/"
        try:
            resp = requests.head(probe_url, timeout=10, allow_redirects=False)
            if resp.status_code == 200:
                return probe_url
        except Exception:
            continue

    return None
