# Record-and-meme-Bot

面向小圈子 / 朋友群的轻量化群聊语录记录、三哈希图片去重、自定义合集与表情包互动机器人，附带 **Ceramic Studio UI × Google A2UI 1.0** Web 管理后台与离线虚拟群聊模拟器。

> Lightweight group-chat quote recorder, 3-hash image deduplication & HD replacement engine, hard-isolated custom image collections, meme generator integration (`meme-generator-rs`), and Ceramic Studio Web Admin with an offline virtual chat simulator.

---

## 核心特性

- **短交互与防刷屏**：一句话触发、单张卡片/结果收尾；内置全局 `6000 ms` 发送间隔下限、按人滑动窗口限额（超额提示自动 `recall` 撤回）、静默时段、消息去重窗、Dry-Run 与单并发渲染锁，适合无独显桌面机长期后台运行。
- **三哈希原子去重与高清替换**：纯 Python 64-bit `pHash` / `dHash` + `SHA-256`（零 `numpy`/`scipy` 编译依赖）；完全重复自动累加含典量 `hit_count`；结构相似且新图更清晰时，经 `data/temp/` 校验后在同一 SQLite 事务内原子替换 `records`、`collection_items` 与 `image_hashes`。
- **双随机池硬隔离**：`/随机` 严格仅抽取群友语录池（`records` / `person` 合集），`/随机图片`、`/随机照片` 及可配置别名严格仅抽取 `custom` 自定义合集池，杜绝串台。
- **可配置账号归一化与高清头像优选**：`identity_service` 通过 `data/config.toml` 正则管线归一化账号，启动扫描 `avatars/`、`meme_avatars/`、`*.name.json`（按 `wid` 归并）与历史库自动构建等价组，并按最高分辨率挑选头像配合 Lanczos 缩放渲染。
- **既有 5 张 SQLite 表无损兼容**：启动前自动在线备份老库，按 `PRAGMA user_version` 执行幂等增量迁移；内置 `file_path` 锚点重定位器（`images/`、`coll_uploads/`、`avatars/`、`meme_avatars/`），无缝兼容历史绝对路径与任意图片后缀。
- **Ceramic Studio UI × A2UI 1.0 混合后台**：完整内置 13 套无纯黑/零阴影瓷器风主题与移动端浮岛导航；独立封装 `CeramicA2UIRenderer`（A2UI v1.0），自动将 `meme-generator-rs` 模板元数据渲染为动态参数试玩表单，新增表情包扩展零前端改动。
- **免 Git / 免 Node 零编译交付**：GitHub Actions 自动预构建前端静态产物并打包 Release ZIP；Windows 用户直接将 ZIP 拖到 `scripts\update.bat` 即可完成停服、备份 `app/`、覆盖更新（严禁触碰 `data/`）、依赖哈希检测与健康校验。

---

## 三层解耦架构

```text
[底层 · 用户自备]    平台客户端 / 独立监听进程
                          │
[中层 · 独立进程]    Chat Bridge（本地协议桥接层：纯哑管道 + 防风控 + HTTP 运维接口）
                          │  WS: ws://127.0.0.1:4090/events  |  HTTP Ops: http://127.0.0.1:4091
[上层 · 本仓库]      bot-core (Python FastAPI) + Ceramic Web 管理后台 & 虚拟群聊模拟器
                          │  HTTP: http://127.0.0.1:2233
[表情渲染引擎]       meme-generator-rs（可选；离线自动降级为内置 Mock 模板便于调试）
```

---

## 本地 Chat Bridge 协议规范

### 1. 双向 WebSocket 数据通道（默认 `ws://127.0.0.1:4090/events`）

- **上行标准消息事件 JSON**：

```json
{
  "event_id": "evt_001",
  "event_type": "message",
  "timestamp": 1700000000,
  "chat_type": "group",
  "chat_id": "group_demo_01",
  "message_id": "msg_001",
  "sender": {
    "user_id": "u001",
    "nickname": "Alice",
    "avatar_path": ""
  },
  "reply_to": {
    "message_id": "msg_000",
    "sender_id": "u002",
    "sender_nickname": "Bob",
    "text": "原消息文本摘要"
  },
  "segments": [
    { "type": "text", "text": "记录这个" },
    { "type": "image", "file_path": "", "url": "" },
    { "type": "at", "user_id": "u002", "nickname": "Bob" }
  ]
}
```

- **下行动作**：统一通过同一 WS 通道发送 `send_text`、`send_image`（仅本地绝对路径）、`recall`；外层信封键名（`action_field` / `params_field` / `echo_field`）、`need_id_field`（自动撤回场景按需请求回执 `message_id`）与回执提取路径均可在 `data/config.toml` 的 `[bridge.protocol]` 中自由覆写。
- **富媒体段兼容**：`segments[].type` 除标准 `text` / `image` / `at` 外，原生透传忽略 `file` / `merge` 等扩展段，不丢弃同条消息中的合法文本与指令。

### 2. 本地 HTTP 运维接口（默认 `http://127.0.0.1:4091`）

