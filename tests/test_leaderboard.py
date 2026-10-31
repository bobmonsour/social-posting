import responses

from services.leaderboard import check_leaderboard_link, speedlify_slug

BASE = "https://www.speedlify.dev/site/"


def test_slug_dots_to_hyphen():
    assert speedlify_slug("my.site.dev") == "my-site-dev"


def test_slug_hyphen_doubled():
    assert speedlify_slug("nicolas-hoizey.com") == "nicolas--hoizey-com"


def test_slug_punycode():
    assert speedlify_slug("xn--ime-zza.eu") == "xn----ime--zza-eu"


def test_slug_with_path():
    assert speedlify_slug("clhenrick.github.io/color-legend-element") == (
        "clhenrick-github-io-color--legend--element"
    )


@responses.activate
def test_leaderboard_found():
    responses.add(responses.HEAD, BASE + "example-com/", status=200)
    result = check_leaderboard_link("https://example.com")
    assert result == BASE + "example-com/"


@responses.activate
def test_leaderboard_www_kept_first():
    responses.add(responses.HEAD, BASE + "www-simoncox-com/", status=200)
    result = check_leaderboard_link("https://www.simoncox.com/")
    assert result == BASE + "www-simoncox-com/"


@responses.activate
def test_leaderboard_www_variant():
    # Bare domain fails, www variant succeeds
    responses.add(responses.HEAD, BASE + "example-com/", status=404)
    responses.add(responses.HEAD, BASE + "www-example-com/", status=200)
    result = check_leaderboard_link("https://example.com")
    assert result == BASE + "www-example-com/"


@responses.activate
def test_leaderboard_www_stripped_variant():
    responses.add(responses.HEAD, BASE + "www-example-com/", status=404)
    responses.add(responses.HEAD, BASE + "example-com/", status=200)
    result = check_leaderboard_link("https://www.example.com")
    assert result == BASE + "example-com/"


@responses.activate
def test_leaderboard_path_preferred():
    responses.add(responses.HEAD, BASE + "konnorrogers-github-io-downflow/", status=200)
    result = check_leaderboard_link("https://konnorrogers.github.io/downflow/")
    assert result == BASE + "konnorrogers-github-io-downflow/"


@responses.activate
def test_leaderboard_hyphenated_domain():
    responses.add(responses.HEAD, BASE + "nicolas--hoizey-com/", status=200)
    result = check_leaderboard_link("https://nicolas-hoizey.com/")
    assert result == BASE + "nicolas--hoizey-com/"


@responses.activate
def test_leaderboard_redirect_not_counted():
    # A redirect (e.g. to a group page) must not count as found
    for slug in ["example-com/", "www-example-com/"]:
        responses.add(
            responses.HEAD, BASE + slug, status=308,
            headers={"Location": "https://www.speedlify.dev/group/11ty-community/"},
        )
    assert check_leaderboard_link("https://example.com") is None


@responses.activate
def test_leaderboard_not_found():
    responses.add(responses.HEAD, BASE + "nowhere-com/", status=404)
    responses.add(responses.HEAD, BASE + "www-nowhere-com/", status=404)
    assert check_leaderboard_link("https://nowhere.com") is None


def test_leaderboard_empty_url():
    assert check_leaderboard_link("") is None
