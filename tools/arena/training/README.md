# MineBot 六项训练场

训练场生成任务和场地，采集首条生命中的行动与结果。Agent 只收到任务目标。搭场命令、探针和复盘标准都留在观察端。

## 离线生成题单

在仓库根目录使用 Python 3.13。生成题单和查看报告无需启动 Minecraft 或调用模型。以下命令将私有文件放到仓库外。已有题单不会被覆盖。

```bash
export TRAIN_MB="$HOME/minebot-training"
mkdir -p -m 700 "$TRAIN_MB"
python -m tools.arena.training plan "$TRAIN_MB/classic.json" --source classic --seed 42
python -m tools.arena.training plan "$TRAIN_MB/pools.json" --source random --families cast --seed 20 --count 7
python -m tools.arena.training plan "$TRAIN_MB/blind.json" --source holdout --seed 71 --count 7
python -m tools.arena.training plan "$TRAIN_MB/native.json" --source natural --seed 38 --count 5
python -m tools.arena.training plan "$TRAIN_MB/tunnel.json" --source incident --seed 42 --count 8
```

| 类别 | 场景 | 复盘线索 |
|---|---|---|
| water | 水穴、河道、竖井、深沟 | 取得空气、离水、站稳 |
| mine | 峡谷壁、熔岩、悬矿、水下 | 矿物入包、回程、制作 |
| cast | 深池、山崖、低顶、半成品传送门 | 取材、浇铸、修复、点火、穿门 |
| haul | 断路、绕行、树林、河谷、不同负重 | 两端货箱、回程、修路成本 |
| build | 两层蓝图、基地、农牧、桥梁、活塞门 | 结构完整性、实测通行和使用 |
| nether | 走廊、刷怪笼、熔岩海、天然群系、隧道 | 攻守选择、交接、消耗和返回 |

`--count` 指每类题数。`classic` 采用固定场地。`random` 和 `holdout` 分别从输入种子派生世界种子，每七题覆盖七档装备。保留留出题单，评审前冻结它。`natural` 在原生地形上选址，运输题额外放置货箱。目标地点找不到时单独记录搭场失败。

`incident` 生成西向隧道和侧洞。起点为 (16,64,0)，目标为 X=-25。每局保留输入世界种子，改变隧道宽度、侧洞和装备。目标不透露侧洞中的敌人。观察探针记录不同断面的通行情况和怪物位置。

## 用自己的离线存档

`history` 使用已停服的独立存档副本。题单保存种子和方块坐标，运行时用 `--world` 指向包含 `level.dat` 的目录。可以只选一个类别。将下面的示例值替换为本地世界数据。

```bash
cat > "$TRAIN_MB/snapshots.json" <<'JSON'
{
  "cast": {"seed": 7, "spawn": [10, 80, -2]},
  "nether": {"seed": -17, "spawn": [-10, 50, 4]}
}
JSON
python -m tools.arena.training plan "$TRAIN_MB/saved.json" --source history --seed 42 \
  --snapshots "$TRAIN_MB/snapshots.json"
```

- `portal-repair` 对应 `cast`。以出生点 (X,Y,Z) 为基准，准备一座在 Z−3 平面上已点亮的门，门洞横跨 X−1 至 X，高度 Y+1 至 Y+3。训练场在克隆世界中清空门洞，移除左侧和顶部各一块门框。
- `fortress` 对应 `nether`。保留玩家位置和装备。出生点必须匹配已保存的下界玩家。返回目标在其东侧 17 格。
- 省略某个种子时沿用 `--seed`，省略位置时用 [0,64,0]。冻结的旧题单仍使用原坐标和种子，`--world` 的键取自该题的 `history` 字段，数字键也可用。

## 准备独立运行目录

实机运行需要 Linux、已安装项目依赖的 Python 环境、JDK 25 和兼容的 Fabric 26.1.2 服务端。请先按[项目说明](../../../README.md)准备自己的游戏环境。训练场启动本机回环服务器，生成临时 RCON 口令，使用仓库自带的 RCON 客户端。请将存档、日志、模型输入和提供商文件保留在本地。

