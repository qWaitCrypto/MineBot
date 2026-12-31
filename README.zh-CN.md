# MineBot

**用一句话给出目标，看它自己在《我的世界》里想办法。**

[English](README.md) · [快速开始](#离线检查) · [第一局](#本地运行) · [详细配置](CONFIGURATION.md) · [工作原理](ARCHITECTURE.md)

开发预览版 · Minecraft Java **26.1.2** · Linux 或 WSL2 · [MIT](LICENSE)

![MineBot 从林间基地出发，前往末地](assets/readme/hero.webp)

**[B 站实机全程 · 从空手开局到击败末影龙](https://www.bilibili.com/video/BV14Z2xzpEHj/)**

普通难度 · 世界种子 `1181451838371446027`<br>
Agent `gpt-6.3-astra` (medium) · Decision `strands-decider-31B`

- **真实客户端**。MineBot 通过 Fabric 模组操作 Minecraft Java 版角色。服务端无需安装 MineBot，也无需给机器人管理员权限。
- **异步行动**。角色移动和应对危险时，Agent 可以同时规划下一步。
- **开放目标**。你可以中途改变目标。Agent 自己选路线、判断开放任务是否完成，屠龙也没有预设通关流程。

## MineBot 如何行动

比如你让它做一面盾牌。Body 还在砍树时，Agent 就能开始规划去哪里找铁。路上遇到骷髅，Decision 可以临场决定撤退。Agent 拿到新的观察结果后，可以换个矿洞继续找铁。

![MineBot 运行原理图。Agent 异步规划，Decision 临场决策，两者共用一个 Body，并从游戏世界获得反馈。](assets/readme/agent-harness.png)

实线表示谁在控制角色。青色虚线表示游戏里的变化和动作结果如何反馈给 Decision 和 Agent。

| 层级 | 何时工作 | 职责 |
| --- | --- | --- |
| [Agent](minebot/app/session.py) | 每轮规划时 | 编写动作程序、设定优先级、调整计划。 |
| [Decision](minebot/app/decision_client.py) | 局势变化时 | 决定继续工作、中断、迎战或撤退。 |
| [Body](minecraft/client/body/) | 每个游戏刻 | 移动、瞄准、使用物品，反馈实际结果。 |

## 两种运行方式

准备一个支持工具调用的语言模型就能开始第一局。可以先不搭建 Decision 服务。

| 模型配置 | 可以尝试的任务 |
| --- | --- |
| 仅接入 Agent | 采集木材、搭建庇护所、结伴探索。遇险时只有有限的本地应急反应。 |
| Agent + [Decision 服务](CONFIGURATION.md#decision-service) | 尝试战斗和远征。战术模型能根据局势中断工作，处理威胁后交还控制权。 |

仓库包含 Agent 运行时、Fabric 模组和 Decision 客户端。Agent 模型由你提供。可选的 Decision 服务端和权重需另行准备。

## 离线检查

在 Linux 或 WSL2 上准备好 Git 和 Python 3.13。以下命令会安装启动器并检查仓库。

```bash
git clone https://github.com/qWaitCrypto/MineBot.git
cd MineBot
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[test]'
minebot --help
python -m pytest -q
```

看到帮助和测试通过即可继续。以上检查不会启动游戏或调用模型。新开终端后，先进入仓库并执行 `source .venv/bin/activate`。

## 本地运行

### 1. 准备世界，构建客户端

客户端需要 JDK 25、Bash、`ss` 和图形桌面。支持 WSLg 的 Windows 主机也可以运行。

建议使用新建的本地测试世界。机器人会挖方块、取走物品、改变地形。服务端无需安装 MineBot 模组，也无需授予管理员权限。

在独立目录启动你自己的 26.1.2 服务端。第一次启动按服务端提示完成设置。只在隔离的本机测试服使用离线名字，停服后在 `server.properties` 中设置下面几项，再重新启动服务端。

```properties
server-ip=127.0.0.1
server-port=25565
online-mode=false
enable-rcon=false
```

共享服务器请保持账号验证开启，并确认允许机器人加入。详见[账号与服务器配置](CONFIGURATION.md#server-profiles)。

回到仓库目录，确认 Java 主版本为 25，再构建客户端。首次构建会下载依赖。

```bash
java -version
(cd minecraft && ./gradlew :client:body:build)
```

### 2. 配置模型

```bash
minebot init
```

打开命令打印的配置文件，默认在 `~/.config/minebot/runtime.env`。重复初始化会保留已有文件。使用兼容 Chat Completions 的模型时，编辑已有配置行即可。

- `MINEBOT_LLM_MODEL` 填支持工具调用的模型名。
- `MINEBOT_LLM_API_KEY` 填自己的密钥。
- 如果服务商有专用接口，取消 `MINEBOT_LLM_BASE_URL` 前面的注释，填入接口地址。
- 将 `MINEBOT_AGENT_LANGUAGE` 改为 `Chinese`，让 Agent 用中文回复。

模型请求会发送游戏观察数据，也可能产生费用。使用其他接口或登录方式时，参见[模型配置](CONFIGURATION.md#agent-provider)。

### 3. 开始第一局

保持服务端运行，先检查连接。

```bash
minebot doctor
```

确认输出中的模型、角色名、服务器地址和游戏版本正确。首次出现“没有运行中的客户端”是正常的。这个检查不验证模型能否实际回复。

```bash
minebot "收集三块原木，告诉我找到了什么。"
```

等客户端进入世界，观察它如何寻找树木、砍树和拾取掉落物。背包里出现三块原木，就能确认这一趟的实际结果。

在面板按 `:`，就能在同一个世界里换个目标。

- “在村子水井旁搭个带顶的长椅，别挡住小路。”
- “陪我下矿，我挖隧道，你沿路插火把。”
- “击败末影龙。”

## 观看和接管

![终端面板显示当前目标、操作和游戏状态](assets/readme/panel-overview.webp)

| 操作 | 按键或命令 |
| --- | --- |
| 给 Agent 发消息 | `:` |
| 切换页面、查看详情 | `Tab`、`Enter` |
| 帮助、暂停、取消当前动作 | `?`、`p`、`!!` |
| 退出面板，保留后台会话 | `Ctrl+D` |
| 重新连接 | `minebot attach` |
| 停止会话并关闭本次启动的客户端 | 连按两次 `q` |

以上按键适用于默认交互模式。遇到问题可以查看[故障排查](SUPPORT.md#troubleshooting)和[会话日志](CONFIGURATION.md#sessions-and-logs)。公开反馈时请去掉密钥、登录链接和私人存档。

## 文档与开发

- [详细配置](CONFIGURATION.md)介绍模型、账号和服务器设置。
- [工作原理](ARCHITECTURE.md)从一个请求讲到游戏里的实际动作。
- [测试指南](TESTING.md)涵盖离线检查、客户端测试和实机验证。
- [参与开发](CONTRIBUTING.md)说明如何提交修复或提供可复现的游戏场景。
- [使用支持](SUPPORT.md)列出支持的平台和常见故障的排查步骤。

MineBot 自有代码使用 [MIT 许可证](LICENSE)。[第三方组件](THIRD_PARTY.md)有各自的授权条款。MineBot 是独立项目，与 Mojang Studios 和 Microsoft 无隶属关系。
