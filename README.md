# xyskill

xyskill 是一个 Agent 技能合集。各个技能放在 [skills/](skills/) 下，可以按需安装。

**本次更新**　从仓库首页点进 [skills/](skills/) 就能看到技能目录，再选 `xys-demand-practice` 进入需求陪练。[更新日志](CHANGELOG.md)

```text
xyskill/
├── README.md
├── CHANGELOG.md
├── bin/                       安装器
├── package.json               npm 安装入口
└── skills/
    ├── README.md              技能目录
    └── xys-demand-practice/
        ├── SKILL.md
        ├── agents/
        └── references/
```

## 创业案例共读与需求判断 · 1.2.0

让能联网的 Agent 陪你读一门真实生意。你可以只听故事，也可以先拿当时的信息自己作判断。每例都有自己的进度，查实了什么、已经听过什么、下次还能看什么，都能接着聊。[查看 xys-demand-practice](skills/xys-demand-practice/)

## 把这个链接发给 Agent

> 帮我从 https://github.com/Neusmo/xyskill 安装 xys-demand-practice 1.2.0，按我的 Agent 使用的技能目录安装，装完核对版本。

支持读写本地文件的 Agent 可以下载 v1.2.0，把 `skills/xys-demand-practice` 整个目录放进自己的技能目录，核对 `SKILL.md` 中的版本和四份参考页。豆包工作在本机使用的目录是 `~/.agents/skills/`。支持导入 ZIP 的客户端也可从 [1.2.0 发布页](https://github.com/Neusmo/xyskill/releases/tag/v1.2.0)下载技能 ZIP。

## 用 npm 一条命令安装

电脑需要 Node.js 18 或更高版本、npm 和 Git。在终端运行以下命令。

```sh
npx --yes github:Neusmo/xyskill#v1.2.0
```

默认安装到 `~/.agents/skills/xys-demand-practice`。相同内容可以重复安装。若已有不同内容或同名软链接，安装器会给出位置，供你先备份。

Claude Code 用户可指定自己的目录。

```sh
npx --yes github:Neusmo/xyskill#v1.2.0 --dest ~/.claude/skills
```

若朋友直接发来了 npm 压缩包，在它所在的目录运行下面的命令。这条路径也适合先在自己的电脑试装。

```sh
npx --yes --package=./xys-demand-practice-1.2.0.tgz xys-demand-practice
```

## 开始试用

在 Agent 里打开新对话，选择该技能，或说「用 xys-demand-practice 跟我聊一个生意」。想自己判断就说「出一道题，我先想想」。想续上次的讨论，就说「上次那个案例，哪些账已经讲清，哪些还缺资料？」

档案放在当前可写工作区，也可以指定保存位置。在只支持聊天的环境，Agent 会给你一段能复制到下次对话的进度。
