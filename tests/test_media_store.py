"""Tests for MediaStore: path anchor relocation, 3-hash dedup, atomic HD replacement, and cascade cleanup."""

from __future__ import annotations

import io

import pytest
from PIL import Image

from tests.conftest import make_test_png


def test_path_anchor_relocator_handles_legacy_windows_and_arbitrary_extensions(isolated_runtime):
    rt = isolated_runtime
    # Create an image with non-standard extension under data/images/
    real_file = rt.media_store.images_dir / "legacy_pic.webp"
    Image.open(io.BytesIO(make_test_png(100, 100, seed=3))).save(real_file, format="WEBP")

    # Simulate legacy absolute Windows path from an old drive
    legacy_win_path = r"D:\OldBot\legacy_data\images\legacy_pic.webp"
    resolved = rt.media_store.resolve_path(legacy_win_path)
    assert resolved is not None
    assert resolved.resolve() == real_file.resolve()

    # Also test coll_uploads anchor
    coll_file = rt.media_store.coll_uploads_dir / "7" / "sample.jpeg"
    coll_file.parent.mkdir(parents=True, exist_ok=True)
    Image.open(io.BytesIO(make_test_png(80, 80, seed=4))).save(coll_file, format="JPEG")
    resolved_coll = rt.media_store.resolve_path(r"E:\Archive\bot\coll_uploads\7\sample.jpeg")
    assert resolved_coll is not None
    assert resolved_coll.resolve() == coll_file.resolve()


@pytest.mark.asyncio
async def test_three_hash_exact_dedup_and_atomic_hd_replacement(isolated_runtime):
    rt = isolated_runtime

    # 1. Ingest a lower-resolution 160x160 image
    base_bytes = make_test_png(160, 160, seed=7)
    res1 = await rt.media_store.ingest_record_image(
        raw_bytes=base_bytes,
        filename_hint="low.png",
        sender="u001",
        sender_name="Alice",
        group_id="g1",
    )
    assert res1.status == "created"
    assert res1.seq == 1
    assert not res1.file_path.startswith("temp/")

    # Link record #1 into a collection so we can verify atomic sync on HD replacement
    coll = rt.collection_service.create_collection(name="demo_sync", kind="custom")
    rt.collection_service.add_record_to_collection(coll.id, res1.seq)

    # 2. Exact byte-identical duplicate -> returns original seq & increments hit_count
    res_dup = await rt.media_store.ingest_record_image(
        raw_bytes=base_bytes,
        filename_hint="dup.png",
        sender="u001",
        sender_name="Alice",
        group_id="g1",
    )
    assert res_dup.status == "duplicate_exact"
    assert res_dup.seq == res1.seq
    assert res_dup.hit_count == 2

    # 3. Same visual image at higher resolution (480x480) -> triggers atomic HD replacement!
    hd_bytes = make_test_png(480, 480, seed=7)
    res_hd = await rt.media_store.ingest_record_image(
        raw_bytes=hd_bytes,
        filename_hint="hd.png",
        sender="u001",
        sender_name="Alice",
        group_id="g1",
    )
    assert res_hd.status == "hd_replaced"
    assert res_hd.seq == res1.seq
    assert res_hd.hit_count == 3
    assert res_hd.file_path != res1.file_path
    assert "temp/" not in res_hd.file_path

    # Verify records, collection_items, and image_hashes all atomically point to the new HD file
    rec = rt.repo.get_record(res1.seq)
    h = rt.repo.get_image_hash_by_seq(res1.seq)
    items = rt.repo.list_collection_items(coll.id)
    assert rec is not None and rec.file_path == res_hd.file_path
    assert h is not None and h.file_path == res_hd.file_path and h.width == 480 and h.height == 480
    assert items[0].file_path == res_hd.file_path

    # 4. Lower-res version of existing HD image -> returns similar_warning without duplicating
    res_sim = await rt.media_store.ingest_record_image(
        raw_bytes=make_test_png(120, 120, seed=7),
        filename_hint="small.png",
        sender="u001",
        sender_name="Alice",
        group_id="g1",
    )
    assert res_sim.status == "similar_warning"
    assert res_sim.similar_seq == res1.seq

    # 5. Cascade delete removes record, collection_item, image_hash, and cleans up file
    orphans = rt.repo.delete_records_cascade([res1.seq])
    for fp in orphans:
        rt.media_store.delete_file_safely(fp)
    assert rt.repo.get_record(res1.seq) is None
    assert rt.repo.get_image_hash_by_seq(res1.seq) is None
    assert rt.repo.list_collection_items(coll.id) == []
    assert rt.media_store.resolve_path(res_hd.file_path) is None


@pytest.mark.asyncio
async def test_dedup_is_scoped_per_sender_and_allows_different_members_same_image(isolated_runtime):
    rt = isolated_runtime

    img_bytes = make_test_png(160, 160, seed=42)

    # 1. Alice sends the image -> created (#1)
    res_alice = await rt.media_store.ingest_record_image(
        raw_bytes=img_bytes,
        filename_hint="meme.png",
        sender="u001",
        sender_name="Alice",
        group_id="g1",
    )
    assert res_alice.status == "created"

    # 2. Bob sends the exact same image -> ALSO created as a separate record (#2)
    res_bob = await rt.media_store.ingest_record_image(
        raw_bytes=img_bytes,
        filename_hint="meme.png",
        sender="u002",
        sender_name="Bob",
        group_id="g1",
    )
    assert res_bob.status == "created"
    assert res_bob.seq != res_alice.seq
    assert res_bob.file_path != res_alice.file_path

    # 3. Charlie sends a higher-res version of the same image -> ALSO created (no cross-sender HD replace)
    hd_bytes = make_test_png(480, 480, seed=42)
    res_charlie = await rt.media_store.ingest_record_image(
        raw_bytes=hd_bytes,
        filename_hint="meme_hd.png",
        sender="u003",
        sender_name="Charlie",
        group_id="g1",
    )
    assert res_charlie.status == "created"
    assert res_charlie.seq not in (res_alice.seq, res_bob.seq)

    # 4. Alice sends the exact same image again (different case / same equivalence group) -> deduplicated against Alice's #1
    res_alice_dup = await rt.media_store.ingest_record_image(
        raw_bytes=img_bytes,
        filename_hint="meme_again.png",
        sender="U001",
        sender_name="Alice",
        group_id="g1",
    )
    assert res_alice_dup.status == "duplicate_exact"
    assert res_alice_dup.seq == res_alice.seq
    assert res_alice_dup.hit_count == 2

    # 5. Storage audit should NOT flag different senders' identical images as suspected duplicates
    audit = rt.media_store.audit_storage()
    assert audit["suspected_duplicates_count"] == 0
