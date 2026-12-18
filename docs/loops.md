# 在其他开源项目运行三个 Loop

## 部署选择

使用 [README 的安装命令](../README.md)。`ship-loops` 与 `python3 -m loops` 共用一个入口。控制器支持公开 github.com 仓库。观察模式可直接监听源仓库。自动模式要求已存在的可写直接 fork，目标默认使用 fork 默认分支，可用 `--branch` 改名。仓库管理员仍需决定哪些保护规则和必要检查适用。安装不会改动 Actions 设置。

在启动服务前做一次演练，可以加 `--no-start`。下面示例在 Mac 或 Linux 本机部署标准库 Python 项目的控制器。让测试镜像包含 Python 3、/bin/sh 和全部所需依赖。使用经过审查的镜像，条件允许时固定摘要。自动提交只涉及精确允许的现有源码和一个新建的 Python 回归脚本。其他语言需要在镜像中提供对应运行时，使用 `--guidance` 告诉生成器如何从 Python 调用它。

```bash
P="$HOME/.local/share/ship/sample"
ship-loops --home "$P" install ORG/PROJECT --target ME/PROJECT --no-start \
  --mode auto --branch main --allow src/parsers/ --tests tests/ \
  --image python:3.12-slim --test 'python3 -B -m unittest discover -s tests -v' \
  --guidance 'Import from src.parsers. Use only the standard library.' \
  --prefix ship-v0.1. --release local
ship-loops --home "$P" ci
ship-loops --home "$P" start
ship-loops --home "$P" status
```

`ci` 对本机最近一次获取的目标 SHA 重放项目命令。它不发布。自动模式下 `once` 会真的执行一个完整周期，包括可能的写操作。用 `stop` 停止后台任务后才可前台运行 `once` 或 `watch`。macOS 通过 LaunchAgent 常驻，需图形用户登录，Linux 使用 systemd 用户服务。后台会话本身必须能访问 gh、codex、Docker 和网络，配置只传递 PATH，不保存终端里的令牌。

## 实现

1. [upstream.py](../loops/upstream.py) 用 GraphQL 分页拉取 Issue 和 PR，先处理最近更新和开放项，再续传历史。SQLite WAL 记录游标和水位，增量重叠五分钟。保存标题、正文、状态、时间、PR SHA 和分支等字段。没有复制全部讨论、附件或审查线程。
2. [review.py](../loops/review.py) 调用临时的 `codex exec`，用 JSON Schema 约束输出。每轮每类最多 3 条。PR 仅读取最多 15 个文件的局部 diff，合计最多 5600 字符。修订键由更新时间和 PR head 组成。不同进程通过本地记录交接，不需要始终打开聊天窗口。除公开搜索外，禁用网页搜索、shell、应用和 MCP 配置，所有外来正文和代码均按不可信数据处理。
3. [loop.py](../loops/loop.py) 和 [author.py](../loops/author.py) 按低风险、开放状态、非草稿、路径匹配等条件选择候选。用 fork 文件和相关问题独立生成精确替换，不检出或执行上游 PR。仅支持小范围源文件，最多改 3 个已存在的源文件。没有可验证补丁时记为 held。中高风险只分析。自动引擎不会代表上游对外发言。
4. [validate.py](../loops/validate.py) 和 [checks.py](../loops/checks.py) 在禁网、只读、无宿主凭据、非 root 的 Docker 中先证实原版断言失败，再让新版通过并跑项目命令。另一次独立 Codex 复核后才能推送分支。测试命令由本机维护者提供，应确保找不到测试时也会失败。离线测试和模型复核仍可能漏掉回归。
5. 只向目标 fork 写入 `issue-ship/regression` 状态和 PR。合并前核对来源修订、head、base、审查、状态与检查，发起绑定 head SHA 的 squash。GitHub 无法原子锁定 base，合并后再校验父提交和树。运行中检查会等待，遗留排队工作流可能阻塞合并。请勿让自托管 runner 直接执行公共 PR 的任意脚本。
6. [deploy.py](../loops/deploy.py) 按第一父链逐个处理新提交，包括人工合并和直接推送。初次基线为 `ship-v0.1.1`，后续每个成功版本加一。主分支被改写、测试失败、部署脚本失败、版本冲突时停止发布。保持状态目录，恢复后继续。正式发布仅在显式 `--release github` 时开启，基线不会公开发布。回执仅写在 fork 的自动 PR。
7. [reflect.py](../loops/reflect.py) 检查最近合并和当前版本，失败写 `state/hold`。复盘规则进入本地 ENGINEERING.md 和下轮生成提示，不允许模型自行放宽门槛。若安装 Ruff，还会输出可审阅的 `state/cleanup.patch`，不会自行提交这个清理补丁。

