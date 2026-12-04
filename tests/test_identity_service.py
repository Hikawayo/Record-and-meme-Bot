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
