"""Google A2UI v1.0 flat adjacency-list + Data Model builders for dynamic Ceramic UI forms."""

from __future__ import annotations

from typing import Any

from bot_core.models import MemeTemplateInfo


def build_meme_playground_a2ui(
    tpl: MemeTemplateInfo,
    *,
    members: list[dict[str, Any]],
    preview_url: str,
) -> dict[str, Any]:
    """Generate a Google A2UI v1.0 surface payload for any meme template's dynamic options.

    Adding new meme-generator-rs extensions requires zero frontend changes because all
    controls are driven from template metadata into A2UI Basic Catalog components.
    """
    components: list[dict[str, Any]] = []
    form_children: list[str] = []

    data_model: dict[str, Any] = {
        "accounts": {
            "primary": members[0]["canonical"] if members else "u001",
            "secondary": members[1]["canonical"] if len(members) > 1 else "u002",
        },
        "texts": {},
        "options": {},
        "result": {
            "imageUrl": preview_url,
            "caption": f"{tpl.keywords[0] if tpl.keywords else tpl.key} ({tpl.key})",
        },
    }

    member_options = [
        {"label": f"{m['display_name']} ({m['canonical']})", "value": m["canonical"]}
        for m in members[:30]
    ]
    if not member_options:
        member_options = [
            {"label": "Alice (u001)", "value": "u001"},
            {"label": "Bob (u002)", "value": "u002"},
        ]

    # 1. Image / account selectors based on template max_images
    if tpl.max_images >= 1:
        form_children.append("acct_primary")
        components.append(
            {
                "id": "acct_primary",
                "component": {
                    "ChoicePicker": {
                        "label": {"literalString": "主目标账号"},
                        "selections": {"path": "/accounts/primary"},
                        "options": member_options,
                        "allowCustom": True,
                    }
                },
            }
        )
    if tpl.max_images >= 2:
        form_children.append("acct_secondary")
        components.append(
            {
                "id": "acct_secondary",
                "component": {
                    "ChoicePicker": {
                        "label": {"literalString": "第二目标账号"},
                        "selections": {"path": "/accounts/secondary"},
                        "options": member_options,
                        "allowCustom": True,
                    }
                },
            }
        )

    # 2. Text inputs based on max_texts
    text_slots = max(tpl.min_texts, min(tpl.max_texts, 3))
    for idx in range(text_slots):
        slot_key = f"t{idx}"
        default_val = tpl.default_texts[idx] if idx < len(tpl.default_texts) else ""
        data_model["texts"][slot_key] = default_val
        cid = f"text_slot_{idx}"
        form_children.append(cid)
        components.append(
            {
                "id": cid,
                "component": {
                    "TextField": {
                        "label": {"literalString": f"文案 {idx + 1}" if text_slots > 1 else "台词文案（留空可自动补语录）"},
                        "text": {"path": f"/texts/{slot_key}"},
                        "placeholder": {"literalString": default_val or "输入自定义台词"},
                    }
                },
            }
        )

    # 3. Dynamic template options from meme-generator-rs metadata
    if tpl.options:
        form_children.append("opts_divider")
        components.append({"id": "opts_divider", "component": {"Divider": {}}})

        for opt in tpl.options:
            cid = f"opt_{opt.name}"
            label = opt.description or opt.name
            path = f"/options/{opt.name}"

            if opt.type == "boolean":
                data_model["options"][opt.name] = bool(opt.default) if opt.default is not None else False
                components.append(
                    {
                        "id": cid,
                        "component": {
                            "CheckBox": {
                                "label": {"literalString": label},
                                "value": {"path": path},
                            }
                        },
                    }
                )
            elif opt.type == "string" and opt.choices:
                data_model["options"][opt.name] = (
                    str(opt.default) if opt.default is not None else opt.choices[0]
                )
                components.append(
                    {
                        "id": cid,
                        "component": {
                            "ChoicePicker": {
                                "label": {"literalString": label},
                                "selections": {"path": path},
                                "options": [{"label": c, "value": c} for c in opt.choices],
                            }
                        },
                    }
                )
            elif opt.type in ("integer", "float") and opt.minimum is not None and opt.maximum is not None:
                default_num = opt.default if opt.default is not None else opt.minimum
                data_model["options"][opt.name] = default_num
                step = 1 if opt.type == "integer" else 0.1
                components.append(
                    {
                        "id": cid,
                        "component": {
                            "Slider": {
                                "label": {"literalString": label},
                                "value": {"path": path},
                                "minValue": opt.minimum,
                                "maxValue": opt.maximum,
                                "step": step,
                            }
                        },
                    }
                )
            else:
                data_model["options"][opt.name] = "" if opt.default is None else str(opt.default)
                components.append(
                    {
                        "id": cid,
                        "component": {
                            "TextField": {
                                "label": {"literalString": label},
                                "text": {"path": path},
                                "textFieldType": "number" if opt.type in ("integer", "float") else "shortText",
                            }
                        },
                    }
                )
            form_children.append(cid)

    # Action row
    form_children.append("action_row")
    components.extend(
        [
            {
                "id": "submit_label",
                "component": {"Text": {"text": {"literalString": "生成预览"}}},
            },
            {
                "id": "submit_btn",
                "component": {
                    "Button": {
                        "child": "submit_label",
                        "primary": True,
                        "action": {
                            "name": "render_meme",
                            "context": {"key": tpl.key},
                        },
                    }
                },
            },
            {
                "id": "reset_label",
                "component": {"Text": {"text": {"literalString": "重置参数"}}},
            },
            {
                "id": "reset_btn",
                "component": {
                    "Button": {
                        "child": "reset_label",
                        "primary": False,
                        "action": {
                            "name": "reset_form",
                            "context": {"key": tpl.key},
                        },
                    }
                },
            },
            {
                "id": "action_row",
                "component": {"Row": {"children": {"explicitList": ["submit_btn", "reset_btn"]}}},
            },
            {
                "id": "form_col",
                "component": {"Column": {"children": {"explicitList": form_children}}},
            },
            {
                "id": "form_card",
                "component": {"Card": {"child": "form_col"}},
            },
            {
                "id": "preview_img",
                "component": {
                    "Image": {
                        "url": {"path": "/result/imageUrl"},
                        "alt": {"path": "/result/caption"},
                        "fit": "contain",
                    }
                },
            },
            {
                "id": "preview_card",
                "component": {"Card": {"child": "preview_img"}},
            },
            {
                "id": "root_row",
                "component": {"Row": {"children": {"explicitList": ["form_card", "preview_card"]}}},
            },
        ]
    )

    return {
        "version": "1.0",
        "surfaceId": f"meme_playground_{tpl.key}",
        "rootId": "root_row",
        "components": components,
        "dataModel": data_model,
    }


