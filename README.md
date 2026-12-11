# xyskill

xyskill 是一个 Agent 技能合集。各个技能放在 [skills/](skills/) 下，可以按需安装。版本号跟着各自的技能走，工具箱暂不设统一版本号。

**本次更新**　需求陪练 1.3.3 能接着上次的案例查经营账。新增的 xys 商业导师 0.1.0 可以陪你比较同一个商业决定的两种做法。[技能目录](skills/) · [更新日志](CHANGELOG.md)

```text
xyskill/
├── README.md
├── CHANGELOG.md
├── bin/                       安装器
├── package.json               需求陪练的 npm 包清单
└── skills/
    ├── README.md              技能目录
    ├── xys-demand-practice/
    │   ├── SKILL.md
    │   ├── agents/
    │   ├── references/
    │   └── scripts/
    └── xys-business-mentor/
        ├── SKILL.md
        ├── agents/
        └── references/
```

## 创业案例共读与需求判断 · 1.3.3

回到原项目，就能找到放在项目外的案例库；说“接着讲”时，教练先核对还欠哪笔经营账。选新案例会优先查能检验当事人决定的记录，例如招股书与后续披露、订单、工时或成本。[查看 xys-demand-practice](skills/xys-demand-practice/) · [1.3.3 发布页](https://github.com/Neusmo/xyskill/releases/tag/xys-demand-practice-v1.3.3)

## xys 商业导师 · 0.1.0

带来一家真实公司、自己的生意或一个假设，导师会从你眼前要作的决定进入，按问题选择有出处的方法。它可以把蒂尔的价值捕获、巴菲特与芒格的经营和投资判断、科斯拉的风险验证放到同一个决定下比较，检验你的判断，并指出哪些事实会让建议改变。[查看 xys-business-mentor](skills/xys-business-mentor/) · [0.1.0 发布页](https://github.com/Neusmo/xyskill/releases/tag/xys-business-mentor-v0.1.0)

## 安装技能

在要使用技能的项目目录运行下面的命令，两项技能会装到该项目的 `.agents/skills/`。

```sh
npx --yes skills@1.10.1 add Neusmo/xyskill --skill xys-demand-practice xys-business-mentor --agent codex --copy -y
```

只安装需求陪练：

```sh
npx --yes skills@1.10.1 add Neusmo/xyskill --skill xys-demand-practice --agent codex --copy -y
```

只安装商业导师：

```sh
npx --yes skills@1.10.1 add Neusmo/xyskill --skill xys-business-mentor --agent codex --copy -y
```

已经安装 1.2.0 的用户可以直接把这句话发给 Agent。

> 请从 https://github.com/Neusmo/xyskill 把我的 xys-demand-practice 就地升级到 1.3.3，找到原技能目录，用该版本的安装器升级，并对照发布标签核对安装文件。

```sh
npx --yes github:Neusmo/xyskill#xys-demand-practice-v1.3.3
```

这条升级命令默认使用 `~/.agents/skills`。原技能在其他目录时，在命令末尾加 `--dest <原技能父目录>`，例如 `--dest ~/.claude/skills`。

技能发布页：[需求陪练 1.3.3](https://github.com/Neusmo/xyskill/releases/tag/xys-demand-practice-v1.3.3) · [xys 商业导师 0.1.0](https://github.com/Neusmo/xyskill/releases/tag/xys-business-mentor-v0.1.0)

也可以把这句话发给 Agent，同时安装两项并核对：

> 请用 npm 命令从 https://github.com/Neusmo/xyskill 同时安装 xys-demand-practice 1.3.3 和 xys-business-mentor 0.1.0 到我使用的技能目录，装好后分别核对版本。

## 开始试用

在 Agent 里打开新对话，选择技能，或说「用 xys-demand-practice 跟我聊一个生意」或「用 xys-business-mentor 和我讨论这个商业决定」。想自己判断就说「出一道题，我先想想」。想续上次的讨论，就说「上次那个案例，哪些账已经讲清，哪些还缺资料？」

档案放在当前可写工作区，也可以指定保存位置。在只支持聊天的环境，Agent 会给你一段能复制到下次对话的进度。
