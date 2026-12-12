# -*- coding: utf-8 -*-
r"""
示例数据包：导入一批**真实有用**的学习内容

用途
----
新部署的论坛主页是空的。导入这批内容让界面立刻有东西可看、可点、
功能能被验证（公式、代码、流程图、表格、搜索都能用上）。

和「AI 生成假用户」的区别
------------------------
这些帖子挂着 `[示例]` 标题前缀，账号叫 `示例内容`，一眼看得出是示例。
不伪装成真实用户。

  假用户是「让人以为有人在」—— 那是欺骗。
  示例内容是「给界面填上真实可用的素材」—— 这是脚手架。

内容本身是真的：导数的推导、qwerty 键盘的历史、FTS5 的中文分词问题，
都能验证、都有用。

清理
----
   python tools/seed_demo.py --remove
所有帖子标题带 `[示例]` 前缀，账号名是 `示例内容`，删除范围明确。
"""
import io
import json
import sys

sys.path.insert(0, r"D:\dsh\VLSH")
sys.path.insert(0, r"D:\dsh\VLSH\tools")
import accounts as acct
import db
import forum as fm

DEMO_USER = "示例内容"
DEMO_HANDLE = "demo_content"
DEMO_EMAIL = "demo@example.invalid"
PREFIX = "[示例]"

