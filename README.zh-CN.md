# VLSH

[English](./README.md) | **简体中文**

一个自带 AI 的自托管学习论坛。

基于 **Python 标准库 + 原生 JavaScript**。无框架、无构建步骤、无外部数据库。

当前处于 **Beta** 阶段。

---

## 目录结构

```
VLSH/
├── forum.html              前端（单文件 SPA）
├── manifest.json           PWA 清单
├── service-worker.js       PWA 离线缓存
├── launch.py               启动器（所有平台脚本都调它）
├── .启动论坛.bat            Windows 双击启动
├── .start.sh / .start.ps1  命令行启动（bash / PowerShell）
├── .启动论坛.command         macOS 双击启动
├── .start.py               跨平台自检 + 启动
├── serve.py                 HTTP 服务（路由、SSE、静态文件）
├── db.py                    SQLite 数据层
├── accounts.py              账号（JSON 存储）
├── forum.py                 帖子 / 留言
├── ai_*.py                  AI 能力（摘要、出题、问答、审核）
├── attachments.py           附件解析
├── web_search.py / rag.py   联网检索 / 站内检索
├── colorlog.py              终端彩色输出
├── content_policy.py        内容策略
├── tests/                  自测套件（45 个，2,243 项断言）
├── tools/                  开发工具（推送、打包、清理、数据迁移）
├── assets/                 图标
└── vendor/                 第三方库（KaTeX、highlight.js、Mermaid）
```

自测怎么跑（服务需要先启动）：

```bash
python tests/selftest.py            # 冒烟
python tests/selftest_markdown.py   # 单个套件
```

## 目录

