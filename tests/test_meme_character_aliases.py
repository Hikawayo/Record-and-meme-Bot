"""Tests for meme template shortcuts, character_aliases config, and character= shorthand parsing."""

from __future__ import annotations

import pytest

from bot_core.models import MemeOptionSpec, MemeShortcutSpec, MemeTemplateInfo
from bot_core.services.meme_service import MemeService


def _build_pjsk_template() -> MemeTemplateInfo:
    return MemeService._parse_rs_info(
        {
            "key": "pjsk",
            "keywords": ["pjsk"],
            "tags": ["文字"],
            "shortcuts": [
                {
                    "key": "pjsk初音未来",
                    "args": ["--character", "miku"],
                    "humanized": "pjsk初音未来",
                },
                {
                    "key": "pjsk爱莉",
                    "args": ["--character", "airi"],
                    "humanized": "pjsk爱莉",
                },
            ],
            "params": {
                "min_images": 0,
                "max_images": 0,
                "min_texts": 0,
                "max_texts": 1,
                "default_texts": ["你好"],
                "options": [
                    {
                        "type": "string",
                        "name": "character",
                        "default": "miku",
                        "choices": ["miku", "airi", "rin", "len"],
                        "description": "角色名称",
                    }
                ],
            },
        }
    )


def _build_bandori_say_template() -> MemeTemplateInfo:
    return MemeTemplateInfo(
        key="bandori_say",
        keywords=["邦邦说"],
        tags=["文字"],
        min_images=0,
        max_images=0,
        min_texts=1,
        max_texts=1,
        default_texts=["你好"],
        options=[
            MemeOptionSpec(
                name="character",
                type="string",
                description="角色名",
                default="香澄",
                choices=[],
                parser_flags=["character"],
            )
        ],
        is_mock=False,
    )


def test_pjsk_shortcuts_and_character_aliases_parsing(isolated_runtime):
    rt = isolated_runtime
    pjsk = _build_pjsk_template()
    assert len(pjsk.shortcuts) == 2
    assert pjsk.shortcuts[0] == MemeShortcutSpec(
        key="pjsk初音未来", args=["--character", "miku"], humanized="pjsk初音未来"
    )

    # Empty
    p0 = rt.meme_service.parse_arguments(pjsk, "")
    assert p0.options == {} and p0.texts == []

    # English choice directly
    p1 = rt.meme_service.parse_arguments(pjsk, "miku")
    assert p1.options == {"character": "miku"} and p1.texts == []

    p2 = rt.meme_service.parse_arguments(pjsk, "airi 你好")
    assert p2.options == {"character": "airi"} and p2.texts == ["你好"]

    # Explicit character=
    p3 = rt.meme_service.parse_arguments(pjsk, "character=miku 你好")
    assert p3.options == {"character": "miku"} and p3.texts == ["你好"]

    # Chinese alias without character=
    p4 = rt.meme_service.parse_arguments(pjsk, "初音未来")
    assert p4.options == {"character": "miku"} and p4.texts == []

    p5 = rt.meme_service.parse_arguments(pjsk, "爱莉 你好")
    assert p5.options == {"character": "airi"} and p5.texts == ["你好"]

    # Shortcut form inside /表情 pjsk pjsk初音未来 你好
    p6 = rt.meme_service.parse_arguments(pjsk, "pjsk初音未来 你好")
    assert p6.options == {"character": "miku"} and p6.texts == ["你好"]

    # Unrelated bandori alias must NOT match pjsk (because pjsk has strict choices)
    p7 = rt.meme_service.parse_arguments(pjsk, "纱夜 你好")
    assert p7.options == {} and p7.texts == ["纱夜 你好"]


def test_bandori_say_character_aliases_without_swallowing_normal_text(isolated_runtime):
    rt = isolated_runtime
    bandori = _build_bandori_say_template()

    # Empty
    b0 = rt.meme_service.parse_arguments(bandori, "")
    assert b0.options == {} and b0.texts == []

    # Explicit character=
    b1 = rt.meme_service.parse_arguments(bandori, "character=纱夜 你好")
    assert b1.options == {"character": "纱夜"} and b1.texts == ["你好"]

    # Shorthand aliases without character=
    for raw, expected_char, expected_texts in [
        ("纱夜", "纱夜", []),
        ("冰川纱夜", "纱夜", []),
        ("sayo", "纱夜", []),
        ("022", "纱夜", []),
        ("纱夜 你好", "纱夜", ["你好"]),
        ("冰川纱夜 今天也要加油", "纱夜", ["今天也要加油"]),
    ]:
        parsed = rt.meme_service.parse_arguments(bandori, raw)
        assert parsed.options == {"character": expected_char}, raw
        assert parsed.texts == expected_texts, raw

    # Normal text must NOT be swallowed as character
    b_normal = rt.meme_service.parse_arguments(bandori, "今天天气真好")
    assert b_normal.options == {}
    assert b_normal.texts == ["今天天气真好"]

    # Custom alias added to config.toml takes effect immediately
    rt.config_mgr.update(
        {
            "meme_engine": {
                "character_aliases": {
                    **rt.config_mgr.config.meme_engine.character_aliases,
                    "薯条姐": "纱夜",
                }
            }
        },
        backup=False,
    )
    b_custom = rt.meme_service.parse_arguments(bandori, "薯条姐 真香")
    assert b_custom.options == {"character": "纱夜"}
    assert b_custom.texts == ["真香"]


@pytest.mark.asyncio
async def test_direct_shortcut_command_routing(isolated_runtime, monkeypatch):
    rt = isolated_runtime
    await rt.start()
    try:
        pjsk = _build_pjsk_template()
        bandori = _build_bandori_say_template()
        rt.meme_service._templates[pjsk.key] = pjsk
        rt.meme_service._templates[bandori.key] = bandori
        rt.meme_service.using_mock = False

        captured: list[dict] = []

        async def fake_render(key, *, accounts=None, extra_images=None, texts=None, options=None, **_kwargs):
            captured.append({"key": key, "texts": texts, "options": options})
            from tests.conftest import make_test_png

            p = rt.config_mgr.data_dir / "temp" / f"fake_{len(captured)}.png"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(make_test_png(64, 64))
            return p

        monkeypatch.setattr(rt.meme_service, "render_meme", fake_render)

        # Direct shortcut: /pjsk初音未来 你好
        res1 = await rt.simulator.send_virtual_message(sender_id="u002", text="/pjsk初音未来 你好")
        assert res1["dispatch"]["handled"] is True
        assert res1["dispatch"]["meme_key"] == "pjsk"
        assert captured[-1]["options"] == {"character": "miku"}
        assert captured[-1]["texts"] == ["你好"]

        # Direct /邦邦说 022 早上好
        res2 = await rt.simulator.send_virtual_message(sender_id="u002", text="/邦邦说 022 早上好")
        assert res2["dispatch"]["handled"] is True
        assert res2["dispatch"]["meme_key"] == "bandori_say"
        assert captured[-1]["options"] == {"character": "纱夜"}
        assert captured[-1]["texts"] == ["早上好"]
    finally:
        await rt.stop()
