import asyncio
import io
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from PIL import Image

from formatters.rewind_formatter import caption, intro_text
from utils.rewind_cards import H, W, CARD_ORDER, _script, render_cards

from test_rewind_service import FakeLookup, listens, make_user, merge
from services.rewind_service import compute_rewind


def build():
    shared = listens("magdalena bay", "secrets", "imaginal disk", 10)
    users = [
        make_user("a", {0: merge(shared, listens("宇多田ヒカル", "first love", "first love", 40)), 2: {"artist": {"tmbg": 6}}}),
        make_user("b", {0: merge(shared, listens("pop", "hit", "big", 30)), 5: {"artist": {"tmbg": 6}}}),
        make_user("c", {1: merge(listens("magdalena bay", "secrets", "imaginal disk", 6), listens("pop", "hit", "big", 8)),
                        8: {"artist": {"tmbg": 7}}}),
    ]
    return asyncio.run(compute_rewind(2026, users, FakeLookup({"宇多田ヒカル": 900})))


def test_render_cards_without_images_uses_placeholders():
    data = build()
    cards = render_cards(data, images={})
    slugs = [c.slug for c in cards]
    # Too few albums for a mega collage; everything else renders in order.
    assert "mega_collage" not in slugs
    assert slugs == [s for s, _ in CARD_ORDER if s in slugs]
    for c in cards:
        im = Image.open(io.BytesIO(c.png))
        assert im.size == (W, H)


def test_script_detection_picks_cjk_fonts():
    assert _script("Magdalena Bay") == "latin"
    assert _script("宇多田ヒカル") == "jp"
    assert _script("아이유") == "kr"


def test_captions_link_pass_it_on_songs():
    data = build()
    text = caption("pass_it_on", data)
    assert "youtube.com/results" in text
    assert "Rewind 2026" in intro_text(data)


def test_url_variants_try_other_sizes_and_extensions():
    from utils.rewind_cards import url_variants

    url = "https://lastfm.freetls.fastly.net/i/u/300x300/abc.jpg"
    assert url_variants(url) == [
        "https://lastfm.freetls.fastly.net/i/u/500x500/abc.jpg",
        url,
        "https://lastfm.freetls.fastly.net/i/u/300x300/abc.png",
        "https://lastfm.freetls.fastly.net/i/u/174s/abc.jpg",
    ]
    assert url_variants("https://cdn.discordapp.com/avatars/1/x.png") == ["https://cdn.discordapp.com/avatars/1/x.png"]


def test_captions_are_only_song_links():
    data = build()
    for slug in ("mega_collage", "whos_in_sync", "taste_web", "mainstream_meter", "patient_zero",
                 "deepest_cut", "time_capsule"):
        assert caption(slug, data) == ""
    if data.anthem:
        assert caption("group_favorites", data).startswith(f"[{data.anthem.artist} - ")
