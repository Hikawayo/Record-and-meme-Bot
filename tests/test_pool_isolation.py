"""Hard isolation assertions between quote pool (/随机) and custom collection pool (/随机图片)."""

from __future__ import annotations

import pytest

from bot_core.models import CollectionItemModel, RecordModel
from tests.conftest import make_test_png


@pytest.mark.asyncio
async def test_hard_pool_isolation_never_crosses(isolated_runtime):
    rt = isolated_runtime

    # Populate quote pool: 2 records + 1 person collection item
    rec1 = rt.repo.create_record(content="群友经典发言A", sender="u001", sender_name="Alice", kind="text")
    rec2 = rt.repo.create_record(content="群友经典发言B", sender="u002", sender_name="Bob", kind="text")

    person_coll = rt.collection_service.create_collection(
        name="u001", kind="person", account="u001", display="Alice"
    )
    person_img = await rt.media_store.save_collection_image(
        person_coll.id, raw_bytes=make_test_png(120, 120, seed=11), filename_hint="person.png"
    )
    person_item = rt.repo.add_collection_item(coll_id=person_coll.id, seq=0, file_path=person_img, kind="image")

    # Populate custom pool: 2 custom collections with distinct images
    custom_coll = rt.collection_service.create_collection(name="demo_collection", kind="custom", display="示例图集")
    rt.collection_service.add_alias(custom_coll.id, "图集别名")
    custom_ids = set()
    for i in range(5):
        p = await rt.media_store.save_collection_image(
            custom_coll.id, raw_bytes=make_test_png(120, 120, seed=20 + i), filename_hint=f"c{i}.png"
        )
        it = rt.repo.add_collection_item(coll_id=custom_coll.id, seq=0, file_path=p, kind="image")
        custom_ids.add(it.id)

    # Assert 100 draws from /随机 quote pool NEVER return any custom collection item!
    for _ in range(100):
        picked = rt.collection_service.random_quote_pool()
        assert picked is not None
        src, obj = picked
        if src == "record":
            assert isinstance(obj, RecordModel)
            assert obj.seq in (rec1.seq, rec2.seq)
        else:
            assert isinstance(obj, CollectionItemModel)
            assert obj.coll_id == person_coll.id
            assert obj.id == person_item.id
            assert obj.coll_id != custom_coll.id

    # Assert 100 draws from /随机图片 custom pool NEVER return records or person collection items!
    for _ in range(100):
        picked_custom = rt.collection_service.random_custom_pool()
        assert picked_custom is not None
        assert picked_custom.coll_id == custom_coll.id
        assert picked_custom.id in custom_ids
        assert picked_custom.coll_id != person_coll.id

    # Assert targeted /随机 <别名> hits exact collection
    found = rt.collection_service.random_from_collection("图集别名")
    assert found is not None
    coll_obj, item_obj = found
    assert coll_obj.id == custom_coll.id
    assert item_obj is not None
    assert item_obj.id in custom_ids