通用版由一个受文件锁保护的串行调度器运行。长时间同步、模型调用和构建可能延后下一轮。Dify 专用版使用多个独立 LaunchAgent。两种部署均无每日次数限制，仍受 GitHub 速率、模型用量和机器资源限制。

## 应用部署

`--deploy` 指定外部可信可执行文件的绝对路径。每次运行按顺序接收提交 SHA、版本和临时源码目录，首次安装也执行。脚本应按 SHA 幂等处理，自行完成构建、切换、健康检查、失败恢复并以非零值报告异常。临时目录在返回后清理，持久数据放在目录外。控制器不会自动推断项目的生产配置。没有部署脚本时，版本表示通过本地测试的代码快照。不要在宿主机直接执行不可信源码，尤其不要把部署脚本指向受自动修改的仓库文件。

## 社区与日报

在状态目录创建权限为 0600 的 `feeds.json`，可参考 [公开来源示例](../examples/dify/feeds.example.json)。未配置时全部关闭。

```bash
install -m 600 examples/dify/feeds.example.json "$P/state/feeds.json"
ship-loops --home "$P" report
ship-loops --home "$P" report --scheduled
```

- X 使用 accounts 监控账号和提及，公开搜索结合 oEmbed 核验链接与正文。可在私有配置中设置 x_bearer 改用 API，query 可覆盖查询。用 `--cheap-model` 指定本机可用的低成本模型，否则沿用默认模型。
- Discord 的 invite 和 guild 仅核验公开邀请与相关引用。读取频道需要已授权的 discord_bot 及可选的 channels ID 数组，未指定时选择最多 8 个支持类文本频道。只接入有权将内容提交给模型的频道。Reddit 公开线索只参加评审。社区轮询为抽样，可能遗漏更新或删除。
- [daily.py](../loops/daily.py) 以北京时间 09:30 为边界，按左闭右开统计 Issue、上游 PR、目标分支实际合并的 PR 和版本明细。GitHub 不可用时标记待核实。首次安装、失败和重复轮询不计更新数。每天写入 `$P/daily-YYYY-MM-DD.md`。默认不向任何外部服务发送报告。现有定时助手可调用 `ship-loops --home "$P" report --scheduled`，另取 status 报告运行状态。

## 暂停与恢复

`pause` 阻止通用服务发起新的评审、社区采集、写操作和部署，同步、报告和审计仍运行。已发出的外部请求可能继续。`resume` 仅撤销主动暂停。发现 `state/hold` 时检查记录并修复后再手动解除。失败原因见 `state/task-*.json`、`state/loop.json`、`state/reflect.json` 和 `state/deploy.json`。macOS 服务日志在项目目录的 service.log，Linux 查看对应的用户服务日志。保存整个目录用于迁移，切勿把状态目录放进仓库或交给多个写入进程。

## 本地验证

```bash
python3 -m unittest discover -s tests -v
python3 -m unittest discover -s examples/dify -v
SHIP_TEST_IMAGE=python:3.12-slim python3 -m unittest discover -s tests -p test_loops.py -v
```

最后一条还会使用指定的本地 Docker 镜像验证旧版失败、新版通过和项目测试。其余测试不需要联网、凭据或 GitHub 写入权限。
