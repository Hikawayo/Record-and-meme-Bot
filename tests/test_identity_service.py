"""Tests for IdentityService configurable regex normalization, wid merging, and HD avatar selection."""

from __future__ import annotations

import json

from tests.conftest import make_test_png


def test_configurable_regex_normalization_wid_merging_and_hd_avatar(isolated_runtime):
    rt = isolated_runtime
    data_dir = rt.config_mgr.data_dir

    # Preserve leading zeros when stripping single-letter prefix (a00123 -> 00123)
    assert rt.identity.normalize_stem("A00123") == "00123"
    assert rt.identity.normalize_stem("00123") == "00123"
    assert rt.identity.matches_account_rule("a00123") is True
    assert rt.identity.matches_account_rule("random_collection_name") is False

    # Place low-res avatar under meme_avatars/ and high-res avatar under avatars/ with variant prefix
    meme_dir = data_dir / "meme_avatars"
    avatars_dir = data_dir / "avatars"
    (meme_dir / "a00123.meme.png").write_bytes(make_test_png(64, 64, seed=1))
    (meme_dir / "a00123.name.json").write_text(
        json.dumps({"name": "Alice", "wid": "shared_wid_42"}, ensure_ascii=False),
        encoding="utf-8",
    )
    # Also add an alias account sharing the same wid
    (meme_dir / "alias_x.name.json").write_text(
        json.dumps({"name": "Alice Alt", "wid": "shared_wid_42"}, ensure_ascii=False),
        encoding="utf-8",
    )
    hd_avatar = avatars_dir / "00123.png"
    hd_avatar.write_bytes(make_test_png(512, 512, seed=2))

    rt.identity.rebuild_index()

    # Equivalence across stripped prefix, unstripped prefix, and wid-linked alias
    assert rt.identity.are_equivalent("A00123", "00123")
    assert rt.identity.are_equivalent("00123", "alias_x")
    members = rt.identity.get_group_members("alias_x")
    assert "a00123" in members and "00123" in members and "alias_x" in members

    # Must automatically select the 512x512 HD avatar over the 64x64 one
    best = rt.identity.find_best_avatar_path("alias_x")
    assert best is not None
    assert best.resolve() == hd_avatar.resolve()

    # Lanczos resize returns exact requested dimensions
    img = rt.identity.load_avatar_image("A00123", size=128)
    assert img is not None
    assert img.size == (128, 128)


def _make_solid_jpeg(size: int, rgb: tuple[int, int, int]) -> bytes:
    from io import BytesIO
    from PIL import Image

    buf = BytesIO()
    Image.new("RGB", (size, size), rgb).save(buf, format="JPEG", quality=95)
    return buf.getvalue()


def test_remote_live_avatar_candidate_order_zero_byte_fallback_and_local_persist(isolated_runtime, monkeypatch):
    import httpx

    rt = isolated_runtime
    data_dir = rt.config_mgr.data_dir

    # Put a larger old local avatar (512x512 red) to prove live remote avatar (128x128 blue) takes precedence
    old_local = data_dir / "avatars" / "00123.png"
    old_local.write_bytes(make_test_png(512, 512, seed=9))
    old_meme = data_dir / "meme_avatars" / "a00123.meme.png"
    old_meme.write_bytes(make_test_png(256, 256, seed=8))
    rt.identity.rebuild_index()

    fresh_blue_jpg = _make_solid_jpeg(128, (20, 80, 220))
    prefixed_green_jpg = _make_solid_jpeg(128, (30, 190, 70))
    two_letter_yellow_jpg = _make_solid_jpeg(128, (230, 200, 20))

    requested_urls: list[str] = []

    class _FakeResp:
        def __init__(self, status_code: int, content: bytes):
            self.status_code = status_code
            self.content = content

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url: str):
            requested_urls.append(url)
            if url.endswith("/avatar/00123/0"):
                return _FakeResp(200, fresh_blue_jpg)
            if url.endswith("/avatar/ab12345/0"):
                return _FakeResp(200, two_letter_yellow_jpg)
            # For b00999: stripped stem 00999 returns HTTP 200 + 0 bytes; prefixed b00999 succeeds
            if url.endswith("/avatar/00999/0"):
                return _FakeResp(200, b"")
            if url.endswith("/avatar/b00999/0"):
                return _FakeResp(200, prefixed_green_jpg)
            # For missing account: HTTP 200 + 0 bytes
            return _FakeResp(200, b"")

    monkeypatch.setattr(httpx, "Client", _FakeClient)

    # 1. Configure remote URL template
    rt.config_mgr.config.identity.remote_avatar_url_template = "http://127.0.0.1:9000/avatar/{wid}/0"
    rt.config_mgr.config.identity.remote_avatar_persist_local = True

    # 2. Numeric ID with leading zeros: a00123 -> tries 00123 first, gets blue JPEG, cleans stale local files
    img1 = rt.identity.load_avatar_image("A00123", size=64)
    assert img1 is not None
    assert img1.size == (64, 64)
    r, g, b, _ = img1.getpixel((32, 32))
    assert b > 180 and r < 60
    assert requested_urls[-1].endswith("/avatar/00123/0")
    assert not old_local.exists()
    assert not old_meme.exists()
    assert (data_dir / "avatars" / "00123.jpg").exists()

    # 3. 2-letter-prefixed ID with leading surname letter: cab12345 -> tries ab12345 first
    requested_urls.clear()
    img2 = rt.identity.load_avatar_image("cab12345", size=64)
    assert img2 is not None
    assert requested_urls == ["http://127.0.0.1:9000/avatar/ab12345/0"]

    # 4. Zero-byte miss on stripped stem 00999 falls back to prefixed b00999
    requested_urls.clear()
    img3 = rt.identity.load_avatar_image("b00999", size=64)
    assert img3 is not None
    r3, g3, b3, _ = img3.getpixel((32, 32))
    assert g3 > 150 and r3 < 80
    assert requested_urls == [
        "http://127.0.0.1:9000/avatar/00999/0",
        "http://127.0.0.1:9000/avatar/b00999/0",
    ]

    # 5. All candidates returning 0 bytes falls back to local avatar if available
    fallback_local = data_dir / "avatars" / "77777.png"
    fallback_local.write_bytes(make_test_png(64, 64, seed=3))
    rt.identity.rebuild_index()
    requested_urls.clear()
    img4 = rt.identity.load_avatar_image("c77777", size=64)
    assert img4 is not None
    assert requested_urls == [
        "http://127.0.0.1:9000/avatar/77777/0",
        "http://127.0.0.1:9000/avatar/c77777/0",
    ]

    # 6. Empty template disables remote calls completely
    rt.config_mgr.config.identity.remote_avatar_url_template = ""
    requested_urls.clear()
    img5 = rt.identity.load_avatar_image("c77777", size=64)
    assert img5 is not None
    assert requested_urls == []