在 `[bridge.ops_endpoints]` 中配置 5 个运维路径：`status`、`health`、`reload`、`reconnect`、`restart_upstream`（调用 `restart_upstream` 时自动携带 `{"confirm": true}` 及可选的 `exe_path`），可在 Web 后台「健康」Tab 一键调用。

### 3. 本地表情包引擎（推荐 `meme-generator-rs` 独立 HTTP 服务）

推荐直接运行 [`MemeCrafters/meme-generator-rs`](https://github.com/MemeCrafters/meme-generator-rs) 的 `meme-generator-server`（默认监听 `http://127.0.0.1:2233`），启动时自动探测 `/meme/version` 并对接其 `POST /image/upload/multipart` → `POST /memes/{key}` → `GET /image/{id}` 完整协议；同时也兼容 Python 版 `meme-generator` HTTP（`meme run`）及可选的进程内模式（`[meme_engine] backend = "inprocess"`）。

---

## V1 群聊指令速查

| 指令 | 触发示例 | 行为说明 |
| :--- | :--- | :--- |
| 引用记录 | 引用消息 + `记录这个` / `记录这张`（可追加 `纯图片`） | 文字存文本、图片走三哈希查重入库；追加 `纯图片` 标记 `no_card=1` 后续默认直出原图 |
| 查询语录 | `/查询 <序号或关键词> [带头] [原图]` | 开关任意顺序；`带头` 强制卡片（优先级高于 `no_card`）；关键词匹配发送人及纯文本正文 |
| 删除记录 | `/删除 <序号>` | 仅管理员；事务级联清理 `collection_items`、`image_hashes` 与孤儿文件 |
| 随机语录 | `/随机` | 硬隔离：仅抽取群友语录池（`records` / `person` 合集） |
| 指定合集随机 | `/随机 <合集名或账号>` | 精准命中合集名、归一化账号等价组或别名 |
| 随机自定义图池 | `/随机图片` / `/随机照片`（可配置扩展别名） | 硬隔离：仅抽取 `custom` 自定义合集池 |
| 添加合集 | 引用消息 + `/添加合集 <名称或账号>` | 不占记录序号；命中账号规则归入 `person` 合集，否则归入同名/别名或新建 `custom` 合集 |
| 排行榜 | `/排行榜 [条数]` | 单条消息输出双榜（被记录最多 / 记录别人最多），可选附热门含典量榜 |
| 帮助卡片 | `/help` | 渲染并发送帮助卡片图 |
| 表情生成 | `/表情 <词> [账号...] [文字]` 或 `/<表情词> ...` | 元数据白名单智能解析；缺台词自动从目标账号历史纯文本语录补全；直连未命中静默不打扰 |
| 随机表情 / 列表 | `/随机表情 [账号...] [文字]` · `/表情列表` | 随机避开最近 N 个模板；按人滑窗限额，超额提示自动撤回 |
| 额度查询 | `/查余额` / `/查额度` / `/查限额` | 返回个人剩余表情额度与恢复时间 |

---

## 快速启动与离线虚拟群聊调试

### 开发环境启动

```bash
# 1. 安装后端依赖（Python 3.11+）
python -m venv .venv
.venv/bin/pip install -r app/requirements.txt

# 2. 构建前端静态产物到 app/web_dist（Node.js 20+）
cd web && npm install && npm run build && cd ..

# 3. 启动 bot-core 与 Web 管理后台（首次启动自动从 config.example.toml 生成 data/config.toml）
.venv/bin/python app/main.py
```

访问 `http://127.0.0.1:8080`：
- 访客免登录可浏览 **记录 / 表情库 / 合集** 3 个只读 Tab；
- 点击右上角「登录」输入 `data/config.toml` 中配置的口令（调试模式下可点击「调试快捷登录」），即可解锁 **健康 / 设置 / 模拟群聊** 及全部管理写操作；
- 在 **模拟群聊** Tab 中可切换模拟群友发送文字、图片、`@`、引用回复或粘贴原始 Bridge 事件 JSON 回放，100% 离线闭环测试所有指令与 6000 ms 节流提示。

### Windows 零编译部署与 Release ZIP 一键更新

目录物理隔离：
- `app/`：纯业务代码与预构建前端静态资源（更新时整目录清空覆盖）
- `data/`：SQLite 数据库、图片、合集上传、头像、`config.toml`（更新脚本严禁触碰）
- `app_backup/`：更新前自动备份上一版 `app/`

1. 从 GitHub Releases 下载 `Record-and-meme-Bot-vX.Y.Z.zip` 解压后双击 `scripts\start.bat` 启动（目标机器只需安装 Python 3.11+，无需 Git、无需 Node.js、无需 C++ 编译器）。
2. 后续升级时，直接将新版 Release ZIP **拖拽到 `scripts\update.bat` 图标上**，脚本将自动完成：停止旧进程 → 备份 `app/` → 覆盖 `app/`（跳过 `data/`）→ 校验 `requirements.txt` SHA-256（无变更跳过装包）→ 重启服务并探测 `/api/health/ping`。异常时双击 `scripts\rollback.bat` 即可秒级回滚。

---

## 运行测试与开源脱敏校验

```bash
.venv/bin/python scripts/check_sanitization.py
.venv/bin/pytest -v
```

## License

[MIT](./LICENSE)