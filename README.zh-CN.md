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
- [技术栈](#技术栈)
- [架构](#架构)
- [安全设计](#安全设计)
- [三方登录](#三方登录)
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
| `default_provider` | `glm`（免费）或 `deepseek`（需赞助） |
| `api_key` / `base_url` / `models` / `timeout` | 智谱 GLM |
| `ds_api_key` / `ds_base_url` / `ds_model` / `ds_timeout` | DeepSeek（`deepseek-flash`） |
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
| 每周学习报告 | 本周发帖/回复/专注/答题/积分/AI 调用/签到统计；点「AI 点评」才调 GLM 写 100 字 |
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
| AI Pro+ 工具栏 | 10 个工具卡片网格：AI 对话、学习计划、AI 翻译、AI 查词、错题分析、概念对比、写作润色、问论坛、结对编程、每日一题。翻译和查词固定走 GLM |
| 文章摘要 | 按帖子缓存，内容指纹变化自动失效 |
| 学习工具 | 出题、复习卡片、关键词、相关推荐、翻译 —— 任意帖子一键调用 |
| 学习计划 | 1–100 天，按 7 天分批生成，可选联网查资料 |
| 错题分析 | 判断为什么错，指出知识盲区，给相似练习 |
| 概念对比 | 多维度对比表 + 一句话总结 + 记忆口诀 |
| 写作润色 | 修正措辞，保留原意和语气 |
| 论坛问答（RAG） | 用社区帖子回答问题，标注引用来源 |
| 结对编程 | 在线编辑器：补全 / 审查 / 解释 三种模式 |
| 引擎自选 | 用户可切换 GLM（免费）/ DeepSeek（赞助用户或站长）；其中一个挂了自动降级 |
| 联网搜索 | AI Pro+ 里的可勾选开关，模型自判要不要搜、回答带引用；赞助用户每天 10 次，不占 token 额度 |
| 赞助 | 任意金额赞助一次 → 永久可用 DeepSeek（每天 30 轮 + 5,000 tokens）。用户提交「金额 + 微信交易单号」申请，站长核对后通过 |
| 统一 AI 缓存 | `ai_cache` 带 TTL + 命中/未命中统计，后台 AI 面板显示缓存命中率；帖子内容变化自动失效 |

### 社区与体验

| 功能 | 说明 |
|------|------|
| @提及 | `@用户名` / `@用户码`，被提及者收到站内信 |
| 楼层赞踩 | 每条留言可赞可踩，一人一票 |
| 用户码 | Telegram 风格 `@handle`，区分大小写，注册后不可改 |
| 三方登录 | GitHub OAuth，首次登录让你自己设用户名和密码 |
| 已解决标记 | 提问帖被采纳后标题加绿色 `[已解决]` |
| GitHub 集成 | 个人主页绑定 GitHub，显示仓库/星星/提交热力图；仓库摘要卡用 GLM 生成一句话简介，缓存 24h，star/描述变了才重新生成 |
| 液态玻璃 | 真实 `backdrop-filter` 毛玻璃，针对性能调优；**来自 XG 发的小文件**（见[致谢](#致谢)） |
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

**零 pip 依赖**：不需要 `pip install` 任何东西。前端资源全部内置在 `vendor/`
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
├── tests/              45 个自测套件
├── tools/              开发工具（推送、打包、清理、迁移）
├── assets/             图标
├── vendor/             第三方库（KaTeX、highlight.js、Mermaid）
├── data/               SQLite 数据库 + OAuth 配置（git 忽略）
├── uploads/            用户上传的媒体（git 忽略）
└── ai_config.json      AI 密钥（git 忽略）
```

**代码规模：** 后端 19 个文件 / 16,436 行，前端 `forum.html` 11,345 行，
测试 45 个套件 / 10,147 行。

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

## 测试

45 个测试套件，2,243 项断言：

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

### 液态玻璃 / Liquid Glass

本项目的「液态玻璃」效果**基于 XG 直接发给作者的一个小文件改写**，
不是来自 Void-Craft-Launcher（VCL）项目。感谢 XG 的分享。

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
