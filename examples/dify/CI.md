# Mac mini 上的 Dify CI

项目配置绑定到 `weepsdanky/dify`。上游源码和工作流以该 fork 同步到的版本为准。核对过的[工作流目录](https://github.com/weepsdanky/dify/tree/df3d154b0e80461d19856bada3badf37eb3ff389/.github/workflows)包含测试、发布、内部部署和社区机器人。这里迁移的是本地测试职责。GitHub Actions 保持关闭。

## 一次 PR 如何处理

1. LaunchAgent `local.difyship.prci` 每 60 秒分页查看 fork 的所有开放 PR，包括草稿。每个 PR、head、base 组合检查一次。轮询只看到最新版本，短时间内连续推送可能合并为一次检查。
2. 获取 GitHub 生成的合并提交，核验两个父提交，导出独立目录。合并冲突或引用变动会留下异常记录并重试。提交状态为 `dify-mini/incremental`。自动合并还要求本地通过记录、独立审查和已有回归门槛。人工合并仍由维护者控制。
3. Python、JS、TS、JSON 按变更文件检查。API 选取已有对应模块及修改过的单测，迁移和模型改动增加离线 SQL。Agent、Go、CLI、SDK、UI、Web、E2E 支持代码按路径路由到各自的测试。没有映射的 API 模块会挡住自动合并。仅文档改动可能只有路径和语法筛选。
4. PR 测试运行在无网络、非 root 的临时容器内，使用预装依赖。只读挂载或标准输入传源码，无宿主 Git 历史、令牌和 Docker socket。依赖发生变化时可能需要先更新可信基线镜像。PR 自带的工作流不会在主机上执行。上游 PR 只进入既有同步和评审队列。

## 夜间任务与上游对应关系

北京时间 01:00 运行 `local.difyship.nightly`。主机时区须为上海。LaunchAgent 依赖图形会话，登录后会尝试补跑。夜间任务固定本地最近抓取的 `origin/main`，串行执行，保留日志 14 天。中断后同日同 SHA 重新启动会复用已通过的任务。前置任务失败会阻塞依赖项，其他检查继续。流程在独立 VM 执行可信主分支代码，包含构建脚本、Docker、测试数据库和临时管理员。禁止把生产凭据、生产数据或宿主目录挂进 VM。

| 上游入口 | 在本地执行的内容 |
|---|---|
| main-ci、api-tests | 读取 API 测试步骤。两片单测、控制器、工作流和工具中间件。上游计时数据下载失败时按文件分配 |
| db-migration-test、mysql-transaction-tests、db-compatibility-matrix | PostgreSQL 15–18、MySQL 8.0 和 8.4 的迁移与容器集成测试，含 MySQL 事务套件。PostgreSQL 每个版本分三批重建 fixture，限制临时盘使用 |
| web-tests、dify-ui-docs-tests | Web 单元四片、浏览器两片、组件视觉测试、UI 和文档构建 |
| web-e2e、accessibility-e2e、post-merge | Cucumber 场景校验与支持单测、Web 构建、Chromium 三片、WebKit 冒烟、WCAG AA。真实模型后置套件需要测试凭据 |
| dify-agent-tests、sandbox-runtime-tests、cli-tests、tool-test-sdks | Agent pytest、Go race 和集成、CLI 本地 E2E 与 dev-proxy、Node SDK 测试和构建入口验证 |
| style、knowledge-fs-ci、pyrefly | 类型、导入与生成物、差异约束、KnowledgeFS 的质量与向量检查、类型覆盖报告。比较基线为上次本地快照 |
| vdb-tests、vdb-tests-full | 分开运行 9 个本地服务组合。镜像需支持 arm64，私有或托管后端需要另行准备 |

`guest_step.py` 用 YAML BaseLoader 从可信快照提取指定步骤，步骤丢失、歧义、未展开的 GitHub 表达式均使检查失败。其他步骤在 `guest_ci.sh` 调用相同的 vp、pytest、make、Go 或项目脚本。为限制内存，pytest 并发设为 2，Next.js 使用 webpack 单工作进程，修改只存在于临时快照。浏览器构建沿用上游哈希校验。每个检查有超时，宿主剩余空间低于 13 GiB 后停止启动新任务。

本地 Linux arm64 与上游多平台执行环境有差异。没有重放远程 CLI 登录和生产冒烟、全部托管向量库、云部署和镜像发布、PR 标签及评论、Codecov 上传、跨提交 bundle 体积与 Pyrefly 评论。带外部账号的场景可能跳过。测试环境专用的模型配置可置于虚拟机 `~/external.env`，只在后置套件中加载。缺少此文件会显示缺凭据。不要在此文件复用生产密钥。夜间失败显示在日报和监控中，已上线应用不自动回滚。

## 在已有 DifyShip 实例上配置

此示例要求先有项目专用的 DifyShip 目录、镜像和登录环境。其他项目从[通用控制器](../../README.md)开始，替换路径匹配、验证指令、目标仓库和状态名。用 Apple Silicon、Lima 2.3.1 和 Ubuntu 24.04 arm64 验证。预留充足的 SSD 空间，建议新环境至少留出 60 GiB。创建 VM 前核验 Ubuntu 发布的 SHA256 并在 YAML 中固定镜像摘要。已有 VM 请勿重复创建。

1. 把实例脚本放入 `~/DifyShip/bin`，解引用 `checks.py` 的相对链接。Lima 的 bin 和 libexec 放在 `~/DifyShip/ci-tools` 下。用 `ci-tools/bin/limactl start -y ./dify-ci.yaml` 新建 VM。
2. 在 VM 安装 `docker.io docker-compose-v2 build-essential jq unzip golang-go libpq-dev pkg-config libgomp1 libmagic1 python3-yaml`，用户加入 docker 组并重新登录。准备 8 GiB 交换空间，确保 Docker 和测试工具可访问软件源。把 `guest_tools.py` 传入 VM 运行，准备 Node 24、pnpm 12、Bun 1.4.5、uv。创建 `~/ci.env`，至少写入 `export PATH="$HOME/.local/bin:$PATH"`。启用代理时让本机和 Docker 服务名绕过代理。预拉取 `node:24-bookworm-slim`，在 VM 内针对可信快照预热 Go 工具链和模块。
3. Mac 上的 `dify-ci-agent:1` 通过 `Dockerfile.agent-ci` 构建。构建上下文只放可信基线的 `dify-agent/pyproject.toml` 和 `dify-agent/uv.lock`。其他依赖包括原有 `difyship-check:1`、`dify-loop:1` 和本地 API 运行镜像。
4. 在 Mac 的 `~/DifyShip` 执行 `source bin/session` 和 `python3 bin/install.py`。安装器注册所有实例任务。第一次运行会下载依赖和浏览器。更新工具后可手动复测。

## 操作和排障

桌面「Dify 本地 CI.command」选 7 强制重跑开放 PR，选 8 手动运行一次全量，选 9 查看日志。终端也可以执行以下命令。

```bash
cd ~/DifyShip
source bin/session
python3 bin/prci.py --force
python3 bin/nightly.py --now
python3 bin/daily.py
launchctl print "gui/$(id -u)/local.difyship.nightly"
```

检查 `state/prci.json`、`state/nightly.json` 和 `logs/nightly/`。日报以北京时间 09:30 分界，包含检查的 SHA、状态、耗时与日志名。全量运行未结束时保留进行中状态。控制器只收录计数和状态，不把原始 PR 输出贴到 GitHub。手动强制重测会写回 fork 的提交状态。
