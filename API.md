# API 参考

VLSH 的 HTTP 接口。全部挂在同一个端口上（默认 **8921**），
请求和响应都是 JSON，字段名用 camelCase。

> 主要路由对照 `serve.py` 维护，不代表完整 OpenAPI 契约。`_ROUTES` 注册 180 个处理器（含页面与 API，不含仅存在于运行期映射表的接口）；新增或更改接口时请核对实际路由和请求结构。

---

## 约定

### 响应格式

成功：

```json
{ "ok": true, "...": "各接口自己的字段" }
```

失败：

```json
{ "ok": false, "error": "人类可读的原因" }
```

HTTP 状态码会跟着变（400 参数错、401 未登录、403 无权限、404 不存在、
429 限流、502 上游失败），但**判断成功一定要看 `ok` 字段**，
不要只看状态码。

### 认证

登录后拿到 `token`，之后每个请求带上：

```
Authorization: Bearer <token>
```

文档里每个接口标了三种认证要求：

| 标记 | 含义 |
|------|------|
| — | 不用登录 |
| **可选登录** | 不登录也能调，但登录后返回更多内容（比如是否已收藏） |
| **需登录** | 没有有效 token 直接 401 |

### AI 接口

标了 **AI** 的接口会调用大模型，需要先在后台配置 Key。
标了 **限流** 的额外受「每分钟 N 次」限制，超了返回 429，等几十秒再来。

---

## 目录