# ================================================================
# 帖子内容
#
# 每篇都刻意用上不同的 Markdown 能力，顺便验证渲染：
#   $$公式$$ / ```代码``` / ```mermaid 流程图 / 表格 / 列表 / 引用
# ================================================================
POSTS = [
    {
        "title": "导数的几何直觉：为什么它等于切线斜率",
        "category": "math",
        "tags": ["导数", "微积分", "几何"],
        "kind": "note",
        "body": """很多人第一次学导数是背公式：$f'(x)=nx^{n-1}$。但公式背后是什么？

## 从割线到切线

取曲线上两点 $(x_0, f(x_0))$ 和 $(x_0+h, f(x_0+h))$，连线的斜率是：

$$
\\frac{f(x_0+h)-f(x_0)}{h}
$$

这是**割线**的斜率。当 $h \\to 0$ 时，割线趋近于**切线**：

$$
f'(x_0)=\\lim_{h\\to 0}\\frac{f(x_0+h)-f(x_0)}{h}
$$

所以导数就是「这一点处切线的斜率」，物理意义是「瞬时变化率」。

## 一个具体的例子

$f(x)=x^2$ 在 $x=3$ 处：

$$
\\frac{(3+h)^2-9}{h}=\\frac{9+6h+h^2-9}{h}=6+h
$$

$h\\to 0$ 时结果是 6，所以 $f'(3)=6$。

## 为什么要这样定义

因为「变化率」这件事，只有在**一个瞬间**上才有确定值。平均变化率依赖区间大小，瞬时变化率不依赖。

> 一句话：导数把「变化」这件事量化成了一个数。

## 常见误区

- 认为 $f'(x_0)$ 是「$f$ 在 $x_0$ 处的值」——不是，是**变化率**
- 认为导数存在是必然的——$|x|$ 在 0 处不可导（左导数 -1，右导数 1）
"""
    },
    {
        "title": "qwerty 键盘的布局为什么这么设计",
        "category": "cs",
        "tags": ["键盘", "历史", "人机交互"],
        "kind": "note",
        "body": """用键盘打字时有没有想过：为什么第一行是 `qwertyuiop`？

## 常见说法（其实是错的）

流传最广的说法是「为了降低打字速度，避免打字机卡键」。

**这个说法没有可靠证据。** 历史学家考察肖尔斯（Sholes）的早期设计，
发现它是**为了减少相邻键杆碰撞**而不断调整的结果，
速度降低只是副产品，不是目的。

## 更可信的解释

1. **减少键杆卡死**：早期打字机的键杆从下往上打字，相邻字母同时按下容易绞在一起
2. **考虑电报码**：部分排列和当时电报码的频率有关
3. **销售演示**：据说为了能打出 `typewriter` 这一行，把字母摆到了同一排

## 为什么换不掉

```
用户基数 → 大家都用 qwerty → 教学默认教 qwerty → 用户基数
```

这叫**网络效应**。Dvorak 布局在 1930 年代已被证明能提高效率，
但迁移成本（重新学习）挡住了所有人。

## 对我们学习的启发

> 「约定俗成」的技术方案，往往不是因为最优，而是因为先到。

看到某个设计奇怪时，先问：它是为了什么约束设计的？那个约束如今还成立么？
"""
    },
    {
        "title": "Python 列表推导式的三个坑",
        "category": "cs",
        "tags": ["Python", "语法", "踩坑"],
        "kind": "note",
        "body": """列表推导式写起来爽，但有三个坑我踩过。

## 坑 1：闭包变量晚绑定

```python
funcs = [lambda: i for i in range(3)]
print([f() for f in funcs])   # [2, 2, 2]，不是 [0, 1, 2]
```

原因：lambda 里的 `i` 是**引用**，调用时 `i` 已经是 2。

修法：用默认参数立刻绑定。

```python
funcs = [lambda i=i: i for i in range(3)]
print([f() for f in funcs])   # [0, 1, 2]
```

## 坑 2：副作用

```python
# 不要这么写
[print(x) for x in range(3)]
```

推导式的目的是**构造列表**，不是执行副作用。写成循环更清楚，也不浪费内存。

## 坑 3：嵌套过深

```python
# 这还能读
matrix = [[1, 2], [3, 4]]
flat = [x for row in matrix for x in row]

# 这就难读了
result = [f(x, y) for x in range(5) for y in range(5) if x < y if f(x, y) > 0]
```

超过两层就该拆。可读性比行数重要。

## 性能对比

| 写法 | 10 万次耗时 |
|------|-------------|
| 列表推导式 | 快 |
| 普通 for + append | 略慢 |
| map + lambda | 视情况 |

推导式快是因为少了一次方法查找（`append`）。
但**只在真的需要列表时**才用——如果只是迭代，生成器表达式更省内存。
"""
    },
    {
        "title": "为什么中文搜索不能直接用 SQLite 的 FTS5",
        "category": "cs",
        "tags": ["SQLite", "全文检索", "中文分词"],
        "kind": "note",
        "body": """做全文检索时遇到一个坑，记一下。

## 现象

FTS5 建表、插入中文、查询——**查不到**。

```
INSERT INTO t VALUES('向量的点积与叉积')
SELECT * FROM t WHERE t MATCH '点积'   -- 0 条
SELECT * FROM t WHERE t MATCH '向量*'  -- 1 条
```

## 原因

FTS5 内置分词器（`unicode61` / `ascii` / `porter` / `trigram`）都是按**词边界**切的。
中文没有空格，整段被当成**一个 token**。

所以：
- 只有从头开始的前缀能命中（`向量*`）
- 中间的词永远搜不到（`点积`）

## 解决办法：应用层预分词

按字符二元组（bigram）切：

```
"向量的点积"  →  "向量 量的 的点 点积"
```

查询时同样切，再用 AND 连接：

```python
def tokenize(s):
    out = []
    for seg in re.findall(r'[\\u4e00-\\u9fff]+|[A-Za-z0-9_]+', s):
        if len(seg) == 1:
            out.append(seg)
        else:
            out.extend(seg[i:i+2] for i in range(len(seg)-1))
            out.append(seg[-1])   # 末字单独保留
    return " ".join(out)
```

## 为什么用 bigram 不用单字

单字索引会把「的点」「的积」这类噪音也建进去，命中率虚高、结果很脏。
bigram 保留了「词内相邻」这个信号。

## 流程图

```mermaid
flowchart LR
    A[原文] --> B{含中文?}
    B -->|是| C[切 bigram]
    B -->|否| D[保持原样]
    C --> E[写入 FTS 索引]
    D --> E
    E --> F[查询时同样切分]
```

## 小结

SQLite 的 FTS5 很强，但对中日韩语言**必须自己做分词**。
这不是 bug，是它的分词器设计如此。
"""
    },
    {
        "title": "英语里最容易混淆的三组词",
        "category": "english",
        "tags": ["词汇", "易混词"],
        "kind": "note",
        "body": """三组我最常搞混的，记下来。

## 1. affect vs effect

| 词 | 词性 | 意思 | 例句 |
|----|------|------|------|
| affect | 动词 | 影响 | The rain **affected** our plan. |
| effect | 名词 | 效果 | The **effect** was immediate. |

记忆：**a**ffect 是 **a**ction（动作），所以是动词。

## 2. lie vs lay

| 词 | 原型 | 过去式 | 过去分词 | 意思 |
|----|------|--------|----------|------|
| lie | lie | lay | lain | 躺（不及物） |
| lay | lay | laid | laid | 放置（及物） |

最坑的是：`lie` 的过去式就是 `lay`。

- I **lie** on the bed.（现在躺）
- I **lay** on the bed yesterday.（昨天躺）
- I **laid** the book on the desk.（放书）

## 3. 可数 vs 不可数

- **information** 不可数：~~an information~~ → **a piece of information**
- **advice** 不可数：~~an advice~~ → **a piece of advice**
- **equipment** 不可数 → **a piece of equipment**

## 一个记忆技巧

> 中文里能直接加「一个」的，英文里通常是可数；
> 需要说「一条 / 一份 / 一台」的，英文里通常是不可数。

这几个词中文都说「一个信息」「一个建议」，所以容易被直译成 `an information`。
"""
    },
    {
        "title": "学编程时怎么读文档才不浪费时间",
        "category": "cs",
        "tags": ["学习方法", "文档"],
        "kind": "discuss",
        "body": """我以前读文档是一个字一个字读，效率很低。后来改了方法。

## 三遍读法

**第一遍：只读目录和示例**

跳过所有正文，只看：
- 目录结构（这个库有哪几块能力）
- 快速开始那一段示例代码

目的：建立**地图**。知道有什么，不知道细节。

**第二遍：带着具体问题读**

比如「怎么设置超时」，直接搜 `timeout`，只看那一段。

目的：解决问题。这时候读再多别的都是浪费时间。

**第三遍：遇到坑再读**

报错了才回来看「注意事项 / 限制」那一节。

## 我踩过的两个反例

1. **从第一页读到最后一页**——读完就忘，而且大部分内容当前用不上
2. **只看教程不看官方文档**——教程往往过期，官方文档才是准的

## 一个具体技巧

看 API 文档时，先看**函数的参数表**，不看文字说明：

```
create_post(uid, name, title, body, category="general", tags=None, ...)
```

参数表就告诉了你全部能力。文字说明只是解释每个参数什么意思。

## 想听听大家的

有没有更好的读文档方法？我现在还是经常陷进细节里出不来。
"""
    },
    {
        "title": "考研数学：泰勒公式到底怎么用",
        "category": "math",
        "tags": ["考研", "泰勒公式", "极限"],
        "kind": "note",
        "body": """泰勒公式的公式很长，但用法其实很固定。

## 公式

$$
f(x)=\\sum_{k=0}^{n}\\frac{f^{(k)}(x_0)}{k!}(x-x_0)^k+R_n(x)
$$

## 什么时候用

**求极限时，等价无穷小不够用就上泰勒。**

例如：

$$
\\lim_{x\\to 0}\\frac{e^x-1-x}{x^2}
$$

用等价无穷小 $e^x-1\\sim x$ 会得到 $\\frac{x-x}{x^2}=0$，但这个答案是**错的**，
因为分子实际是 $\\frac{x^2}{2}+o(x^2)$，结果应该是 $\\frac{1}{2}$。

正确做法：展开到 $x^2$。

$$
e^x=1+x+\\frac{x^2}{2}+o(x^2)
$$

$$
\\frac{e^x-1-x}{x^2}=\\frac{\\frac{x^2}{2}+o(x^2)}{x^2}\\to\\frac{1}{2}
$$

## 展开到几阶

**看分母的阶数。** 分母是 $x^2$，分子就展开到 $x^2$。

| 分母 | 分子展开到 |
|------|-----------|
| $x$ | $x^1$ |
| $x^2$ | $x^2$ |
| $x^3$ | $x^3$ |

## 必须记住的展开

$$
e^x = 1+x+\\frac{x^2}{2!}+\\frac{x^3}{3!}+\\cdots
$$

$$
\\sin x = x-\\frac{x^3}{3!}+\\frac{x^5}{5!}-\\cdots
$$

$$
\\cos x = 1-\\frac{x^2}{2!}+\\frac{x^4}{4!}-\\cdots
$$

$$
\\ln(1+x)=x-\\frac{x^2}{2}+\\frac{x^3}{3}-\\cdots
$$

$$
(1+x)^\\alpha=1+\\alpha x+\\frac{\\alpha(\\alpha-1)}{2!}x^2+\\cdots
$$

## 一个提醒

泰勒展开只在**展开点附近**有效。$x_0=0$ 的麦克劳林展开，
离 0 远了误差会很大。
"""
    },
    {
        "title": "番茄工作法用久了为什么失效",
        "category": "psych",
        "tags": ["专注", "时间管理"],
        "kind": "discuss",
        "body": """番茄钟刚开始用很有效，但用了两个月以后我发现——**没用了**。

## 我的观察

一开始：25 分钟专注，效率提升明显
两个月后：25 分钟里有一半时间在走神，但因为「时间到了就休息」，反而给自己
一个心理上的借口

## 可能的原因

1. **任务粒度不匹配**：写代码进入心流要 15-20 分钟，25 分钟到了正好打断
2. **把「时间」当目标**：关注「我专注了 25 分钟」而不是「我解决了一个问题」
3. **固定节奏不适合所有任务**：读一篇论文可能需要 2 小时连续

## 我现在改成的做法

- **用任务而不是时间来切分**：完成一个小目标算一个「番茄」
- **心流时不打断**：如果 25 分钟到了但状态正好，继续
- **只在开始困难时用 25 分钟**：拖延的时候用番茄钟启动

## 想听听

有没有人长期坚持番茄钟的？还是都像我一样最后放弃了？

> 工具是为了完成任务，不是任务本身。
"""
    },
    {
        "title": "为什么背单词背了就忘：从记忆曲线说起",
        "category": "english",
        "tags": ["记忆", "艾宾浩斯", "背单词"],
        "kind": "note",
        "body": """背单词最大的挫败感是：今天背了 100 个，明天忘 80 个。

## 遗忘曲线

艾宾浩斯在 1885 年做的实验，结论是遗忘**不是线性**的：

```
学完 → 20 分钟后记得 58% → 1 小时后 44% → 1 天后 33% → 6 天后 25%
```

关键点：**遗忘在前 24 小时最快**。

## 为什么重复有效

每次复习都把曲线「拉平」一点。复习次数越多，衰减越慢。

## 间隔重复的具体安排

```
第 1 次：学完
第 2 次：1 天后
第 3 次：6 天后
第 4 次：15 天后
第 5 次：38 天后
```

这个阶梯不是随便定的——是 SM-2 算法根据「记忆强度」动态算出来的。

## 常见错误

| 错误做法 | 为什么错 |
|----------|----------|
| 一天背 200 个 | 复习不过来，第二天全部堆积 |
| 只背不听 | 缺少语境，记忆强度低 |
| 背完不复习 | 等于白背 |
| 按字母顺序背 | 容易混淆（adapt / adopt / adept） |

## 我的做法

每天新词 20 个，复习量由算法决定（到期多少复习多少）。
比一天背 200 个效果好得多——**记住 20 个比浏览 200 个有用**。
"""
    },
    {
        "title": "怎样提问才能得到有用的回答",
        "category": "general",
        "tags": ["提问", "社区", "沟通"],
        "kind": "discuss",
        "body": """在技术社区混了几年，发现问问题本身是个技能。

## 一个反例

> 「我的代码报错了，怎么办？」

这个问题的信息量是零：什么代码？什么错？试过什么？

## 好的提问包含什么

1. **你想做什么**（目标）
2. **你做了什么**（最小可复现的代码）
3. **发生了什么**（完整报错，不要截一半）
4. **你试过什么**（避免别人重复建议）

## 例子

**差：**

> Python 读文件报错。

**好：**

> 我想读一个 UTF-8 的 CSV，用了 `open('a.csv').read()`，
> 报 `UnicodeDecodeError: 'gbk' codec can't decode byte 0xad`。
> 加了 `encoding='utf-8'` 就好了，但想确认一下这是不是最稳的做法 ——
> 如果文件编码不确定该怎么办？

## 为什么这很重要

不是「礼貌问题」，是**效率问题**：

- 信息完整的提问，通常 10 分钟能解决
- 信息缺失的提问，要来回五六次才能搞清楚问题在哪

> 花 3 分钟把问题描述清楚，省下别人和你自己的 30 分钟。
"""
    },
    {
        "title": "为什么程序员的估算总是错的",
        "category": "eng",
        "tags": ["工程", "估算", "项目管理"],
        "kind": "discuss",
        "body": """「这个功能三天能做完」——然后花了两周。为什么？

## 三个系统性原因

**1. 只估了「顺利路径」**

估算时脑子里想的是「如果一切正常」。但现实里：
- 环境配不通（半天）
- 依赖库版本冲突（一天）
- 需求中途改了（三天）

**2. 忽略了非编码时间**

写代码只占实际工作时间的一部分。还有：
- 读别人的代码
- 写测试
- 修测试
- 开会
- 等 CI

**3. 乐观偏差**

心理学上，人对自己的时间估计系统性偏乐观。这不是个人缺陷，是普遍现象。

## 一些实践中的修正

| 方法 | 说明 |
|------|------|
| 乘以 2 | 最粗暴但有效 |
| 参考历史 | 上次类似的任务花了多久 |
| 拆小 | 超过一天的估不准，拆到半天以内 |
| 给区间 | 「3 到 5 天」比「3 天」诚实 |

## 一个观察

估算最准的人，往往不是最厉害的工程师，而是**最清楚自己不知道什么**的人。

> 估算的本质不是预测未来，是识别风险。
"""
    },
    {
        "title": "读英文论文的三个实用技巧",
        "category": "english",
        "tags": ["论文", "阅读"],
        "kind": "note",
        "body": """读英文论文慢，主要慢在「逐句翻译」。

## 技巧 1：先读摘要、结论、图

论文的结构是倒金字塔：

```
摘要（全部结论）
  ↓
引言（背景）
  ↓
方法（细节）
  ↓
实验（验证）
  ↓
结论（回扣摘要）
```

**先读摘要和结论**，判断这篇论文值不值得细读。大部分论文读完摘要就够了。

## 技巧 2：图表比正文重要

一篇论文的核心信息通常在**图**里。看懂一张图胜过读三页文字。

看图时问自己：
- 横轴纵轴是什么
- 每条曲线代表什么
- 结论是哪条曲线更高

## 技巧 3：不认识的词先跳过

除非是**核心术语**（反复出现的），否则不要查。

查词会打断思路。读完一段再回头看，很多时候上下文已经解释了那个词。

## 我的实际流程

```
1. 读标题 + 摘要        （2 分钟，决定要不要读）
2. 看所有图 + 图注      （5 分钟，理解核心结论）
3. 读结论               （3 分钟，确认理解）
4. 需要复现才读方法     （按需）
```

一篇论文 10 分钟能判断价值，只有约 1/5 需要精读。

> 读论文不是为了读完，是为了拿到你要的信息。
"""
    },
    {
        "title": "为什么「学了很多但用不出来」",
        "category": "psych",
        "tags": ["学习方法", "迁移"],
        "kind": "note",
        "body": """看了很多教程，一到自己动手就不会——这是「学习错觉」。

## 学习的两种模式

| 模式 | 感受 | 实际效果 |
|------|------|----------|
| 被动接收（看/听） | 流畅、轻松 | 差 |
| 主动提取（做/回忆） | 卡壳、难受 | 好 |

**「流畅感」不等于「学会了」。** 看视频时觉得都懂，是因为大脑在识别，
不是在提取。

## 为什么做不出来

因为**知识的调用需要线索**。看教程时线索是现成的（视频在讲什么就跟着想什么），
自己做时没有线索，就调不出来。

## 三个具体做法

**1. 合上教程重写一遍**

看完一个示例，关掉页面，凭记忆写一遍。卡住的地方就是没真懂的地方。

**2. 变换条件**

学会 `for` 循环后，试着改成 `while` 写。改不出来说明只是记住了形式。

**3. 讲给别人听**

能讲清楚 = 真的理解了。讲的时候卡壳，就是理解的断点。

## 一个反直觉的结论

> 学习时越难受，学得越好。

感觉轻松流畅的学习（反复看、划重点）效果最差；
感觉卡壳难受的学习（回忆、做题、讲给别人）效果最好。

这叫**合意困难**（desirable difficulty）。
"""
    },
    {
        "title": "如何判断一段代码写得好不好",
        "category": "cs",
        "tags": ["代码质量", "重构"],
        "kind": "discuss",
        "body": """「好代码」很难定义，但我有几个可以判断的标准。

## 三个可操作的标准

**1. 改一处功能，要动几个文件**

只动一个地方 → 好
要动五个地方 → 耦合太重

**2. 加一个功能，要不要看别处的实现**

只看接口就能加 → 好
要翻别人的实现才知道怎么调 → 抽象泄漏

**3. 删掉一段代码，会不会连锁报错**

删了没影响 → 可能是死代码
删了到处报错 → 依赖混乱

## 一个例子

```python
# 差：逻辑散落
def get_user_posts(uid):
    posts = db.query("SELECT * FROM posts WHERE uid=?", uid)
    for p in posts:
        p["name"] = accounts.get(p["uid"])["name"]
        p["tags"] = json.loads(p["tags"])
    return posts

# 好：职责清楚
def get_user_posts(uid):
    return [to_public(row) for row in db.posts_by_uid(uid)]
```

区别不在行数，在**改需求时要把改动落在哪**。

## 我认为最重要的一条

> 好的代码读起来像在陈述问题本身，而不是在描述怎么解决它。

```
for post in posts:          # 读起来像「对每个帖子……」
    if post.is_solved:      # 「如果已经解决……」
        ...
```

业务语言写在代码里，而不是把实现细节铺开。

## 想听听

你们判断代码质量的第一直觉是什么？
"""
    },
]