def test_name_json_wid_array_merges_variants_and_cleans_stale_avatars(isolated_runtime, monkeypatch):
    import httpx

    rt = isolated_runtime
    data_dir = rt.config_mgr.data_dir
    meme_dir = data_dir / "meme_avatars"
    avatars_dir = data_dir / "avatars"

    # Simulate real-world .name.json where wid is a JSON array and only one variant has .name.json
    old_jpg = avatars_dir / "wx1234567.jpg"
    old_jpg.write_bytes(_make_solid_jpeg(128, (200, 30, 30)))
    old_meme_png = meme_dir / "ywx1234567.meme.png"
    old_meme_png.write_bytes(make_test_png(256, 256, seed=5))
    (meme_dir / "wx1234567.name.json").write_text(
        json.dumps(
            {"name": "Member A", "wid": ["wx1234567", "1234567", "ywx1234567"]},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    rt.identity.rebuild_index()

    # Must merge into a single equivalence group
    assert rt.identity.are_equivalent("wx1234567", "ywx1234567")
    assert rt.identity.are_equivalent("wx1234567", "1234567")
    members = rt.identity.get_group_members("wx1234567")
    assert "wx1234567" in members and "ywx1234567" in members

    groups = [g for g in rt.identity.list_member_groups() if "wx1234567" in g["members"]]
    assert len(groups) == 1
    assert groups[0]["wids"] == ["1234567", "wx1234567", "ywx1234567"]
    assert groups[0]["avatar_count"] == 2

    # Remote avatar candidates must contain clean individual wids, never a stringified list
    cands = rt.identity.get_remote_avatar_candidates("wx1234567")
    assert all("[" not in c and "'" not in c for c in cands)
    assert "1234567" in cands and "wx1234567" in cands and "ywx1234567" in cands

    # Runtime observe_member on an unseen wid variant attaches to the same group instead of splitting
    rt.identity.observe_member("1234567", "Member A Live")
    assert rt.identity.are_equivalent("1234567", "wx1234567")

    # Live remote avatar refresh must clean BOTH stale variants across avatars/ and meme_avatars/
    fresh_blue_jpg = _make_solid_jpeg(128, (20, 80, 220))

    class _FakeResp:
        def __init__(self, status_code: int, content: bytes):
            self.status_code = status_code
            self.content = content

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url: str):
            if url.endswith("/avatar/1234567/0"):
                return _FakeResp(200, fresh_blue_jpg)
            return _FakeResp(200, b"")

    monkeypatch.setattr(httpx, "Client", _FakeClient)
    rt.config_mgr.config.identity.remote_avatar_url_template = "http://127.0.0.1:9000/avatar/{wid}/0"
    rt.config_mgr.config.identity.remote_avatar_persist_local = True

    img = rt.identity.load_avatar_image("wx1234567", size=64)
    assert img is not None
    r, g, b, _ = img.getpixel((32, 32))
    assert b > 180 and r < 60
    assert not old_meme_png.exists()


def test_wid_array_cross_file_merge_and_save_member_avatar_preserves_list(isolated_runtime):
    rt = isolated_runtime
    data_dir = rt.config_mgr.data_dir
    meme_dir = data_dir / "meme_avatars"

    # Two separate .name.json files sharing one element inside a wid list
    (meme_dir / "alpha_acct.name.json").write_text(
        json.dumps({"name": "Alpha", "wid": ["shared_id_99", "alpha_alt"]}, ensure_ascii=False),
        encoding="utf-8",
    )
    (meme_dir / "beta_acct.name.json").write_text(
        json.dumps({"name": "Beta", "wid": "SHARED_ID_99"}, ensure_ascii=False),
        encoding="utf-8",
    )
    rt.identity.rebuild_index()
    assert rt.identity.are_equivalent("alpha_acct", "beta_acct")

    # Saving a new avatar with an additional wid must preserve the existing wid list instead of overwriting it
    rt.identity.save_member_avatar(
        account="alpha_acct",
        image_bytes=make_test_png(128, 128, seed=11),
        target="avatars",
        display_name="Alpha Updated",
        wid="gamma_extra",
    )
    saved_meta = json.loads((meme_dir / "alpha_acct.name.json").read_text(encoding="utf-8"))
    assert saved_meta["name"] == "Alpha Updated"
    assert saved_meta["wid"] == ["shared_id_99", "alpha_alt", "gamma_extra"]
