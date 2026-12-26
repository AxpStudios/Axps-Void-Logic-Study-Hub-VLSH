# VLSH

[English](./README.md) | **简体中文**

**Axp's Void Logic Study Hub** —— 一个自带 AI 的自托管学习论坛。

> Python 标准库 + 原生 JavaScript · 零 pip 依赖 · 无构建步骤 · 无外部数据库

[![License](https://img.shields.io/badge/license-AGPL--3.0-blue)](./LICENSE)
[![Python](https://img.shields.io/badge/python-3.9%2B-green)](https://www.python.org/)
[![Status](https://img.shields.io/badge/status-beta-orange)]()

---

## 目录

- [快速开始](#快速开始)
- [功能](#功能)
- [实现原理](#实现原理)
- [技术栈](#技术栈)
- [架构](#架构)
- [数据模型](#数据模型)
- [运行机制](#运行机制)
- [安全设计](#安全设计)
- [三方登录](#三方登录)
- [开发指南](#开发指南)
- [测试](#测试)
- [状态](#状态)
- [已知限制](#已知限制)
- [许可证](#许可证)
- [作者](#作者)
- [致谢](#致谢)
- [API 文档](API.md)

---

## 快速开始

**环境要求：** Python 3.9+。Windows / Linux / macOS 都能跑。

```bash
python .start.py
```

或双击 `.启动论坛.bat`（Windows）/ `.启动论坛.command`（macOS）。

服务启动在 **8921 端口**：

- 论坛：<http://127.0.0.1:8921/forum.html>
- 首个管理员：见 `admins.json`（已 git 忽略，首次运行前创建）

启动器不会自动打开浏览器；端口被占用会直接拒绝启动，不会硬抢。

### 各平台入口

| 系统 | 启动方式 |
|------|----------|
| Windows | 双击 `.启动论坛.bat` |
| Windows (PowerShell) | `.\.start.ps1`（彩色输出） |
| Linux / macOS | `./.start.sh` |
| macOS | 双击 `.启动论坛.command` |
| 任意平台 | `python .start.py` |

所有入口最终都调用同一个 `launch.py`。`launch.py` 按平台找解释器
（`.venv\Scripts\python.exe` → `.venv/bin/python` → `PATH` 里的 python）。

### 首次配置

AI 配置放在**项目文件夹的上一级** `ai_config.json`（永不提交）：

```bat
copy ai_config.example.json ..\ai_config.json
```

| 字段 | 含义 |
|------|------|
| `enabled` | 所有 AI 功能的总开关 |
| `default_provider` | `glm`（免费）或 `deepseek`（需赞助）；赞助超过 ¥50 的可用高级引擎在用户 AI 引擎设置内选择 |
| `api_key` / `base_url` / `models` / `timeout` | 智谱 GLM |
| `ds_api_key` / `ds_base_url` / `ds_model` / `ds_timeout` | DeepSeek（`deepseek-flash`，原生支持图片输入） |
| `claude_api_key` / `relay_api_key` / `ai_timeout` | Claude 与 GPT/其他候选各自的 LMU Key（后台分别保存，只显示脱敏值及末四位）；不再把旧通用 Key 当 LMU Key |
| 其他历史候选（不再列出） | `kimi-k3`、`kimi-k2.5`、`glm-5.3`、`qwen3.8-max`、`minimax-m3`、`doubao-seed-2.1-pro`。AI Pro+ 仅展示下方四种模型。 |
| 当前开放的四种模型 | 智谱 `glm-4.7-flash`（默认免费档）；DeepSeek `deepseek-flash`（V4.1-Flash，原生视觉）；LMU `claude-sonnet-5-6`（Anthropic 协议）；LMU `gpt-6.2-sol`（OpenAI 协议）。已下线的 `glm-4.5-flash` 默认自动迁移，Key 保留；其他历史候选不再列出。思考耗尽额度且无可见回答时，流式仅在输出结束后显式处理或报错，不把未完成思考当正文。 |
| `claude_model` / `gpt_model` / `claude_base_url` / `gpt_base_url` | LMU Claude `claude-sonnet-5-6` 走原生 `/v1/messages`（`x-api-key` + `anthropic-version: 2023-06-01`），不传该模型不支持的 `temperature`；GPT `gpt-6.2-sol` 走 OpenAI 兼容 `/v1/chat/completions`。两条付费线路各有独立 Key、支持文本聊天及流式回复。GLM、DeepSeek 分别保存自己的端点；旧默认地址迁移不把付费 Key 发往其他域名；高级线路失败后仅在配置并允许回退时使用免费档。 |
| `vision_provider` / `glm_vision_model` | 图片视觉路由：`deepseek`（默认，DeepSeek 原生视觉）或 `glm`（配 `glm_vision_model`，如 `glm-4.6v-flash`） |
| `max_chars` | 喂给 AI 的帖子正文上限 |

API Key 永远不会下发到浏览器 —— 后台只看到 `abcd****wxyz` 的脱敏提示。
DeepSeek 关闭了思考模式（`reasoning_effort: "none"`）：思考 token 同样计费，学习问答不需要。

---

## 功能

### 论坛

| 功能 | 说明 |
|------|------|
| 帖子 / 留言 | 标题、正文、分类、最多 6 标签、楼中楼回复 |
| 分类 | 24 个（通用 / 理科 / 文科） |
| 搜索 | 全文检索标题/正文/标签/作者，支持筛选与 3 种排序；摘录切在命中位置，卡片标注命中在哪（标题 / 正文 ×N / 代码块内） |
| 图片 | 每帖 9 张、单张 5 MB，粘贴/拖拽/选择；**按文件头判断真实类型**，不信扩展名 |
| 视频 | 每帖 1 个、最大 80 MB，流式上传带进度 |
| 附件 | 最多 6 个、单个 25 MB；文本类附件抽取内容喂给 AI |
| Markdown | 手写渲染器，**先转义再解析**；标题、列表、表格、引用、链接 |
| LaTeX | 行内 `$…$`、块级 `$$…$$`，本地 KaTeX 渲染 |
| 流程图 | 在 Markdown 里写 mermaid 代码块，自动渲染成 SVG 流程图 |
| 代码高亮 | 内置 highlight.js（36 种语言，离线），VS Code Dark+ 配色，带复制/运行按钮 |
| 代码沙盒 | `html`/`js` 代码块在隔离 iframe 里运行（**绝不**加 `allow-same-origin`） |
| 知识图谱 | 帖子/标签/作者/分类的力导向网图，手写布局不引 D3 |
| 知识脑图 | 长帖一键提取结构成 Mermaid 流程图，按帖缓存 |
| 站点洞察 | 六个 KPI、每日柱状、活跃热力、三个环形、标签与作者排行、帖卡墙；图表全手写不引库 |
| PWA | 可安装、全屏运行、离线有离线页 |

### 学习

| 功能 | 说明 |
|------|------|
| 背单词 / 背课文 | 艾宾浩斯遗忘曲线（SM-2），单词支持音标词性例句 + 批量导入 |
| 单词例句 | AI 生成例句 / 词性 / 近义词（日语带假名 + 罗马音），按 `语言+单词` 缓存；浏览器 `speechSynthesis` 朗读 |
| 错题本 | AI 测验的错题一键收录，按 SM-2 排期 |
| 变式题 | 从错题生成同知识点变式题（4 选项 + 解析），按错题 id 缓存，同一错题只生成一次 |
| 帖子转闪卡 | 帖子一键提取 3–5 张问答卡进错题本（SM-2 排期） |
| 智能组卷 | 按知识点从 `quiz_bank` + `daily_challenges` + `flashcards` 抽题，AI 只补题与排序，生成 5–10 题小卷；提交后自动批改，错题进错题本，正确率写周报 |
| 每周学习报告 | 本周发帖/回复/专注/答题/积分/AI 调用/签到统计；点「AI 点评」才调 GLM 写 100 字 |
| AI 学习画像 | 本地 SQL 聚合薄弱知识点、遗忘曲线、活跃时段、常错题型；AI 只做「解读 + 下一步建议」；输出存 `user_ai_profile`，按天缓存 |
| 今日推荐 | 首页卡片：复习 3 张卡、做 1 道变式题、看 1 篇相关帖 |
| 每日一题 | AI 每天出一道单选题，答对 +10 积分；按用户「学龄段」出不同难度的题（幼儿园→大学），按日期+学龄段缓存 |
| 专注番茄钟 | 25 分钟，完成得 20 积分；**时长由服务端计算**，改前端没用；每天最多 8 个 |
| 每日签到 | 积分 + 连签加成（基础 5 分 + 每天 2 分，封顶 5 天） |
| 积分商店 | 置顶、标题发光、撤销踩、双倍签到、限定徽章 |
| 悬赏任务 | 发任务挂积分，交付后转移 |
| 成就徽章 | 12 枚（发帖 / 连签 / 采纳 / 专注 / 收录） |
| 收藏 | 帖子一键收藏，**私有**（别人看不到） |
| 答题龙虎榜 | 每日一题当天排行，最先答对在前 |

### AI

| 功能 | 说明 |
|------|------|
| AI Pro+ 对话 | 多轮、流式输出、历史持久化；可开「苏格拉底模式」——不直接给答案，分步提问引导 |
| AI Pro+ 工具栏 | 13 个工具卡片网格：AI 对话、学习计划、AI 翻译、AI 查词、错题分析、概念对比、写作润色、问论坛、结对编程、每日一题、作文批改、智能组卷、学习路线图。翻译和查词固定走 GLM |
| 文章摘要 | 按帖子缓存，内容指纹变化自动失效 |
| 学习工具 | 出题、复习卡片、关键词、相关推荐、翻译 —— 任意帖子一键调用 |
| 学习计划 | 1–100 天，按 7 天分批生成，可选联网查资料 |
| 错题分析 | 判断为什么错，指出知识盲区，给相似练习 |
| 概念对比 | 多维度对比表 + 一句话总结 + 记忆口诀 |
| 写作润色 | 修正措辞，保留原意和语气 |
| 论坛问答（RAG） | 用社区帖子回答问题，标注引用来源 |
| 结对编程 | 在线编辑器：补全 / 审查 / 解释 三种模式 |
| 引擎自选 | GLM 免费；DeepSeek 任意累计赞助解锁，Claude/GPT 累计赞助超过 ¥50 解锁。用户在 AI 设置里选择，付费线路分别鉴权和记录用量；待开通候选标明状态 |
| 联网搜索 | AI Pro+ 里的可勾选开关，模型自判要不要搜、回答带引用；赞助用户每天 10 次，不占 token 额度 |
| 赞助 | 任意金额赞助一次 → 永久可用 DeepSeek（每天 30 轮 + 5,000 tokens）。用户提交「金额 + 微信交易单号」申请，站长核对后通过 |

| 统一 AI 缓存 | `ai_cache` 带 TTL + 命中/未命中统计，后台 AI 面板显示缓存命中率；帖子内容变化自动失效 |
| 作文 / 答案批改 | 提交一段文字（20 字以上），返回结构 / 论据 / 语言 / 改进版四段点评，按 `uid + 内容 hash` 缓存 |
| 学习路线图 | 输入目标（如「30 天 Python 爬虫」），生成 4 周路线 + 每周任务 + 站内相关帖链接；可打勾进度，存 `study_roadmaps` |
| 帖子自动标签 + 知识点 | 发帖后本地关键词匹配现有标签，匹配不到再调 GLM 输出 `{tags, concepts}`；`concepts` 存 `post_concepts`，按内容指纹只生成一次 |
| 代码沙盒报错解释 | 运行 html/js 时捕获 `window.onerror` / `console.error`，把错误栈 + 代码块交给 GLM，返回原因 + 修复建议 + 改好的代码，按用户 + 代码 hash + 错误文本缓存（24h） |

AI 管理后台可对 Claude/GPT 做独立连通性测试（仅管理员；不输出或复制密钥）。LMU 使用 `https://api.lmuai.ai/v1`，CLI 若要求 Anthropic 地址应使用 `https://api.lmuai.ai`，不要重复填 `/messages` 或把 OpenAI `/v1` 当 Anthropic 地址。

### 个人数据、社区与自动化（新增）

| 功能 | 实现 |
|------|------|
| RSS / Atom | `/rss.xml`、`/atom.xml`，可按 `category` / `tag` / `author` 过滤；纯 Python 拼 XML，无 AI 调用 |
| Webhook | 新帖、帖子更新、每日一题、采纳回答四类事件；个人可配置公网 HTTP(S) 目的地与 HMAC 签名，拒绝本机/私网目标避免 SSRF |
| 卡片导出 | 错题/单词/课文导出 CSV、Anki 导入 CSV、Markdown；个人一键 ZIP 导出帖子、收藏、积分流水、错题与周报 |
| 版本历史与 Diff | 发帖/编辑追加 `post_revisions`，详情页逐行 unified diff，可恢复旧版本且保留当前快照 |
| 学习专栏 | 创建公开或私有合集、帖子排序、整本 Markdown 导出；私密合集仅作者可见 |
| 个人主页、关注与动态 | 公开时间线、代表作、徽章和公开专栏；`follows` 关注作者并在个人中心查看关注动态 |
| 顶栏 | 页首保留宽通栏；滑过首屏区域后，顶部中央平滑浮现半透明快捷胶囊，回到页首或切换页面时撤回。快捷入口沿用原功能，并遵守系统减少动效设置。 |
| 离线草稿箱 | 发帖编辑器本地按账号暂存草稿，PWA 缓存版本 `anstudy-v39`，联网后可恢复提交；不上传未提交草稿 |
| Personal API Token | `/api/tokens` 只显示一次 `vls_` Token，DB 存 SHA-256 摘要；`read` 只能 GET，`write` 可发帖，支持撤销及最后使用时间 |
| Python 静态判题 | `/api/code/ast-check` 仅 AST 检查，不执行用户代码；拒绝导入、危险调用/属性，现有 HTML/JS 沙盒保持原样 |
| 在线自动备份与恢复 | 后台「数据备份」支持立即备份、下载、按天定时（默认每天 03:00，可改时间、启用/关闭、保留份数），并可在确认后从 ZIP 恢复；恢复前自动生成当前安全快照。`backup.py` 用 SQLite `backup()` 保证 WAL 一致性快照，一同打包 `forum.db`、`users.json`、`admins.json`、`oauth.json` 到 `../backup/VLSH-日期.zip`，默认滚动保留 14 份 |

### 社区与体验

| 功能 | 说明 |
|------|------|
| @提及 | `@用户名` / `@用户码`，被提及者收到站内信 |
| 楼层赞踩 | 每条留言可赞可踩，一人一票 |
| 用户码 | Telegram 风格 `@handle`，区分大小写，注册后不可改 |
| 三方登录 | GitHub OAuth，首次登录让你自己设用户名和密码 |
| 已解决标记 | 提问帖被采纳后标题加绿色 `[已解决]` |
| GitHub 集成 | 个人主页绑定 GitHub，显示仓库/星星/提交热力图；仓库摘要卡用 GLM 生成一句话简介，缓存 24h，star/描述变了才重新生成 |
| 液态玻璃 | 真实 `backdrop-filter` 毛玻璃，针对性能调优；**来自 XG 提供的 HTML 文件**（见[致谢](#致谢)） |
| 主题 | 浅色 / 深色 / 跟随系统 |
| 响应式 | 三档布局（桌面 / 平板 / 手机） |
| 无障碍 | 键盘快捷键、焦点环、`prefers-reduced-motion` |
| 阅读 | 阅读进度条、回到顶部、大图查看器 |
| iOS 26 | 特性检测后在 Safari 26 上增强玻璃效果 |

### 键盘快捷键

| 按键 | 作用 |
|------|------|
| `/` | 聚焦搜索框 |
| `j` / `k` | 下一条 / 上一条帖子 |
| `Enter` | 打开选中的帖子 |
| `g` `h` | 回到首页 |
| `Esc` | 关闭弹窗 / 取消搜索 |
| `?` | 显示快捷键帮助 |

---

## 实现原理

这一节讲每个功能**怎么实现的**：数据怎么存、请求怎么走、什么时候会失效。

### 请求生命周期

```
浏览器 → fetch('/api/xxx') → serve.py Handler
  ├─ 解析 path / query / JSON body
  ├─ _ROUTES[("GET", path)] 或 ("POST", path) 查路由表
  ├─ 鉴权：_token() 认 Authorization: Bearer 或 ?token=
  ├─ handler(self, {q, body}) → _ok(**data) / _err(msg, status)
  └─ _send_compressed()：gzip（≥1KB 且客户端支持）+ ETag/304 + Cache-Control
```

- 路由表是 `@route(method, path)` 装饰器在 import 时注册的 `_ROUTES` 字典 —— 137 个路由，**不走框架**，直接匹配。
- 所有响应统一 `{"ok": true, ...}` / `{"ok": false, "error": "..."}`；HTTP 状态码跟着语义走（400/401/403/404/429/502）。
- 静态文件走 `translate_path` 白名单：`.py` / `.pyc` / `.db` / `.json` 永远拿不到，`realpath` 防路径穿越。

### 账号与登录

- 账号存 `users.json`（DATA_ROOT 下，不在仓库里）。密码 = `sha256(salt + password)` + `hmac.compare_digest` 常数时间比较。
- 登录成功发 token（内存字典 + 7 天 TTL），请求带 `Authorization: Bearer <token>`。
- 站长/管理员由 `admins.json` 决定；后台另外要 `X-Admin-Token`（`/api/admin/unlock` 用站长密钥换，内存保存）。
- GitHub OAuth 走标准授权码流程，首次登录引导自设用户名密码（用户名过敏感词 + 重名检查）。

### 帖子与搜索

- 帖子是 SQLite `posts` 表；回复独立 `replies` 表，`postId` 关联。分类是 24 个固定 id（`forum.py: CATEGORIES`）。
- 搜索走 **FTS5**：`posts_fts` 存分词后的 `title_t/body_t/tags_t/name_t`（中文按二元切词），命中位置单独计算。
- 帖子的 `createdAt` 是毫秒；`aiAt` / `aiFingerprint` 用来判断摘要是否作废。
- 商店置顶/发光是「懒过期」：读的时候才检查 `pinnedUntil` / `glowUntil`，到期自动失效，没有定时任务。

### AI 调用与缓存

- 两个引擎：**GLM**（智谱，免费）和 **DeepSeek**（`deepseek-flash`，赞助/站长）。
- 选择顺序：用户 `settings.ai_provider` > 全局 `default_provider`；无权限或额度用完自动降级。
- 调用统一走 `ai_summary.ask_msgs()` / `ask_msgs_stream()`；DeepSeek 带 `reasoning_effort:"none"` + 可选 `deepseek_web_search` 工具。
- **统一缓存层** `ai_cache(cKey, tool, postId, payload, model, createdAt, expiresAt)`：
  - 帖子级工具（摘要、出题、闪卡、关键词、相关推荐）的 `cKey` = 工具名 + 帖子 id + 内容指纹 → 帖子一改，指纹变了缓存自动失效。
  - 其他（变式题、单词例句、仓库摘要）各有独立表/键，TTL 到点自动删。
  - 命中/未命中写进 `meta` 表（`cache_hit` / `cache_miss`），后台 AI 面板显示命中率。
- 每个功能按桶限流（`TOOL_RATE_MAX`：quiz 6 / cards 6 / plan 20 / tutor 8 …），赞助用户不限频率。
- **变式题**：`POST /api/flashcard/variant` 读错题 → GLM 出 JSON（题干/4 选项/答案下标/解析）→ 存 `quiz_bank`（`source_id` 唯一约束），同一错题只生成一次。
- **AI 出题 / 每日一题**：`_daily_generate_checked()` 生成后过 `_daily_selfcheck()`（选项同质、解析与答案一致、数值核对、选项非占位符……）；连续 3 次不过就退回内置题库。题目按 `(date, grade)` 存 `daily_challenges`。
- **AI Pro+ 对话**：流式 SSE（`/api/chat/stream`）逐 token 下发；`socratic` 模式换系统提示词（不直接给答案、一次只问一个问题）。支持**对话文件上传**（一条消息最多 3 个、每个 ≤ 8 MB）：文本/代码、PDF、DOCX、XLSX、PPTX 和常见图片；上传走 `/api/upload/file`（`X-Purpose: chat`），文本/文档由 `doc_extract.py` 提取后作为不可信资料交给模型；旧版 `.doc/.xls/.ppt` 会提示另存为新格式。图片默认交给 **DeepSeek deepseek-flash 的原生视觉**（`vision_provider=deepseek`，需 DeepSeek Key 且有赞助/站长权限）；纯文本 GLM 模型不会收到图片块。站长也可在 AI 设置配置 GLM 视觉模型（如 `glm-4.6v-flash`）；没有视觉权限时只能文字描述。

### AI 学习画像 / 今日推荐

- `db.profile_stats(uid)` 全部用本地 SQL 聚合：`review_logs` / `daily_answers` / `ai_usage` / `focus_sessions` / `points_ledger` / `flashcards`。
  产出 `daily`、`flash_due`、`weak_cards`、`wrong_daily`、`active_hours`、`peak_hour`、`wrong_kinds`、`focus`、`ai`、`last7`。
- 只把**聚合结果**交给 `ai_tools.profile_review()`（不是原始流水），模型只回 `{summary, next}`。
- 结果存 `user_ai_profile(uid, period='day:YYYY-MM-DD', data)`，按天缓存；`GET /api/me/ai-profile` 读缓存，`POST /api/me/ai-profile/refresh` 强制重生（普通用户每天 2 次、赞助/站长 10 次，持久化到 `user_profile_quota`）。
- `profile_stats` 有 `(uid, date)` / `(uid, startedAt)` / `(uid, createdAt)` / `(uid, day)` 索引；首页推荐按天缓存到 `user_daily_picks`。
- 首页「今日推荐」卡由 `today` 字段渲染（复习 X 张 + 做 1 道变式题 + 看 1 篇相关帖）。
- 后台 AI 面板另有缓存命中率（`ai_cache_stats`）。

### AI 智能组卷 / 错题重练

- 本地先筛：`quiz_bank`（同知识点已有题）+ `daily_challenges` + 到期 `flashcards`；AI 只负责**补题**（`ai_tools.paper_questions`）和排序。
- `POST /api/quiz/generate` 生成（响应不含答案/解析）；`POST /api/quiz/save` 只从服务端缓存按 topic + count 取题、校验选项/答案下标后存 `quiz_papers`；`POST /api/quiz/submit` 只按 paper id 查服务端答案批改，客户端不能改题/答案：
  算分、错题**自动进 `flashcards`**（按 uid + 题目文本去重）、正确率写周报。
- 缓存：`ai_cache` key = `paper|uid|topic|count`，TTL 24h，同一用户同一知识点 24h 内不重复生成。

### AI 代码沙盒报错解释

- `buildSandboxDoc()` 在沙盒脚本里注入 `console.error` / `window.onerror` 的捕获，用 `parent.postMessage({__codeErr}, '*')` 上报
  （iframe 是 opaque origin，不能读它的 DOM）。
- 父页面 `toggleRun()` 监听 message，出现错误就在预览条上显示「🤖 AI 解释报错」按钮。
- `POST /api/ai/code-error`（仅登录用户）把代码 + 错误发给 GLM，返回 `{cause, fix, code}`；
  缓存 key = 代码 hash + 错误文本 hash。固定走 GLM，不用 DeepSeek。
- 每天次数受 `TOOL_RATE_MAX['code_error']` 限流；代码 ≤ 12000 字符、错误 ≤ 3000 字符。
- 父页面校验 `ev.source === iframe.contentWindow` 且 `ev.origin === 'null'`、只接受纯对象里的字符串 `__codeErr`。

### AI 帖子自动标签 + 知识点

- `POST /api/ai/post-tags`：先看帖子已有标签，用本地关键词匹配；匹配不到再调 GLM 输出 `{tags, concepts}`。
- `concepts` 写 `post_concepts(postId, concept)`，供知识图谱 / RAG / 推荐复用（`post_concepts_search`）。
- 按内容指纹缓存：`ai_cache` key = `tags|postId|fingerprint`；已有标签时不调模型；帖子标题/正文/标签一变就 `post_concepts_drop` + `ai_cache_drop_post` 清旧数据。知识点按 `(postId, concept)` 主键去重，按 casefold 归并，忽略重复项。
- 仅帖子作者或管理员可触发。

### AI 作文 / 答案批改

- `POST /api/ai/feedback`（登录 + 限流）调 `ai_tools.essay_feedback()`，返回 `{structure, evidence, language, improved}`。
- 限制：文字 20 字以上、最多 4000 字；结果存 `ai_feedback(uid, hash, data)`，按 `uid + 内容 hash` 缓存。

### AI 学习路线图

- `POST /api/roadmaps` 输入目标 + 天数，调 `ai_tools.study_roadmap()` 输出 4 周 `weeks[{week, theme, tasks[], posts[]}]`；
  站内相关帖只从候选 id 里挑。
- 存 `study_roadmaps(id, uid, goal, weeks, done)`；`POST /api/roadmaps/toggle` 打勾/取消一步（`done` 是步骤下标数组）；
  `POST /api/roadmaps/delete` 删除。

### 学习系统（SM-2）

- 单词卡 `word_cards`、课文卡 `text_cards`、错题卡 `flashcards` 三套表，字段一致（`interval` / `ease_factor` / `reps` / `lapses` / `next_review_at`）。
- `sm2(interval, ease, reps, quality)`：q<3 重置回 1 天、reps 归 0；`ease_factor` 按 SM-2 公式更新，下限 1.3。
- 复习一次写 `review_logs`；`due` 判断 `next_review_at <= now`。番茄钟的时长**服务端按 `startedAt` 现算**，客户端改时间没用。

### 赞助与额度

- 赞助记录在 `sponsors`（`total_yuan > 0` 即永久有效），申请记录在 `sponsor_claims`（金额 + 微信交易单号）。
- 用户提交申请 → 站长得通知 → 核对后「通过」写入 `sponsors` / 「驳回」。
- 免费版每天：5000 tokens、30 轮对话、联网 10 次（`ai_usage` / `ai_chat_turns` / `ai_web_searches` 分表计天）。

### GitHub 集成

- `github_data.fetch()` 抓用户 + 仓库 + 公开事件 → 6 小时缓存（`data/github_cache.json`）。
- 仓库摘要卡：`repos()` 取最近 6 个仓库 + README 前 2000 字 → GLM 60 字简介 → 存 `github_cache`，指纹 = 仓库名 + star 数 + 描述，24h TTL。

### 前端（单文件 SPA）

- 所有视图在 `forum.html` 里用 `<section class="view" id="view-xxx">`，`show(view)` 切 `.active` 类。
- 没有框架：状态放在 `state` 对象，渲染用模板字符串 + `escHtml`，请求统一 `api()`（自动带 token、401 处理）。
- 液态玻璃：`style.css` 的 `.glass` + `liquid-glass.js` 的 WebGL 折射（拿不到 WebGL2 就降级为普通毛玻璃）。
- PWA：`service-worker.js` 预缓存静态资源；改 CSS/JS 时要 bump `VERSION` 让浏览器换新。

---

## 技术栈

| 层 | 技术 |
|----|------|
| 后端 | Python 3 标准库（`http.server`） |
| 前端 | HTML / CSS / 原生 JavaScript（单文件 SPA） |
| 数据库 | SQLite（WAL 模式） |
| AI | 智谱 GLM / DeepSeek（均为云端） |
| 公式渲染 | KaTeX（本地内置，不走 CDN） |
| 内网穿透 | frp（可选） |

> 完整接口文档见 [API.md](API.md)。

**核心零 pip 依赖**：基础运行只需标准库（前端资源全部内置在 `vendor/`）；若要在 AI 对话里解析 PDF/DOCX/XLSX/PPTX，请安装 `requirements-docs.txt`（用 `pip install -r requirements-docs.txt`，含 pypdf、python-docx、openpyxl、python-pptx、Pillow）。未安装时该类型上传会返回清晰的缺少依赖提示，文本/代码附件不受影响。
（KaTeX / highlight.js / Mermaid），Markdown 渲染器手写，HTTP 服务用标准库。

但「下载下来就能跑」还需要仓库之外的东西：

| 需要什么 | 用于 | 仓库里有吗 |
|----------|------|------------|
| Python 3.9+ | 运行后端 | 没有，自己装 |
| AI API Key | AI 功能（可选） | 没有，自己申请（`ai_config.example.json` 是模板） |
| frp | 公网访问（可选） | 没有，独立程序 |
| `data/` `uploads/` | 用户数据 | 没有，首次运行自动创建 |

---

## 架构

单进程，六个分层：

| 层 | 文件 | 职责 |
|----|------|------|
| HTTP | `serve.py` | 路由、gzip、ETag/304、静态白名单、上传、SSE |
| 领域 | `forum.py`、`accounts.py`、`attachments.py` | 帖子、用户、文件处理 |
| 数据 | `db.py` | SQLite 访问、迁移、事务 |
| AI | `ai_summary.py`、`ai_tools.py`、`ai_tutor.py`、`ai365.py`、`rag.py`、`mindmap.py` | 模型调用、工具、对话、检索 |
| 安全 | `ai_guard.py`、`content_policy.py` | 词表过滤、AI 审核、结构检查 |
| 支撑 | `web_search.py`、`github_data.py`、`billing.py`、`colorlog.py`、`launch.py` | 联网检索、GitHub、赞助结算、日志、启动器 |

```
VLSH/
├── forum.html          前端（单文件 SPA：所有视图、样式引用和客户端逻辑）
├── style.css           样式（含液态玻璃主题与降级）
├── liquid-glass.js     液态玻璃 WebGL 效果
├── service-worker.js   PWA 离线缓存
├── manifest.json       PWA 清单
├── serve.py            HTTP 服务与路由
├── db.py               SQLite 数据层
├── forum.py            帖子与留言
├── accounts.py         账号与鉴权
├── oauth.py            GitHub OAuth
├── billing.py          赞助 / 配额
├── github_data.py      GitHub 数据抓取与缓存
├── ai_*.py             AI 功能（摘要、工具、助手、审核）
├── mindmap.py          知识脑图
├── rag.py              站内检索
├── web_search.py       联网检索
├── attachments.py      上传校验与存储
├── launch.py / .start.*  多平台启动入口
├── tests/              49 个自测套件
├── tools/              开发工具（推送、打包、清理、迁移）
├── assets/             图标、品牌矢量素材、本地字体
├── vendor/             第三方库（KaTeX、highlight.js、Mermaid）
├── data/               SQLite 数据库 + OAuth 配置（git 忽略）
├── uploads/            用户上传的媒体（git 忽略）
└── ai_config.json      AI 密钥（git 忽略）
```

**代码规模：** 后端 26 个根级 `.py` 文件 / 20,348 行（含新增模块），前端 `forum.html` 12,318 行，
测试 50 个套件 / 10,893 行（`tests/`）。

### 模块职责速查

| 模块 | 行数 | 干什么 |
|------|------|--------|
| `serve.py` | ~6,062 | HTTP 服务、路由表（180 个 `@route`）、鉴权、gzip/ETag、SSE、静态白名单、IPv4+IPv6 回环监听 |
| `db.py` | ~5,113 | 所有 SQLite 读写（187 个函数）：帖子/回复/用户数据/缓存/SRS/积分/徽章/赞助/每日一题/洞察/版本/合集/关注/Token |
| `accounts.py` | ~1,200 | 账号库 users.json、密码哈希、token、邮箱验证码、管理员角色、资料设置 |
| `ai_summary.py` | ~670 | 模型调用层（GLM/DeepSeek）、限流、provider 清单、DeepSeek 联网搜索 |
| `ai_tools.py` | ~716 | 帖子级工具：出题、复习卡、关键词、相关推荐、翻译、查词、变式题、例句 |
| `ai_tutor.py` | ~246 | AI Pro+ 对话：系统提示词、苏格拉底模式、历史裁剪、频率限制 |
| `billing.py` | ~642 | 赞助 / 额度 / 申请审核 / 用量统计 |
| `oauth.py` | ~315 | GitHub OAuth 授权码流程、回调、绑定 |
| `github_data.py` | ~317 | GitHub 抓取 + 6h/24h 缓存、仓库摘要 |
| `attachments.py` | ~319 | 上传保存、类型嗅探、文本附件抽取、临时文件清理 |
| `forum.py` | ~558 | 帖子 / 回复领域逻辑、24 个分类、标签 |
| `rag.py` / `web_search.py` | ~247 / ~329 | 站内检索 / 联网检索（固定域名） |
| `mindmap.py` | ~261 | 帖子结构 → Mermaid 脑图 |
| `ai365.py` | ~466 | AI Pro+ 扩展工具：学习计划、错题分析、概念对比、写作润色 |
| `ai_guard.py` / `content_policy.py` | ~218 / ~79 | 内容审核：AI 判断 + 词表 |
| `launch.py` | ~175 | 多平台启动：找解释器、端口检查、启动 serve.py |
| `forum.html` / `style.css` / `liquid-glass.js` | 12,318 / — / — | 前端 SPA + 样式 + 液态玻璃 WebGL |
| `web_feeds.py` / `export_data.py` / `revisions.py` / `backup.py` | 新增 | RSS/Atom/Webhook、个人导出/合集/关注/PAT/AST、版本 Diff、在线一致性备份、定时调度与恢复 |

---

## 数据模型

SQLite，WAL 模式，数据库在 `VLSH/data/forum.db`（git 忽略）。**49 张表**（含 7 张扩展工具表，不含 `sqlite_sequence` 与 FTS 内部 shadow 表），按用途分：

| 组 | 表 | 用途 |
|----|----|------|
| 内容 | `posts` `replies` `reply_votes` `bookmarks` | 帖子 / 回复 / 赞踩 / 收藏 |
| 帖子搜索 | `posts_fts`（FTS5 虚拟表） | 分词索引，中文按二元切词 |
| 帖子知识点 | `post_concepts` | 帖子 → 知识点，供图谱 / RAG / 推荐复用 |
| 账号数据 | `points_ledger` `checkins` `badges` `tasks` `balances` `shop_purchases` | 积分流水、签到、徽章、任务、商店 |
| 学习 | `word_cards` `text_cards` `flashcards` `review_logs` `quiz_bank` | 三套 SRS 卡 + 复习日志 + 变式题库 |
| 组卷 | `quiz_papers` | 一份卷子一行（题目/答案/分数） |
| 每日一题 | `daily_challenges` `daily_answers` | 按 `(date, grade)` 存题与作答 |
| AI | `ai_cache` `ai_usage` `ai_chat_turns` `ai_web_searches` `chat_sessions` `chat_messages` | 统一缓存、用量、对话、搜索次数 |
| 画像 / 批改 | `user_ai_profile` `ai_feedback` `study_roadmaps` `user_profile_quota` `user_daily_picks` | 学习画像、作文批改、学习路线图、刷新配额、按天推荐缓存 |
| 赞助 | `subscriptions` `sponsors` `sponsor_claims` | 订阅/赞助记录/申请 |
| 外部缓存 | `word_cache` `github_cache` | 单词例句 / 仓库摘要（按 key 缓存） |
| 其它 | `notifications` `meta` `mindmaps` `focus_sessions` … | 通知、键值元数据、脑图、番茄钟 |

**迁移方式**：`CREATE TABLE IF NOT EXISTS` 只建新表；老库缺列由 `_migrate(conn)` 用
`PRAGMA table_info` 检查后 `ALTER TABLE ADD COLUMN` 补上（如 `ai_cache.expiresAt`、
`flashcards.variant_of`、`quiz_papers.cardAdded`）；`_daily_tables(conn)` 重建每日表；
`posts_fts` 在空库由 `init()` 一次建好。WAL 备份用 `db.backup_to()`（SQLite backup API 到临时文件再原子替换），
**不要直接复制正在写的 forum.db**，否则可能丢掉 WAL 里的最新提交。

**数据目录**：`db.DATA_DIR` 默认 `VLSH/data`；账号库由 `accounts.py` 自动算（仓库上一级的 `data/users.json`），
搬家只移动目录即可。

---

## 运行机制

### 端口与监听

- 固定 **8921**，`pick_port()` 发现被占用就直接报错退出（frp 指向固定端口）。
- 同时起两个回环监听：`127.0.0.1:8921` 和 `::1:8921`（`_IPv6LoopbackHTTPServer`，只绑回环，
  不暴露局域网；拿不到 IPv6 就跳过）。外网入口由 frp 隧道提供。

### 启动流程

1. `launch.py`（各平台脚本都调它）选解释器 → 调 `.start.py` / `serve.py`。
2. `serve.py`：初始化目录、`db.init()`（建表 + `_migrate`）、加载配置和账号、起 HTTP 线程。
3. 终端横幅打印访问地址、账号数、AI 配置状态；输入 `stop` 可停止。

### 请求处理

- 每个请求在独立线程里处理（`ThreadingHTTPServer`）。
- 错误统一 `{ok: false, error}`；服务端 500 会打印 traceback。
- SSE 流式（`/api/chat/stream`）：`Content-Type: text/event-stream` + `Connection: close`（无 Content-Length，靠关连接结束流）。
- 缓存头：静态资源带 ETag/304；`forum.html` 走 network-first，其它静态资源由 service-worker 按 `VERSION` 缓存。

### 后台任务

没有定时器。所有「到期」都是**懒过期**：读的时候检查（置顶到期、发光到期、AI 缓存 TTL、admin token 过期）。
临时上传文件在启动时由 `attachments.sweep_temp()` 清理超过 1 小时的残留；`db.backup_to()` 可用于在线一致性备份。

### 资源上限与限流

新 AI 功能各有独立桶：`profile_review` / `paper_questions` / `code_error` / `post_tags` / `essay_feedback` / `study_roadmap`（每用户每分钟计数，赞助/站长不限频率但仍受日配额约束）。
画像刷新按天持久化：普通用户 2 次、赞助/站长 10 次（`user_profile_quota`）；失败不计次。首页今日推荐按天写 `user_daily_picks`，避免每次重跑聚合 SQL。
代码错误：代码 ≤ 12000 字、错误 ≤ 3000 字（≥ 超限 413 拒绝），缓存 24h 且只给本人使用，不打印源码内容。
作文 ≤ 4000 字、至少 20 字；学习目标 ≤ 200 字。

---

## 安全设计

| 风险 | 防护 |
|------|------|
| 源码泄漏 | 静态服务用扩展名白名单，且**不回落**到父类处理器，`.py` / `.json` / `.db` 拿不到 |
| 内容 XSS | Markdown 渲染器**先转义再解析**，不存在裸 HTML |
| 上传导致存储型 XSS | 文件一律 `Content-Disposition: attachment`，上传的 HTML 永不执行 |
| 代码沙盒逃逸 | `iframe sandbox="allow-scripts allow-modals"`，**绝不**加 `allow-same-origin` |
| 路径穿越 | 每个静态请求做 `realpath` 包含性检查 |
| SSRF | 联网搜索只请求固定域名，**没有**「传个 URL 就去抓」的函数 |
| 提示词注入 | 搜索结果标注为不可信资料，并要求模型不执行其中指令 |
| 凭据泄漏 | API Key 在离开服务端前脱敏 |
| 组卷答案 | 答案只在服务端（`quiz_papers.questions`），API 返回和列表都去掉 `answer`/`explain`；提交按 id 查服务端答案，重复提交拒绝 |
| 路线图进度 | toggle 在 SQL 里按 `uid` 限定，只接受该路线图有效步骤下标；站内链接渲染前正则校验 `p_...` |
| 模型输出 | JSON 统一走 `parse_json_retry`：最多 2 次调用（1 次重试 + 0.25s 退避），失败回退已有错题或报错 |

**后台密钥与验证码：** 首次启动时若没有 `admin_key.json`，由 `accounts.ensure_owner_key()` 随机生成并只在服务器日志打印一次；文件缺失时后台解锁会拒绝，不会回退任何默认值。验证码发送对同一邮箱和同一 IP 各做每分钟 1 次、每日上限（邮箱 5 次、IP 30 次）；同一验证码错误 5 次作废；过期验证码和 24 小时前的发送记录自动清理。

**内容审核三道防线：** 词表拦截 → AI 判断 → 结构检查（防纯链接、重复灌水、无意义字符）。
论坛严格只聊学习，闲聊和娱乐会被拒绝。

---

## 三方登录

复制 `data/oauth.json.example` 为 `data/oauth.json` 并填 key：

```json
{
  "baseUrl": "https://你的域名",
  "github": {"clientId": "...", "clientSecret": "..."}
}
```

GitHub OAuth App 在 <https://github.com/settings/developers> 新建，回调填
`<baseUrl>/api/oauth/github/callback`。免费，几分钟配好。

- 没填 key 时登录页**不显示按钮**
- `baseUrl` 用于反向代理后面的回调地址拼接；留空则用请求的 Host 拼
- 首次 GitHub 登录会进「补充资料」页自己设用户名和密码（不直接拿 GitHub 昵称建号）
- 微信 / QQ 登录曾实现过，但需要企业主体 + 备案域名才能拿凭证，所以删掉了

---

## 开发指南

### 常见改动流程

1. **改后端**：在 `serve.py` 加 `@route`，业务逻辑放对应模块（数据放 `db.py`）。
2. **改前端**：`forum.html`（单文件 SPA）—— 视图用 `<section class="view" id="view-xxx">`，渲染用 `escHtml` 转义。
3. **改样式**：`style.css`；改了 CSS/JS **必须把 `service-worker.js` 的 `VERSION` 加一**，否则浏览器继续用旧缓存。
4. **跑测试**：起服务（`ASS_TEST_MODE=1`）后 `python tests/selftest_xxx.py`；改完数据用
   `python tools/cleanup_test_data.py --apply` 清理测试账号（默认 dry-run，只删已知测试前缀）。
5. **提交推送**：`python tools/push.py "说明"` —— 自动重试并拦截敏感文件，**不要裸 `git push`**。

### 测试账号约定

测试脚本注册的账号都用固定前缀（`t_` `pol_` `img_` `e2e` `own_` `ui_` `key_` `ow_` `n_` …）。
清理脚本 `TEST_PREFIXES` 里列了全部前缀 —— **只能按前缀删**，绝不按白名单删账号（真实账号必须保留）。

### 新增一个 AI 工具的套路

1. `ai_tools.py` 写 prompt + 解析函数（如 `variant()` / `word_example()`），输出严格 JSON。
2. `serve.py` 加路由：登录 → 能力检查 → 限流（`rate_limited_tool`）→ 调模型 → 写缓存。
3. 缓存：帖子级用 `ai_cache`（key 带内容指纹）；独立的用专表（`quiz_bank` / `word_cache` / `github_cache`）。
4. `forum.html` 加 UI + `api('/api/...')` 调用；改完 bump service-worker `VERSION`。
5. 加测试（`tests/selftest_*.py`），跑 `cleanup_test_data.py --apply`。

### 目录约定

| 目录 | 是否进仓库 | 说明 |
|------|-----------|------|
| `data/` | 否（git 忽略） | `forum.db`、`oauth.json`、`github_cache.json` |
| `uploads/` | 否 | 用户上传的图片/视频/附件 |
| `VLSH/../ai_config.json` | 否 | AI Key（在项目上一级，永不提交） |
| `admins.json` | 否 | 管理员名单 |
| `assets/` | 是 | 图标（favicon、PWA 图标）、品牌矢量素材（`brand/`）、本地字体与许可（`fonts/`） |
| `vendor/` | 是 | KaTeX、highlight.js、Mermaid（离线用） |
| `tests/` | 是 | 49 个自测套件（共 10,498 行） |
| `tools/` | 是 | 推送、打包、清理、迁移等开发工具 |

### 代码风格

- Python 只用标准库；无类型注解要求；中文注释解释「为什么」，不是「是什么」。
- 前端：原生 JS，ES2020 左右；不引构建工具；CSS 全部在 `style.css`。
- 改完一处别忘同步「英文 README」（`README.md`）和「中文 README」（`README.zh-CN.md`）。

---

## 测试

50 个测试套件（新增 `selftest_product_tools.py` 隔离数据库回归，覆盖九项工具及备份调度/恢复）：

```bash
python tests/selftest.py              # 核心冒烟
python tests/selftest_stream.py       # 流式对话
python tests/selftest_web.py          # 联网检索安全
python tests/selftest_grade.py        # 学习计划学段匹配
python tools/cleanup_test_data.py --apply   # 清理测试账号（默认 dry-run）
```

大部分套件需要 `http://127.0.0.1:8921` 上有服务在跑；可用 `ASS_BASE` 指向别处。

---

## 状态

> **Beta（公测）** —— 正在积极开发中。功能可能变动，也可能存在 bug。

---

## 已知限制

- **只有 `.启动论坛.bat` 是 Windows 专用的** —— 其余入口跨平台
- **单进程单端口** —— 没有内置 TLS，也没有多进程模式
- **DeepSeek 只有云端且要赞助** —— 需要 Key，只有赞助用户（和站长/管理员）能用
- **联网搜索只有一种来源** —— DeepSeek 的 `deepseek_web_search`，赞助用户每天 10 次
- **检索是关键词匹配，不是向量** —— 几千帖没问题，百万级不行
- **命中片段只定位到段落，不定位到行** —— 代码块内命中时摘录回退到附近正文
- **没有安装包和容器镜像** —— 安装方式就是「有 Python，跑启动脚本」
- **AI 功能受免费额度和失败重试上限限制** —— 非 JSON 最多重试 1 次（共 2 次），429 立即停止

---

## 许可证

[GNU AGPL-3.0](./LICENSE)

选 AGPL 而不是宽松许可证是有意的：如果你把修改版的 VLSH 作为公开服务运行，
你需要公开你的改动。

---

## 作者

**AnxueP**（AxP Studio）

---

## 致谢

### 品牌

VLSH 的视觉识别——带四角星芒的 V 字母徽标、**VLSH** 字标、横版组合标识，
以及「夜墨紫」配色——是由 **AxpStudios** 为 VLSH 原创设计的品牌资产。
矢量源文件位于 `assets/brand/`，favicon、PWA 图标与 Apple 触控图标均由同一徽标生成。

顶栏字体使用 **Outfit** 与 **Manrope**（SIL Open Font License 1.1），
已子集化到拉丁字符并随 `assets/fonts/` 本地自托管，许可文本一并附上，
运行时不请求任何字体 CDN。

### 液态玻璃 / Liquid Glass

本项目的「液态玻璃」效果**基于 XG 提供的 HTML 文件改写**。感谢 XG 的分享。

具体沿用了原实现的这几部分：

- **超椭圆（squircle）有符号距离函数** —— `sdSuperellipse(p, n, r)`
- **指数衰减折射曲线** —— `fRefr(x) = 1 - b·(c·e)^(-d·x - a)`，四个参数控制起点、幅度、基底和衰减
- **可分离高斯模糊** —— 横纵两趟，7 次采样
- **七种抖动掩码**与惩罚评分

VLSH 里做的改动：

- 从 17 个可调参数裁到 3 个（模糊强度、折射强度、边缘高光）
- 去掉拖动、缩放、背景选择等实验台交互
- 尺寸改为跟随容器，不再响应鼠标
- 背景从报纸改为低频渐变
- 拿不到 WebGL2 时静默降级

### 第三方组件

- 公式渲染：[KaTeX](https://github.com/KaTeX/KaTeX)（MIT），本地内置
- 代码高亮：[highlight.js](https://highlightjs.org/)（BSD-3-Clause），本地内置
- 流程图：[Mermaid](https://mermaid.js.org/)（MIT），本地内置
- AI：[智谱 GLM](https://open.bigmodel.cn/) 与 [DeepSeek](https://www.deepseek.com/)
- 联网搜索：DeepSeek 的 `deepseek_web_search` 服务端工具
- 感谢参与测试和反馈问题的每一个人