def build_batch_confirm_a2ui(
    *,
    selected_count: int,
    members: list[dict[str, Any]],
) -> dict[str, Any]:
    """A2UI v1.0 dynamic batch meme generation form."""
    member_options = [
        {"label": f"{m['display_name']} ({m['canonical']})", "value": m["canonical"]}
        for m in members[:30]
    ] or [{"label": "Alice (u001)", "value": "u001"}]

    data_model = {
        "account": member_options[0]["value"],
        "caption": "",
        "useAllEnabled": selected_count == 0,
        "countLabel": f"{selected_count} 个已选模板" if selected_count > 0 else "全部已启用模板",
    }
    components = [
        {
            "id": "metric_target",
            "component": {
                "StatusMetric": {
                    "label": {"literalString": "生成范围"},
                    "value": {"path": "/countLabel"},
                    "tone": "brand",
                }
            },
        },
        {
            "id": "batch_account",
            "component": {
                "ChoicePicker": {
                    "label": {"literalString": "目标账号（使用其高清头像）"},
                    "selections": {"path": "/account"},
                    "options": member_options,
                    "allowCustom": True,
                }
            },
        },
        {
            "id": "batch_caption",
            "component": {
                "TextField": {
                    "label": {"literalString": "统一文案（可选，留空按语录自动补全）"},
                    "text": {"path": "/caption"},
                    "placeholder": {"literalString": "留空则自动补齐"},
                }
            },
        },
        {
            "id": "batch_all_chk",
            "component": {
                "CheckBox": {
                    "label": {"literalString": "包含全部已启用模板"},
                    "value": {"path": "/useAllEnabled"},
                }
            },
        },
        {
            "id": "btn_txt",
            "component": {"Text": {"text": {"literalString": "打包下载 ZIP"}}},
        },
        {
            "id": "btn_go",
            "component": {
                "Button": {
                    "child": "btn_txt",
                    "primary": True,
                    "action": {"name": "batch_download_zip", "context": {}},
                }
            },
        },
        {
            "id": "root_col",
            "component": {
                "Column": {
                    "children": {
                        "explicitList": [
                            "metric_target",
                            "batch_account",
                            "batch_caption",
                            "batch_all_chk",
                            "btn_go",
                        ]
                    }
                }
            },
        },
    ]
    return {
        "version": "1.0",
        "surfaceId": "meme_batch_confirm",
        "rootId": "root_col",
        "components": components,
        "dataModel": data_model,
    }