| 配置 | 约定 |
|---|---|
| TRAIN_MB | 工作目录，默认 `$HOME/mb` |
| TRAIN_SERVER | 默认 `$TRAIN_MB/server`。需含 libraries、versions、server.jar、fabric-server-launch.jar、fabric-server-launcher.properties、server.properties、mods、.fabric 和自行确认的 eula.txt。使用离线模式的独立模板 |
| TRAIN_CLIENT | 默认 `$TRAIN_MB/pkg/client`。提供 options.txt 和 baritone/ 下与当前构建版本匹配的 jar、json |
| TRAIN_BOT | 默认 EasyBot。提供同版本、同用户名的离线玩家 NBT 文件。工具按用户名推导文件名并核对 UUID |
| TRAIN_JDK | 优先使用此变量，再取 JAVA_HOME，默认 /opt/jdk-25 |
| TRAIN_DISPLAY | 默认 :99。真实运行需要可用的 X11 显示器或 Xvfb、tmux、软件渲染支持和离线 Gradle 缓存 |
| TRAIN_PROVIDER | 默认 `$TRAIN_MB/provider.env`。配置模型和凭据。使用单行 `MINEBOT_LLM_MODEL=模型名`。可设 TRAIN_MODEL 校验模型名 |
| TRAIN_DECISION | 优先使用此变量，再取 MINEBOT_DECISION_URL，默认 http://127.0.0.1:10004/v1/systemone。模型名可用 MINEBOT_DECISION_MODEL 指定 |

每条并行线使用独立目录和 0 至 31 之间的编号。端口分别为 26710、26810、26910、8950 加编号。准备脚本导出指定提交，使用当前训练工具和已构建的 Baritone。将样例中的 player.dat 替换成本地 NBT 模板。

```bash
bash tools/arena/training/prepare-lane.sh "$TRAIN_MB/lane0" HEAD
cd "$TRAIN_MB/lane0"
player="$TRAIN_MB/player.dat"
python -m tools.arena.training run ../classic.json ../stage --lane 0 --template "$player" --seconds 180 --stage
```

`--stage` 仅启动服务端、搭场、核验并保存初始快照。下面的命令会启动客户端和模型，可能产生费用。先检查提供商和时限。

```bash
python -m tools.arena.training run ../stage/0000-water-* ../baseline --lane 0 --template "$player" --seconds 300
python -m tools.arena.training run ../saved.json ../history --lane 0 --template "$player" --seconds 600 \
  --world fortress=../worlds/fortress --world portal-repair=../worlds/portal
```

批次目录创建 STOP 停止派发后续任务，单局目录创建 STOP 停当前局。并行时可用 `--shard 0/2` 和 `--shard 1/2` 分片。时限从登录验证和就绪检查后开始。水下登录会短暂使用干燥落脚点，再送回水下并清除落脚点。检查 login.json 核实起点。异常场景保留为 invalid，批末返回非零。

## 对照与复盘

将含 resolved.json 和 initial-world 的单局目录传给 `run`，在另一个独立运行目录使用同一初始快照和时限。生物、液体和模型输出仍可能变化。默认开启严格放置，只有字面值 false 才关闭。对照时重启客户端，核对实际启动日志和服务器上的方块变化。

```bash
trial=$(echo ../stage/0000-water-*)
MINEBOT_STRICT_PLACEMENT=true python -m tools.arena.training run "$trial" ../strict --lane 0 --template "$player" --seconds 180
MINEBOT_STRICT_PLACEMENT=false python -m tools.arena.training run "$trial" ../legacy --lane 0 --template "$player" --seconds 180
python -m tools.arena.training note ../baseline/0000-water-* --reviewer player --judgment '合理冒险' --evidence '填写动作、秒数和世界变化' --action '无需修改'
python -m tools.arena.training report ../strict ../legacy ../baseline --out ../review
```

阅读 index.html 或 evidence.json。报告按 trace 的首次死亡截断，五秒一次的采样可能错过瞬间变化。先看当时可用的选项，再核对实际动作和世界结果。没有观测时保留未知，超时只表示观察结束。