- [站点与检索](#站点与检索) — `/api/site` `/api/posts` `/api/post` `/api/graph`
- [账号](#账号) — `/api/auth/*`
- [个人](#个人) — `/api/me/*` `/api/bookmark` `/api/points`
- [留言与投票](#留言与投票) — `/api/replies` `/api/reply/vote`
- [AI](#ai) — `/api/ai/*` `/api/chat/*`
- [每日一题](#每日一题) — `/api/daily/*`
- [记忆：错题本 / 单词 / 课文](#记忆错题本--单词--课文)
- [专注与任务](#专注与任务) — `/api/focus/*` `/api/tasks` `/api/task/*`
- [积分商店](#积分商店) — `/api/shop/*`
- [签到与徽章](#签到与徽章) — `/api/checkin` `/api/user/badges`
- [通知](#通知) — `/api/notifications/*`
- [GitHub](#github) — `/api/github/*`
- [上传](#上传) — `/api/upload/*` `/api/file/*` `/uploads/*`
- [管理后台](#管理后台) — `/api/admin/*`

---

## 站点与检索

### `GET /api/site`

首页要的全部汇总：帖子数、留言数、作者数、活跃数、热门标签、分类列表。

```json
{
  "ok": true,
  "posts": 14,
  "replies": 0,
  "authors": 3,
  "activeWeek": 14,
  "hotTags": [{ "tag": "学习方法", "count": 2 }],
  "categories": [{ "id": "math", "name": "数学" }],
  "categoryCounts": { "math": 2, "cs": 5 }
}
```

### `GET /api/posts`

帖子列表，支持搜索、筛选、排序、分页。

| 参数 | 类型 | 默认 | 说明 |
|------|------|------|------|
| `q` | string | — | 全文检索（标题 + 正文 + 标签 + 作者），中文按二元组切分 |
| `category` | string | — | 分类 id |
| `tag` | string | — | 标签名 |
| `author` | string | — | 作者名 |
| `page` | int | 1 | 页码 |
| `size` | int | 20 | 每页条数（上限 100） |
| `sort` | string | `active` | `active` 最近活跃 / `new` 最新 / `hot` 最热 |

返回里 `excerpt` 是**清洗过**的摘要（代码块、表格分隔、Markdown 符号都去掉了）。

带 `q` 时，摘要会**从命中位置切**而不是从正文开头切（前面补省略号），并额外返回三个命中信号：

| 字段 | 类型 | 说明 |
|------|------|------|
| `hitTitle` | bool | 标题里有没有这个词 —— 最强的相关信号 |
| `hitCount` | int | 正文里出现几次（大小写不敏感） |
| `hitInCode` | bool | 命中点只在代码块里，摘录因为清洗掉代码而看不到它 |

不带 `q` 时这三个字段恒为 `false` / `0` / `false`，前端据此不显示徽章。

```json
{
  "ok": true, "total": 14, "pages": 1, "page": 1,
  "posts": [{
    "id": "p_211e0...", "title": "[示例] 导数...", "excerpt": "很多人第一次学导数...",
    "category": "math", "tags": ["导数"], "name": "示例内容",
    "createdAt": 1796634105, "replyCount": 0, "pinned": false, "pinnedUntil": 0
  }]
}
```

### `GET /api/post`

单篇详情。**可选登录** —— 登录后会多返回 `mine`（是否自己的）和 `bookmarked`。

| 参数 | 说明 |
|------|------|
| `id` | 帖子 id |

### `POST /api/post` — **需登录**

发帖。会走**内容审核**（词表 + AI），不合规返回 400 并说明哪一条。

| 字段 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `title` | string | ✓ | 标题，1–100 字 |
| `body` | string | ✓ | 正文，支持 Markdown / 公式 / 代码块 / Mermaid |
| `category` | string | | 分类 id，默认 `general` |
| `tags` | string[] | | 最多 5 个 |
| `images` / `videos` / `files` | array | | 先走上传接口拿到的元数据 |
| `kind` | string | | `discuss` 讨论 / `note` 笔记 / `question` 提问 |

### `POST /api/post/update` — **需登录**

改帖。只有作者或管理员能改。传 `backstage: true` 表示后台改动（不触发审核重跑）。

### `DELETE /api/post` — **需登录**

删帖。级联删掉它的留言、附件引用、收藏、通知。

### `POST /api/post/accept` / `POST /api/post/unaccept` — **需登录**

把某条留言标记为「已解决」/ 取消。只有提问者能操作。

| 字段 | 说明 |
|------|------|
| `postId` | 帖子 id |
| `replyId` | 留言 id（accept 需要） |

### `GET /api/graph`

关联图谱数据：帖子 / 标签 / 作者 / 分类 的节点和边。

| 参数 | 默认 | 说明 |
|------|------|------|
| `minTag` | 1 | 标签至少出现几次才收进图 |
| `minAuthor` | 2 | 作者至少写几篇才收进图 |

```json
{
  "ok": true,
  "nodes": [{ "id": "t:导数", "label": "导数", "type": "tag", "weight": 1 }],
  "edges": [{ "source": "p:211e", "target": "t:导数", "weight": 1 }],
  "stats": { "nodes": 54, "edges": 110, "byType": { "post": 14, "tag": 35 } }
}
```

节点 `type`：`post` / `tag` / `author` / `category`。

---

## 账号

### `POST /api/auth/register`

| 字段 | 必填 | 说明 |
|------|------|------|
| `name` | ✓ | 用户名，2–20 位，中英文/数字/下划线。**含游戏相关词会被拒** |
| `password` | ✓ | 至少 6 位 |
| `email` | | 邮箱或手机号**至少填一个** |
| `phone` | | 11 位手机号 |
| `handle` | | 唯一用户名，@ 后面那个 |

返回 `{ ok, token, user }`。

### `POST /api/auth/login`

```json
{ "name": "用户名或邮箱或手机号", "password": "..." }
```

返回 `{ ok, token, user }`。

### `GET /api/oauth/providers`

哪些第三方平台配置好了。

```json
{
  "ok": true,
  "providers": [{"id": "github", "name": "GitHub"}],
  "all": [{"id": "github", "name": "GitHub"}]
}
```

`providers` 只含已填 key 的平台 —— 前端按它决定显示哪几个按钮。
`all` 是全部支持的平台。

### `GET /api/oauth/github/start`

`302` 跳转到平台授权页。`provider` 目前只支持 `github`。

### `GET /api/oauth/github/callback`

平台回调。三种结局都是 `302`：

| 参数 | 含义 |
|------|------|
| `?oauth_token=xxx` | 已绑定，登录成功 |
| `?oauth_bind=yyy&oauth_provider=github&oauth_name=建议名` | 未绑定，需补充资料 |
| `?oauth_error=说明` | 失败（state 校验 / 平台拒绝 / 网络错误） |

### `POST /api/oauth/bind`

用挂起的第三方身份建号。

| 参数 | 类型 | 说明 |
|------|------|------|
| `bindToken` | string | 回调给的 `oauth_bind`，15 分钟有效，只能用一次 |
| `name` | string | 用户名，走与注册相同的校验 |
| `password` | string | 至少 6 位 |
| `handle` | string | 可选，留空自动生成 |

### `POST /api/oauth/unbind`

解绑（需登录）。参数 `provider`。唯一登录方式不允许解绑，返回 400。

### `POST /api/auth/checkhandle`

检查 handle 是否可用。**可选登录**。

### `POST /api/auth/suggest`

用户名被占用时给建议。

### `POST /api/auth/logout`

登出，让 token 失效。

### `POST /api/auth/forgot` / `POST /api/auth/reset`

找回密码。`forgot` 传 `email`，配了 SMTP 就发信，没配就直接返回重置码；
`reset` 传 `email` + `code` + `password`。

### `GET /api/auth/me` — **可选登录**

当前登录用户的信息。没登录返回 `{ ok: true, user: null }`。

---

## 个人

### `GET /api/me/stats` — **需登录**

我的发帖数、留言数、注册时间。

### `GET /api/me/bookmarks` — **需登录**

我的收藏列表。

### `POST /api/me/profile` — **需登录**

改头像、简介、主题（`light` / `dark` / `auto`）。

### `POST /api/me/rename` — **需登录**

改显示名。旧帖子的作者名会跟着变。

| 字段 | 说明 |
|------|------|
| `name` | 新名字 |

### `POST /api/me/handle` — **需登录**

改 handle（@ 用户名）。

### `POST /api/me/password` — **需登录**

改密码，要传 `current` 和 `new`。

### `GET` / `POST /api/me/ai-provider` — **需登录**

读/写「我用哪个 AI 后端」：`glm` 或 `deepseek`。DeepSeek 需赞助（站长与管理员例外），未授权选择返回 403。`/api/ai/status` 只返回 GLM-4.7-Flash、DeepSeek V4.1-Flash 的 `available`、`reason`、模型名与脱敏提示，不返回密钥。历史偏好归位到默认模型；其他渠道拒绝。

### `POST /api/bookmark` — **需登录**

收藏 / 取消收藏。

```json
{ "postId": "p_211e", "on": true }
```

### `GET /api/points` — **需登录**

我的积分余额和流水。

### `POST /api/points/glow` — **需登录**

给自己的帖子买「发光」效果，扣积分。

| 字段 | 说明 |
|------|------|
| `postId` | 帖子 id |

---

## 留言与投票

### `GET /api/replies`

某篇帖子的留言。**可选登录**（登录后带出「我赞过哪些」）。

| 参数 | 说明 |
|------|------|
| `id` | 帖子 id |

### `POST /api/replies` — **需登录**

发留言。同样走内容审核。

| 字段 | 必填 |
|------|------|
| `id` | ✓ 帖子 id |
| `body` | ✓ |
| `images` / `videos` | |

### `DELETE /api/replies` — **需登录**

删留言。作者本人或管理员。已采用的留言不能删（先取消采纳）。

| 字段 | 说明 |
|------|------|
| `id` | 帖子 id |
| `rid` | 留言 id |

### `POST /api/reply/vote` — **需登录**

给留言点赞 / 点踩。

```json
{ "replyId": "r_xxx", "vote": 1 }
```

`vote`：`1` 赞 / `-1` 踩 / `0` 取消。

---

## AI

> 这一组需要先在后台配置 API Key。没配返回 503 `AI 功能未启用`。

### `GET /api/ai/status` — **可选登录**

AI 是否可用、当前后端、模型名。

### `GET /api/ai/cache-stats`

AI 结果缓存命中情况。

### `POST /api/ai/ask` — **需登录 · 限流**

自由问答，带 RAG（会先检索论坛里的相关帖子）。

```json
{ "q": "什么是导数" }
```

### `POST /api/ai/summarize` — **需登录**

给帖子生成摘要。

| 字段 | 说明 |
|------|------|
| `id` | 帖子 id（也可直接传 `title` + `body`） |
| `force` | 传 true 强制重新生成，忽略缓存 |

### `POST /api/ai/mindmap` — **需登录 · 限流**

从帖子生成 Mermaid 脑图。结果按帖子缓存。

```json
{ "id": "p_211e" }
```

返回：

```json
{
  "ok": true,
  "code": "flowchart TD\n    R[泰勒公式]\n    A[公式]\n    R --> A",
  "source": "ai",
  "cached": false,
  "note": ""
}
```

`source`：`ai` 模型生成 / `fallback` AI 不可用时按文章标题结构生成。
**返回的 `code` 已经过语法校验**，可以直接交给 mermaid 渲染。

### `POST /api/ai/code` — **需登录 · 限流**

结对编程：补全 / 审查 / 解释。

| 字段 | 说明 |
|------|------|
| `mode` | `complete` 补全 / `review` 审查 / `explain` 解释 |
| `code` | 代码，上限 20000 字符 |
| `lang` | 语言标识，如 `python` |

`complete` 模式返回**需要追加的代码**（不含用户已写的部分），已剥掉代码块包裹。

### 其他 AI 工具 — 全部 **需登录 · 限流**

| 接口 | 用途 | 主要字段 |
|------|------|----------|
| `POST /api/ai/refine` | 润色标题和正文 | `title` `body` |
| `POST /api/ai/polish` | 润色一段文字 | `text` `tone` |
| `POST /api/ai/translate` | 翻译 | `text` |
| `POST /api/ai/compare` | 对比两个概念 | `a` `b` `subject` |
| `POST /api/ai/diagnose` | 错题诊断 | `question` `mine` `right` |
| `POST /api/ai/plan` | 生成学习计划 | `goal` `days` `level` `grade` `web` |
| `POST /api/ai/plan/chunk` | 分段生成计划 | `goal` `total` `start` `count` |

### AI 对话

| 接口 | 认证 | 说明 |
|------|------|------|
| `GET /api/chat/sessions` | — | 我的会话列表 |
| `GET /api/chat/messages?id=` | — | 某个会话的消息 |
| `POST /api/chat/send` | 需登录 | 发一条并等回复（非流式） |
| `POST /api/chat/stream` | 需登录 · 限流 | **SSE 流式**回复 |
| `DELETE /api/chat/message?id=` | 需登录 | 删单条消息 |
| `DELETE /api/chat/session?id=` | 需登录 | 删整个会话 |

**流式接口注意**：`/api/chat/stream` 返回 `text/event-stream`，
并且响应头带 `Connection: close` —— 不关连接的话浏览器会一直挂着等。

---

## 个人扩展 API（API Key）

先登录网站在 AI Pro+ →「API 扩展」创建个人 Key。**只有创建时显示一次明文**；服务端仅保存摘要，可随时撤销。Key 用于 `Authorization: Bearer vls-…`（OpenAI）或 `x-api-key: vls-…`（Anthropic），不是站内会话令牌。

| 站点接口 | 认证 | 说明 |
|----------|------|------|
| `GET /api/me/ai-api` | 站内登录 | 当前 API 余额、Key 列表（不含明文）和最近用量 |
| `POST /api/me/ai-api/keys` | 站内登录 | `{name}` 生成 Key；明文仅此响应返回 |
| `POST /api/me/ai-api/keys/revoke` | 站内登录 | `{id}` 撤销自己的 Key；已撤销 Key 立即拒绝新请求 |

| 模型接口（文本生成，无工具调用） | 认证 | 说明 |
|--------------------------------------|------|------|
| `GET /v1/models` | API Key | 返回 `glm-4.7-flash`（GLM）和 `DeepSeek-V4.1-Flash`（DeepSeek）；Anthropic/OpenAI 协议仍使用 `/v1/messages`、`/v1/chat/completions` |
| `POST /v1/chat/completions` | OpenAI Bearer | `model` 为 `glm-4.7-flash` 或 `DeepSeek-V4.1-Flash`，`messages`；支持 `stream` |
| `POST /v1/messages` | Anthropic `x-api-key` | `model` 同样填 `glm-4.7-flash` 或 `DeepSeek-V4.1-Flash`；支持 `stream`。响应 `model` 是请求的显示名称，上游仍使用对应官方模型 |
| `POST /v1/messages/count_tokens` | API Key | 粗略输入 token 估算；不发起模型调用 |

示例（Base URL 为当前站点地址，Key 只放本机环境变量）：

```bash
curl -sS "$VLSH_BASE/v1/chat/completions" -H "Authorization: Bearer $VLSH_API_KEY" -H "Content-Type: application/json" -d '{"model":"glm-4.7-flash","messages":[{"role":"user","content":"解释二分查找"}],"max_tokens":128}'
```

- **余额独立**：现有赞助金额折算到个人 API 钱包，按**输入与输出同价**计费：GLM ¥0.02 / 百万 tokens，DeepSeek ¥0.12 / 百万 tokens。内部以微元记账，按整次请求四舍五入到微元；API 用量不计站内每日对话上限，也不会因向免费 GLM 降级而切换模型。上游失败或空回复回退本次预留，不产生模型扣费。
- 请求先按输入估算与 `max_tokens` 预留费用；结算按上游 usage 的输入/输出 token 数记录（若上游没给 usage，将按可见文本估算，不视为免费），计入该次实际用量与流水。普通用户余额不足返回 402；额度冻结、单次请求同一预留不可重复结算。
- 站长（`owner`）余额无限：`wallet.unlimited` 为 `true`，`wallet.available` 为 `unlimited`，即使赞助余额为零也不会被余额检查拦截。预留、实际用量和费用仍照常记录，页面的「已用」显示累计费用；负余额不会解锁普通用户，管理员和赞助者也不继承无限余额。
- 旧配置的 `deepseek-flash`、`claude-vlsh-deepseek` 等别名保留兼容，均归到 DeepSeek；不会调用 Claude。历史用量的 `model` 仍可能记录上游模型名 `deepseek-flash`。
- 请求 JSON 最大 512 KiB，消息文本、单次输出、模型与协议白名单均有独立校验；不支持工具、图片输入、任意系统级操作或自定义上游 URL。OpenAI SSE 结束发 `[DONE]`，Anthropic SSE 发 `message_stop`；可在浏览器/客户端开启流式文本。
- 计费与预留都在 SQLite 钱包中，在本机模拟上游做过回归；真实上游扣费与延迟以实际配置和调用时响应为准。不要将 API Key 写进文章、截图或提交到仓库。

## 每日一题

### `GET /api/daily`

今天的题（或指定 `date=YYYY-MM-DD`）。**可选登录**。

**答案不会下发**，除非你已经答过。

```json
{
  "ok": true,
  "date": "2026-12-07",
  "title": "元素周期表",
  "body": "下列哪种元素位于元素周期表的第二周期？",
  "options": ["A. 氢 (H)", "B. 氧 (O)", "C. 钠 (Na)", "D. 铝 (Al)"],
  "difficulty": "easy",
  "source": "ai",
  "mine": null,
  "streak": 0
}
```

答过之后会多返回 `answer`（正确选项下标）和 `explain`（解析）。

题目按日期缓存，一天只生成一次；第一个访问者触发，**不需要定时任务**。
AI 不可用时自动退回内置的 30 道题。

### `POST /api/daily/answer` — **需登录**

```json
{ "date": "2026-12-07", "choice": 1 }
```

返回 `{ correct, answer, explain, already, streak, points }`。

- **幂等**：同一天重复提交不会重复加分，返回第一次的结果，`already: true`
- 首次答对 +10 积分

### `GET /api/daily/board`

当天龙虎榜。

| 参数 | 说明 |
|------|------|
| `date` | 默认今天 |

---

## 记忆：错题本 / 单词 / 课文

三套系统都用 **SM-2 间隔重复**：忘了就重来，记得牢就拉长间隔。

### 错题本

| 接口 | 认证 | 字段 |
|------|------|------|
| `GET /api/flashcard/list` | 需登录 | — |
| `POST /api/flashcard/add` | 需登录 | `question` `answer` `postId` |
| `POST /api/flashcard/review` | 需登录 | `id` `quality`（0–5） |
| `POST /api/flashcard/delete` | 需登录 | `id` |

### 单词

| 接口 | 认证 | 字段 |
|------|------|------|
| `GET /api/word/list` | 需登录 | — |
| `POST /api/word/add` | 需登录 | `word` `meaning` `phonetic` `pos` `example` `book` |
| `POST /api/word/bulk` | 需登录 | `lines`（多行文本，一行一词）`book` |
| `POST /api/word/review` | 需登录 | `id` `quality` |
| `POST /api/word/delete` | 需登录 | `id` |

### 课文（语文 / 英语背诵）

| 接口 | 认证 | 字段 |
|------|------|------|
| `GET /api/text/list` | 需登录 | — |
| `POST /api/text/add` | 需登录 | `title` `body` `subject` `grade` `author` `hint` |
| `POST /api/text/review` | 需登录 | `id` `quality` |
| `POST /api/text/delete` | 需登录 | `id` |

### `GET /api/insights`

整站统计面板的全部数据，一次返回。

| 参数 | 类型 | 默认 | 说明 |
|------|------|------|------|
| `days` | int | 30 | 时间窗天数，夹在 7–180 |

不需要登录 —— 这是全站公开统计，不是私有数据。

返回字段：

| 字段 | 说明 |
|------|------|
| `kpi` | 全站总量：`posts` / `replies` / `users` / `tags` / `focusMinutes` / `reviews` / `points` / `checkins` |
| `window` | 同一批指标在时间窗内的增量 |
| `daily` | 每天 `{day, posts, replies, n}`，**已补零**，长度恒等于 `days` |
| `heat` | 每天 `{day, uv, n}` —— 活跃人数与操作次数 |
| `categories` | `[{key, n}]` 分类分布 |
| `studyKinds` | `[{key, n}]`，key 是 `word` / `text` / `flash` / `daily` |
| `postKinds` | `[{key, n}]`，key 是 `discuss` / `question` / `solved` |
| `topTags` | 标签 Top 12 |
| `topAuthors` | 发帖 Top 12，带 `uid` / `name` |
| `topPoints` / `topFocus` / `topReviews` | 积分 / 专注 / 复习 Top 8 |
| `recentPosts` | 最近活跃的 12 篇帖子 |

结果在服务端缓存 30 秒（键含 `days`，切范围不会串数据）。

### `GET /api/learning` — **需登录**

学习仪表盘：趋势、掌握度、弱点、学科拆解。

| 参数 | 默认 | 说明 |
|------|------|------|
| `days` | 30 | 趋势天数，7–180（超出会夹到边界） |

```json
{
  "ok": true,
  "streak": 2,
  "overview": { "reviewedToday": 0, "accuracy": 0, "due": 5 },
  "levels": {
    "word": { "mastered": 2, "learning": 2, "new": 1, "total": 5 },
    "text": { "mastered": 0, "learning": 0, "new": 0, "total": 0 },
    "flash": { "mastered": 0, "learning": 0, "new": 0, "total": 0 },
    "all": { "mastered": 2, "learning": 2, "new": 1, "total": 5 }
  },
  "trend": [{ "date": "2026-12-11", "count": 4, "correct": 4 }],
  "weak": [{ "kind": "word", "id": "w_x", "label": "vague",
             "reviews": 7, "correct": 4, "rate": 57.1, "interval": 8 }],
  "subjects": [{ "name": "单词 · 考研", "total": 5, "mastered": 2, "pct": 40 }]
}
```

**掌握度的分档依据**：SM-2 的 `interval`（下次复习间隔天数）。
`srs.py` 的阶梯是 1 → 6 → 15 → 38 → 95 → 238 天，
所以取 21 天作为「已掌握」的分界，它正好跨过 15→38 那一跳，
是短期记忆和长期记忆的自然断点。

| 档位 | 条件 |
|------|------|
| 已掌握 | `interval >= 21` |
| 学习中 | `1 <= interval < 21` |
| 待学 | `interval < 1` |

**弱点榜**只算复习 ≥ 2 次的卡片 —— 只错过一次说明不了什么，
否则新卡错一次就霸占榜单。

**趋势**按天补 0：没有记录的日子也返回，否则折线会错位。

### `GET /api/memory/overview` — **需登录**

三套系统合起来的概览：今天到期多少、总进度。

---

## 专注与任务

### 番茄钟

| 接口 | 认证 | 字段 |
|------|------|------|
| `GET /api/focus/stats` | 需登录 | — |
| `POST /api/focus/start` | 需登录 | `target`（分钟） |
| `POST /api/focus/finish` | 需登录 | `sessionId` |
| `POST /api/focus/cancel` | 需登录 | `sessionId` |

满 25 分钟给 20 积分，每天有上限。

### 学习任务

| 接口 | 认证 | 字段 |
|------|------|------|
| `GET /api/tasks` | 需登录 | — |
| `POST /api/tasks` | 需登录 | `title` `body` `reward` |
| `POST /api/task/take` | 需登录 | `taskId` |
| `POST /api/task/finish` | 需登录 | `taskId` `result` |
| `POST /api/task/cancel` | 需登录 | `taskId` |

---

## 积分商店

| 接口 | 认证 | 字段 |
|------|------|------|
| `GET /api/shop/items` | 需登录 | — |
| `POST /api/shop/buy` | 需登录 | `itemId` |
| `POST /api/shop/use` | 需登录 | `itemId` `postId` `replyId` |

**站长免单**：站点所有者购买时 `free=true`，不扣积分，但仍然记账
（每日次数上限对免费购买同样生效）。

---

## 签到与徽章

| 接口 | 认证 | 说明 |
|------|------|------|
| `GET /api/checkin` | 需登录 | 今天的签到状态 |
| `POST /api/checkin` | 需登录 | 签到领积分 |
| `GET /api/user/badges` | 需登录 | 我的徽章和进度 |

---

## 通知

| 接口 | 认证 | 字段 |
|------|------|------|
| `GET /api/notifications` | 需登录 | `unread` `limit` |
| `GET /api/notifications/unread` | 需登录 | — |
| `POST /api/notifications/read` | 需登录 | `ids`（数组，空表示全读） |
| `POST /api/notifications/delete` | 需登录 | `id` |
| `POST /api/notifications/clear` | 需登录 | — |

---

## GitHub

### `GET /api/github`

拉某个 GitHub 用户的公开数据。**可选登录**。

| 参数 | 说明 |
|------|------|
| `user` | GitHub 用户名。不传则返回自己绑定的 |
| `force` | 传 `1` 强制绕过缓存 |

```json
{
  "ok": true, "bound": true, "mine": true,
  "cached": false, "stale": false, "age": 0,
  "data": {
    "login": "AnbStudios", "publicRepos": 3, "stars": 1, "followers": 0,
    "heatmap": { "days": [{ "date": "2026-12-07", "count": 2 }], "total": 5 },
    "approximate": true
  }
}
```

**缓存**：结果落盘，TTL 6 小时。GitHub 匿名限流是每小时 60 次，
不缓存的话几个人刷一下就把全站额度用光。
GitHub 拉不到时会返回上次的数据并标 `stale: true`。

**热力图是估算**：官方 REST 没有「每天提交数」接口，
数据来自 `/events/public` 里 PushEvent 的 commit 数累加，
只覆盖最近 90 天、最多 300 条事件。`approximate: true` 就是这个意思。

### `POST /api/github/bind` — **需登录**

| 字段 | 说明 |
|------|------|
| `user` | GitHub 用户名 |

绑定时会**先真实拉一次**，用户不存在当场拒绝，不会绑上坏数据。

### `POST /api/github/unbind` — **需登录**

解绑。

---

## 上传

| 接口 | 认证 | 说明 |
|------|------|------|
| `POST /api/upload` | 需登录 | 传 `data`（base64），用于小图 |
| `POST /api/upload/video` | 需登录 | 裸二进制流 |
| `POST /api/upload/file` | 需登录 | 裸二进制流，附件 |

> **裸二进制接口不能走 JSON 解析** —— 服务端会先把请求体读掉一半，
> 后面存文件就永远等不到数据。这是踩过的坑。

### 下载与访问

| 路径 | 说明 |
|------|------|
| `GET /api/file/<存储名>` | 附件下载，**强制 `Content-Disposition: attachment`** |
| `GET /uploads/<存储名>` | 图片/视频直出，只白名单扩展名 |

文件名经过严格校验，阻断 `../` 穿越。可执行文件后缀（`.exe` `.msi` 等）
一律拒收。

---

## 管理后台

> 全部需要先 `POST /api/admin/unlock` 拿管理员 token，
> 之后每个请求带 `X-Admin-Token` 头。

| 接口 | 说明 |
|------|------|
| `POST /api/admin/unlock` | 用管理员 Key 换 token |
| `POST /api/admin/lock` | 退出后台 |
| `GET /api/admin/keyinfo` | 当前 Key 的提示（不返回明文） |
| `POST /api/admin/change-key` | 改管理员 Key |
| `GET /api/admin/session` | 当前后台登录状态（可选登录） |
| `GET /api/admin/overview` | 站点总览 |
| `GET /api/admin/posts` | 帖子管理列表（`q` `category` `page` `size`） |
| `GET /api/admin/replies` | 留言管理列表 |
| `GET /api/admin/users` | 用户列表 |
| `DELETE /api/admin/user?id=` | 删用户 |
| `GET /api/admin/logs` | 操作日志（`limit` `level` `after`） |
| `POST /api/admin/logs/clear` | 清日志 |
| `POST /api/admin/ai` | 配置 GLM-4.7-Flash 和 DeepSeek V4.1-Flash（`api_key`、`ds_api_key`、`models` 固定为 `glm-4.7-flash`、`default_provider` 仅两家）。仅 owner，密钥不回显，旧渠道字段不导入 |
| `POST /api/admin/ai/test` | 测试 `glm` 或 `deepseek`；未知渠道拒绝，DeepSeek 核对实际模型，不回退 GLM |
| `POST /api/admin/purge` | 清缓存 |
| `POST /api/admin/clear` | 危险操作，要传 `confirm` |

---

## 错误码速查

| 状态码 | 含义 | 典型场景 |
|--------|------|----------|
| 400 | 参数不对 / 内容被拒 | 标题超长、含禁词 |
| 401 | 没登录或 token 过期 | 需要登录的接口没带 header |
| 403 | 登录了但没权限 | 改别人的帖子 |
| 404 | 东西不存在 | 帖子 id 错了 |
| 429 | 太快了 | AI 限流，等几十秒 |
| 500 | 服务端 bug | 看服务端日志 |
| 502 | 上游失败 | AI 超时、GitHub 连不上 |
| 503 | 功能没启用 | 没配 AI Key |