- [技术栈](#技术栈)
- [功能特性](#功能特性)
- [架构](#架构)
- [快速开始](#快速开始)
- [配置](#配置)
- [安全设计](#安全设计)
- [测试](#测试)
- [API 文档](API.md)
- [状态](#状态)
- [已知限制](#已知限制)
- [许可证](#许可证)
- [作者](#作者)
- [致谢](#致谢)

---

## 技术栈

| 层 | 技术 |
|----|------|
| 后端 | Python 3 标准库（`http.server`） |
| 前端 | HTML / CSS / 原生 JavaScript（单文件 SPA） |
| 数据库 | SQLite（WAL 模式） |
| AI | 智谱 GLM（云端）或 DeepSeek（云端） |
| 公式渲染 | KaTeX（本地内置，不走 CDN） |
| 内网穿透 | frp（可选，用于公网访问） |

**零 pip 依赖**：不需要 `pip install` 任何东西。前端资源全部内置 —— KaTeX / highlight.js / Mermaid 都在 `vendor/` 里，不走 CDN，断网可用；Markdown 渲染器手写；HTTP 服务用的是标准库 `http.server`。

但这不等于「下载下来就能跑」，仓库之外还需要：

| 需要什么 | 用于 | 仓库里有吗 |
|----------|------|------------|
| Python 3.9+ | 运行后端 | 没有，自己装 |
| AI API Key | AI 功能（可选） | 没有，自己申请。`ai_config.example.json` 是模板 |
| frp | 公网访问（可选） | 没有，独立程序，配置文件自行编写 |
| `data/` `uploads/` | 用户数据 | 没有，首次运行自动创建 |

---

## 功能特性

### 论坛

| 功能 | 说明 |
|------|------|
| 帖子与留言 | 标题、正文、分类、最多 6 个标签、楼中楼回复 |
| 分类 | 通用 / 理科 / 文科共 24 个 |
| 搜索 | 全文检索标题、正文、标签、作者，支持分类/标签/作者筛选和 3 种排序。摘录切在命中位置而不是正文开头；卡片上标出命中在哪（标题 / 正文 ×N 次 / 代码块内），不用点进去猜为什么搜到它 |
| 图片 | 每帖最多 9 张，单张 5 MB。支持粘贴、拖拽、选择。**按文件头判断真实类型**，不信扩展名 |
| 视频 | 每帖 1 个，最大 80 MB，流式上传带真实进度条 |
| 附件 | 最多 6 个，单个 25 MB。文本类附件会被提取内容喂给 AI 工具 |
| Markdown | 标题、加粗、列表、表格、引用、链接 —— 手写渲染器，先转义再解析，不产生裸 HTML |
| LaTeX | 行内 `$…$` 和块级 `$$…$$`，用本地内置的 KaTeX 渲染 |
| 可安装（PWA） | 支持「添加到主屏幕」，全屏运行，断网有离线页 |
| 流程图 | Markdown 里写 ```mermaid，自动渲染成 SVG 流程图 / 时序图 |
| 背单词 / 背课文 | 艾宾浩斯遗忘曲线（SM-2），单词支持音标词性例句 + 批量导入，语文英语课文正面提示背面全文 |
| 错题本 | AI 测验的错题一键收录，按 SM-2 遗忘曲线安排复习 |
| 成就徽章 | 12 枚徽章（发帖 / 连签 / 采纳 / 专注 / 收录），主页和个人页展示 |
| 积分商店 | 置顶一天 / 标题发光 / 撤销踩 / 双倍签到 / 限定徽章，积分花在真有用的地方 |
| 全文检索 | SQLite FTS5 + 中文二元分词，正文可搜，命中词高亮 |
| 搜索命中片段 | 摘录从命中位置切（前面加省略号），不总是正文开头。卡片标出命中在哪：**标题命中** / **正文命中 N 次** / **命中在代码块内 · 点开查看** |
| 代码高亮 | 内置 highlight.js 11（36 种语言，离线可用），暗色底 + VS Code Dark+ 配色，每块带复制 / 运行按钮 |
| 代码沙盒 | `html` / `js` 代码块带 **运行** 按钮，在隔离 iframe 里渲染 |
| 知识图谱 | 帖子、标签、作者、分类画成力导向网图。手写布局，不引 D3。可拖动、可过滤 |
| 知识脑图 | 长帖看不下去？一键把结构提取成 Mermaid 流程图。结果按帖缓存 |
| 站点洞察 | 整站一张面板：六个 KPI、每日发帖/回复柱状、活跃热力图、三个环形（分类 / 学习方式 / 帖子类型）、标签与作者排行、最近活跃帖卡墙。图表全部手写——柱子用 div 高度、环形用 SVG stroke-dasharray——不引入图表库 |

### AI

| 功能 | 说明 |
|------|------|
| AI Pro+ 对话 | 多轮、流式输出（一个字一个字蹦出来）、历史持久化 |
| 文章摘要 | 按帖子缓存，内容指纹变化时自动失效 |
| 学习工具 | 出题、复习卡片、关键词、相关推荐、翻译 —— 任意帖子一键调用 |
| AI Pro+ 工具栏 | 10 个工具的卡片网格：AI 对话、学习计划、AI 翻译、AI 查词、错题分析、概念对比、写作润色、问论坛、结对编程、每日一题。翻译和查词固定走 GLM |
| 学习计划 | 1–100 天，按 7 天分批生成，可选联网查资料 |
| 错题分析 | 判断**为什么错了**，指出知识盲区，给出相似练习 |
| 概念对比 | 多维度对比表，附一句话总结和记忆口诀 |
| 写作润色 | 修正措辞，保留原意和语气 |
| 论坛问答（RAG） | 用你社区自己的帖子回答问题，标注引用来源 |
| 引擎自选 | 每个用户可切换 GLM（免费）/ DeepSeek（赞助用户或站长），其中一个挂了自动降级 |
| 结对编程 | 在线编辑器，三种模式：**补全**（接着往下写）/ **审查**（找逻辑错和隐患）/ **解释**（讲清楚在干什么） |
| 每日一题 | AI 每天出一道单选题，答对 +10 积分。按设置里的学龄段出不同难度的题（幼儿园→大学）；按日期+学龄段缓存 |
| 联网搜索 | AI Pro+ 里一个可勾选的开关——模型自己判断要不要搜，回答带引用。只有赞助用户能用，每天 10 次，不占 token 额度 |
| 赞助 | 任意金额赞助一次 → 永久可用 DeepSeek（每天 30 轮对话 + 5,000 tokens）。用户在页面上提交申请（金额 + 微信交易单号），站长核对微信账单后通过。站长/管理员不受限 |

### 社区

| 功能 | 说明 |
|------|------|
| @提及 | 输入 `@用户名` 或 `@用户码`，被提及的人收到站内信通知 |
| 楼层赞踩 | 每条留言可赞可踩，一人一票，可切换 |
| 每日签到 | 签到得积分，连签有加成（基础 5 分 + 每天 2 分，上限 5 天） |
| 悬赏任务 | 发任务挂积分，交付后积分转移 |
| 用户码 | Telegram 风格 `@handle`，区分大小写，注册后不可改 |
| 三方登录 | GitHub OAuth 配好 key 即可用。首次登录会让你自己设用户名和密码，不直接拿平台昵称建号 |
| 已解决标记 | 发帖可选「提问」，有人答对后楼主「采纳」，标题加绿色 [已解决]，方便后人搜索 |
| 专注番茄钟 | 25 分钟计时，完成自动得 20 积分。**时长由服务端计算**，改前端没用；每天最多 8 个番茄 |
| 收藏（干货夹） | 帖子一键收藏，个人中心随时回翻。**收藏是私有的**，别人看不到你存了什么 |
| GitHub 集成 | 个人主页绑定 GitHub，显示仓库数、星星数、提交热力图。结果缓存 6 小时，不烧 API 额度 |
| 答题龙虎榜 | 每日一题当天排行，最先答对的人排前面 |

### 体验

| 功能 | 说明 |
|------|------|
| 液态玻璃 | 真实 `backdrop-filter` 毛玻璃，针对性能做过调优 |
| 主题 | 浅色 / 深色 / 跟随系统 |
| 布局 | 三档响应式（桌面 / 平板 / 手机） |
| 无障碍 | 键盘快捷键、焦点环、支持 `prefers-reduced-motion` |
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

## 架构

单进程，六个分层：

| 层 | 文件 | 职责 |
|----|------|------|
| HTTP | `serve.py` | 路由、gzip、ETag/304、静态白名单、上传、SSE |
| 领域 | `forum.py`、`accounts.py`、`attachments.py` | 帖子、用户、文件处理 |
| 数据 | `db.py` | SQLite 访问、迁移、事务 |
| AI | `ai_summary.py`、`ai_tools.py`、`ai_tutor.py`、`ai365.py`、`rag.py` | 模型调用、工具、对话、检索 |
| 安全 | `ai_guard.py`、`content_policy.py` | 词表过滤、AI 审核、结构检查 |
| 支撑 | `web_search.py`、`colorlog.py`、`launch.py` | 学习计划联网查资料（360）、彩色日志、启动器 |

```
VLSH/
├── forum.html          SPA（所有视图、样式和客户端逻辑）
├── serve.py            HTTP 服务与路由
├── db.py               SQLite 数据层
├── forum.py            帖子与留言领域逻辑
├── accounts.py         账号与鉴权
├── ai_*.py             AI 功能（摘要、工具、助手、计划、RAG）
├── rag.py              论坛全局检索
├── web_search.py       学习计划联网查资料（360 搜索）
├── attachments.py      上传校验与存储
├── assets/             品牌图标
├── vendor/katex/       KaTeX（JS + CSS + 20 个 woff2 字体）
├── data/               SQLite 数据库        （已 git 忽略）
├── uploads/            用户上传的媒体        （已 git 忽略）
├── ai_config.json      AI 密钥              （已 git 忽略）
└── selftest_*.py       45 个测试套件
```

**代码规模：** 后端 19 个文件 / 15,449 行，前端单文件 10,915 行，测试 45 个套件 / 10,176 行。

---

## 快速开始

**环境要求：** Python 3.9 以上。Windows、Linux、macOS 都能跑 —— 服务端本身可移植，
`launch.py` 会按平台挑解释器（Windows 找 `.venv\Scripts\python.exe`，
其他平台找 `.venv/bin/python`，最后退回 `PATH` 里的 `python.exe`/`py.exe` 或 `python3`/`python`）。

唯一只能在 Windows 上用的是 `.启动论坛.bat`：它是 cmd 批处理文件，只能双击运行。
其余入口三个系统都能跑。

双击启动，或者在命令行里跑：

| 系统 | 启动方式 |
|------|----------|
| Windows | 双击 `.启动论坛.bat` |
| Windows (PowerShell) | `.\.start.ps1`（彩色输出，报错更清楚） |
| Linux / macOS | `./.start.sh` |
| macOS | 双击 `.启动论坛.command` |
| 任意平台 | `python .start.py`（不依赖 bash / PowerShell） |

首次用 bash 脚本可能需要 `chmod +x .start.sh .启动论坛.command`。
所有入口最终都调用同一个 `launch.py`，逻辑只有一份。

服务启动在 **8921 端口**，会打印访问地址。**不会自动打开浏览器**。

| 内容 | 位置 |
|------|------|
| 论坛 | http://127.0.0.1:8921/forum.html |
| 首个管理员 | 见 `admins.json`（已 git 忽略）—— 首次运行前需要创建 |

如果 8921 已被占用，启动器会检测出来并拒绝启动，而不是硬抢端口。

---

## 配置

AI 配置放在**项目文件夹的上一级** `ai_config.json`（这样永远不会被提交）。先复制示例：

```bat
copy ai_config.example.json ..\ai_config.json
```

| 字段 | 含义 |
|------|------|
| `enabled` | 所有 AI 功能的总开关 |
| `default_provider` | `glm`（智谱云端，免费）或 `deepseek`（DeepSeek 云端，需赞助） |
| `base_url` | 智谱 ChatCompletions 地址 |
| `api_key` | 智谱 API Key，免费引擎必填 |
| `models` | 智谱模型降级列表，按顺序尝试 |
| `timeout` | 智谱请求超时（秒） |
| `ds_base_url` | DeepSeek ChatCompletions 地址 |
| `ds_model` | DeepSeek 模型名（`deepseek-flash`） |
| `ds_api_key` | DeepSeek API Key，付费引擎必填 |
| `ds_timeout` | DeepSeek 请求超时（秒） |
| `max_chars` | 喂给 AI 的帖子正文最多取多少字符 |

API Key **永远不会**下发到浏览器 —— 后台只拿到 `abcd****wxyz` 这样的脱敏提示。

DeepSeek 的思考模式是关掉的（`reasoning_effort: "none"`）：思考 token 同样计入
`max_tokens` 和账单，学习问答不需要它。

---

## 安全设计

| 风险 | 防护 |
|------|------|
| 源码泄漏 | 静态服务用扩展名白名单，且**不回落**到父类处理器，`.py` / `.json` / `.db` 拿不到 |
| 内容 XSS | Markdown 渲染器**先转义再解析**，不存在需要消毒的裸 HTML |
| 上传导致存储型 XSS | 文件一律以 `Content-Disposition: attachment` 下发，上传的 HTML 永远不会执行 |
| 代码沙盒逃逸 | `iframe sandbox="allow-scripts allow-modals"` —— **绝不**加 `allow-same-origin` |
| 路径穿越 | 每个静态请求都做 `realpath` 包含性检查 |
| SSRF | 联网搜索只请求一个固定域名，**没有**「传个 URL 就去抓」的函数 |
| 提示词注入 | 搜索结果被标注为不可信资料，并明确要求模型不执行其中的指令 |
| 凭据泄漏 | API Key 在离开服务端前就脱敏 |

**内容审核三道防线：** 词表拦截 → AI 判断 → 结构检查（防止纯链接、重复灌水、无意义字符）。论坛严格只聊学习，闲聊和娱乐内容会被拒绝。

---

## 三方登录

复制 `data/oauth.json.example` 为 `data/oauth.json` 并填 key：

```json
{
  "baseUrl": "https://你的域名",
  "github": {"clientId": "...", "clientSecret": "..."}
}
```

GitHub OAuth App 在 https://github.com/settings/developers 新建，
回调地址填 `<baseUrl>/api/oauth/github/callback`。免费，几分钟配好。

没有 GitHub 账号的人用本站的邮箱 / 用户码注册即可，两套并存。

没填 key 时登录页**不显示按钮** —— 点了只会报错的东西不该露出来。

`baseUrl` 在反向代理后面必须填，否则 callback 的 redirect_uri
会拼成内网地址，GitHub 那边校验不过。

`baseUrl` 留空时就用请求的 Host 拼回调地址——从哪个域名进来就用哪个。想让所有
入口都回调到主节点，就把 `baseUrl` 填成那个地址（本站填的是
`http://xg-2.frp.one:47419`）。GitHub OAuth App 的支持最多 10 个重定向 URI。

首次通过 GitHub 登录会进「补充资料」页：让你自己设用户名和密码。
不直接拿 GitHub 昵称建号，因为本站用户名要过敏感词和重名检查。

> 微信 / QQ 登录曾实现过，但两者都要求企业主体 + 备案域名才能拿到凭证，
> 个人开发者无法上线，所以删掉了。

---

## 测试

45 个测试套件，2,243 项断言：

```bat
python tests/selftest.py              :: 核心
python tests/selftest_stream.py       :: 流式对话
python tests/selftest_web.py          :: 联网检索安全
python tests/selftest_grade.py        :: 学习计划学段匹配
python tools/cleanup_test_data.py --apply   :: 清理测试账号（默认只做 dry-run）
```

大部分套件需要 `http://127.0.0.1:8921` 上有服务在跑。可以用环境变量 `ASS_BASE` 指向别处。

---

## 状态

> **Beta（公测）** —— 正在积极开发中。功能可能变动，也可能存在 bug。

---

## 已知限制

- **只有 `.启动论坛.bat` 是 Windows 专用的** —— 它是 cmd 批处理文件。服务端、`launch.py` 和 `.start.*` 系列都是跨平台的
- **单进程单端口** —— 没有内置 TLS，也没有多进程模式
- **DeepSeek 只有云端，且要赞助** —— 付费引擎走 DeepSeek 的 API，需要 Key；
  只有赞助用户（和站长/管理员）能用
- **联网搜索只有一种来源** —— 用的是 DeepSeek 的 `deepseek_web_search`
  服务端工具，赞助用户每天 10 次
- **检索是关键词匹配，不是向量** —— 论坛问答用加权词元匹配，几千帖没问题，百万级不行
- **命中片段只定位到段落，不定位到行** —— 摘要会先去掉代码块和表格，所以搜索词整段落在代码里时，摘录定位到的是附近的正文，卡片上会标「命中在代码块内」。想看确切位置要点进详情页
- **没有安装包和容器镜像** —— 安装方式就是「有 Python，跑启动脚本」

---

## 许可证

[GNU AGPL-3.0](./LICENSE)

选 AGPL 而不是宽松许可证是有意的：如果你把修改版的 VLSH 作为公开服务运行，你需要公开你的改动。

---

## 作者

**AnxueP**（AxP Studio）

---

## 致谢

### 液态玻璃 / Liquid Glass

本项目的「液态玻璃」效果**基于 XG 的实现改写**，原项目
[Void-Craft-Launcher--VCL](https://github.com/XG-cyhilu/Void-Craft-Launcher--VCL)，
同为 [AGPL-3.0](./LICENSE) 协议。

具体用了原实现的这几部分：

- **超椭圆（squircle）有符号距离函数** —— `sdSuperellipse(p, n, r)`
- **指数衰减折射曲线** —— `fRefr(x) = 1 - b·(c·e)^(-d·x - a)`，
  四个参数分别控制起点、幅度、基底和衰减速度。这条曲线是配置的核心，
  多数同类实现用线性或二次衰减，原作者用的是非线性指数衰减
- **可分离高斯模糊** —— 横纵两趟，7 次采样
- **七种抖动掩码**与惩罚评分

VLSH 里做的改动：

- 从 17 个可调参数裁到 3 个（模糊强度、折射强度、边缘高光）
- 去掉拖动、缩放、背景选择等实验台交互
- 尺寸改为跟随容器，不再响应鼠标
- 背景从报纸改为低频渐变（高频内容折射后会挤成斑块）
- 拿不到 WebGL2 时静默降级，不影响页面其余部分

感谢 XG 把这个算法开源出来。

### 第三方组件

- 公式渲染使用 [KaTeX](https://github.com/KaTeX/KaTeX)（MIT），已本地内置以支持离线使用
- 代码高亮使用 [highlight.js](https://highlightjs.org/)（BSD-3-Clause），已本地内置
- 流程图使用 [Mermaid](https://mermaid.js.org/)（MIT），已本地内置
- AI 能力来自 [智谱 GLM](https://open.bigmodel.cn/) 与 [DeepSeek](https://www.deepseek.com/)
- 联网搜索使用 DeepSeek 的 `deepseek_web_search` 服务端工具（引用来自搜索结果）
- 感谢参与测试和反馈问题的每一个人