def ensure_demo_user():
    """创建示例账号（如果不存在）。返回 uid。"""
    users = acct.load_users()
    for u in users.values():
        if u.get("name") == DEMO_USER:
            return u["id"]

    # accounts.register 返回的是**单个 dict**：
    #   {"ok": True, "token": ..., "user": {...}}
    #   {"ok": False, "error": "..."}
    # 不是 (ok, err, user) 三元组 —— 一开始按三元组解包，报
    #   "string indices must be integers"，因为把 dict 当成了 tuple。
    res = acct.register(DEMO_USER, "demo-not-a-real-password",
                        email=DEMO_EMAIL, handle=DEMO_HANDLE)
    if isinstance(res, dict) and res.get("ok"):
        return (res.get("user") or {}).get("id")
    err = res.get("error") if isinstance(res, dict) else res
    print("  注册失败: %s" % err)
    return None


def seed():
    db.init()
    uid = ensure_demo_user()
    if not uid:
        print("!! 无法创建示例账号")
        return 1
    print("示例账号: %s (uid=%s)" % (DEMO_USER, uid))

    conn = db._connect()
    added = skipped = 0
    for p in POSTS:
        title = PREFIX + " " + p["title"]
        # 按标题判重（forum 里没有现成的按标题查函数，直接查库）
        if conn.execute("SELECT 1 FROM posts WHERE title=?", (title,)).fetchone():
            skipped += 1
            continue
        post, err = fm.create_post(
            uid, DEMO_USER, title, p["body"],
            category=p["category"], tags=p.get("tags") or [],
            kind=p.get("kind") or "discuss")
        if post:
            added += 1
            print("  + %s" % title)
        else:
            print("  !! 失败: %s — %s" % (title, err))
    print()
    print("完成：新增 %d 篇，跳过 %d 篇" % (added, skipped))
    return 0


def remove():
    """删掉所有示例内容和示例账号"""
    db.init()
    conn = db._connect()
    rows = conn.execute(
        "SELECT id FROM posts WHERE title LIKE ?", (PREFIX + "%",)).fetchall()
    n = 0
    for r in rows:
        try:
            db._fts_del(conn, r["id"])
        except Exception:
            pass
        conn.execute("DELETE FROM replies WHERE postId=?", (r["id"],))
        conn.execute("DELETE FROM posts WHERE id=?", (r["id"],))
        n += 1
    conn.commit()
    print("删除示例帖子 %d 篇" % n)

    # 删示例账号
    users = acct.load_users()
    target = [k for k, v in users.items() if v.get("name") == DEMO_USER]
    if target:
        data = acct._load(acct.USERS_FILE, {})
        for k in target:
            data.pop(k, None)
        acct._save(acct.USERS_FILE, data)
        print("删除示例账号 1 个")
    else:
        print("示例账号不存在")
    return 0


if __name__ == "__main__":
    if "--remove" in sys.argv:
        sys.exit(remove())
    sys.exit(seed())
