# Mac mini 上的 Dify CI

项目配置绑定到 `weepsdanky/dify`。上游源码和工作流以该 fork 同步到的版本为准。核对过的[工作流目录](https://github.com/weepsdanky/dify/tree/df3d154b0e80461d19856bada3badf37eb3ff389/.github/workflows)包含测试、发布、内部部署和社区机器人。这里迁移的是本地测试职责。GitHub Actions 保持关闭。

## 一次 PR 如何处理

1. LaunchAgent `local.difyship.prci` 每 60 秒分页查看 fork 的所有开放 PR，包括草稿。每个 PR、head、base 组合检查一次。轮询只看到最新版本，短时间内连续推送可能合并为一次检查。
2. 获取 GitHub 生成的合并提交，核验两个父提交，导出独立目录。若 GitHub 预合并引用停留在旧基线，且 head 未变化、分支只有一个直接基于主线的提交、旧基线是当前基线祖先，则用 git merge-tree 在本地生成待测树，并在提交状态和日报标明。发生冲突、无法证明共同祖先或提交漂移时停止。自动合并仍需核验 GitHub 预合并结果。提交状态为 `dify-mini/incremental`。自动合并还要求本地通过记录、独立审查和已有回归门槛。人工合并仍由维护者控制。
3. Python、JS、TS、JSON 按变更文件检查。前端改动在离线容器中额外运行项目的 vp check，报告格式、Lint 和类型错误。API 选取已有对应模块及修改过的单测，迁移和模型改动增加离线 SQL。Agent、Go、CLI、SDK、UI、Web、E2E 支持代码按路径路由到各自的测试。没有映射的 API 模块会挡住自动合并。仅文档改动可能只有路径和语法筛选。
4. 增量检查按 PR 编号加锁，取 Git 快照时单独加锁。Web 相关用例最长运行 90 分钟。等待 Web 时其他工单可继续处理。机器人分支遇到 main 前进时，先核对来源、已部署的基线和受影响文件。文件有重叠时停止。无重叠才重新跑反例、修复验证和独立审查。若 GitHub 预览仍滞后，只允许仓库自己的 `codex/loop-*` 分支通过指定旧 head 的 update-branch 接口同步。核对父提交顺序与完整代码树后，对新 head 重跑检查。最终预览必须与审查的树一致。
5. 主分支中只涉及 Web 工具模块和回归脚本的更新，使用单独的 `~/release-web` 目录离线安装已缓存依赖并构建。按提交核验代码树，打包并冒烟后才允许部署。成功或失败都会清除此目录。运行中的夜间快照保持独立。
6. 只有未开 PR、没有已推送提交且因为来源变化或找不到安全实现而挂起的任务，才会在上游修订并通过新的低风险评审后重新参与选择。
7. PR 测试运行在无网络、非 root 的临时容器内，使用预装依赖。只读挂载或标准输入传源码，无宿主 Git 历史、令牌和 Docker socket。依赖发生变化时可能需要先更新可信基线镜像。PR 自带的工作流不会在主机上执行。上游 PR 只进入既有同步和评审队列。
8. 增量测试失败时立即挂起，重复轮询同一结果不计作复测。已审查的机器人 PR 仅因增量失败而挂起时，若同一 head 在当前已部署基线上出现更新的成功复测结果，且已回写 GitHub，自动恢复 PR 检查。恢复后仍检查来源、基线、代码树、评审和全部提交状态。其他挂起原因保持不变。

## 夜间任务与上游对应关系

北京时间 01:00 运行 `local.difyship.nightly`。主机时区须为上海。LaunchAgent 依赖图形会话，登录后会尝试补跑。夜间任务固定本地最近抓取的 `origin/main`，串行执行，保留日志 14 天。同日恢复未完成的任务时，若原提交仍是 main 的祖先，继续使用该提交并复用已通过的步骤。工作区不匹配则重建快照，缺少 Web 构建指纹则重跑构建。前置任务失败会阻塞依赖项，其他检查继续。内部快照通过 Git 的 commit-tree 创建，防止开发提交钩子改写待测源码。仓库级检查仍由 ts-style 运行。流程在独立 VM 执行可信主分支代码，包含构建脚本、Docker、测试数据库和临时管理员。禁止把生产凭据、生产数据或宿主目录挂进 VM。

| 上游入口 | 在本地执行的内容 |
|---|---|
| main-ci、api-tests | 读取 API 测试步骤。两片单测、控制器、工作流和工具中间件。上游计时数据下载失败时按文件分配 |
| db-migration-test、mysql-transaction-tests、db-compatibility-matrix | PostgreSQL 15–18、MySQL 8.0 和 8.4 的迁移与容器集成测试，含 MySQL 事务套件。PostgreSQL 每个版本分三批重建 fixture，限制临时盘使用。MySQL 每个版本的容器集成测试限时 75 分钟 |
| web-tests、dify-ui-docs-tests | Web 单元四片、浏览器两片、组件视觉测试、UI 和文档构建 |
| web-e2e、accessibility-e2e、post-merge | Cucumber 场景校验与支持单测、Web 构建、Chromium 三片、WebKit 冒烟、WCAG AA。真实模型后置套件需要测试凭据 |
| dify-agent-tests、sandbox-runtime-tests、cli-tests、tool-test-sdks | Agent pytest、Go race 和集成、CLI 本地 E2E 与 dev-proxy、Node SDK 测试和构建入口验证 |
| style、knowledge-fs-ci、pyrefly | 类型、导入与生成物、差异约束、KnowledgeFS 的质量与向量检查、类型覆盖报告。比较基线为上次本地快照 |
| vdb-tests、vdb-tests-full | 分开运行 9 个本地服务组合。镜像需支持 arm64，私有或托管后端需要另行准备 |

`guest_step.py` 用 YAML BaseLoader 从可信快照提取指定步骤，步骤丢失、歧义、未展开的 GitHub 表达式均使检查失败。其他步骤在 `guest_ci.sh` 调用相同的 vp、pytest、make、Go 或项目脚本。为限制内存，pytest 并发设为 2，Next.js 使用 webpack 单工作进程，修改只存在于临时快照。浏览器构建沿用上游哈希校验。增量容器、Web 发版构建、大型 Web 测试、数据库容器矩阵和高内存集成任务通过同一把文件锁错峰执行。共享 web/utils 的关联用例使用单进程运行，其他关联用例最多并发两个进程。每个检查有超时。UI 单测和视觉测试关闭 Vitest 追踪录制，继续执行原有断言。CLI 本地测试命令清除机器继承的代理变量，保证模拟请求不会额外注册代理清理回调。未提供 CLI E2E 源文件时保留原测试命令的失败结果。

### 磁盘与退出清理

- 主机将 `guest_guard.py` 通过标准输入传给专用的 `lima-dify-ci`，即使虚拟机写不进新文件，也能先清理再上传脚本。虚拟机需要本地默认 Docker 上下文、免交互 sudo 与支持 fstrim 的磁盘。不要与其他项目共享这台虚拟机。
- 全量和修复任务共用锁。准备前和结束时回收临时快照、浏览器追踪、报告、构建目录及 pnpm 元数据，执行 fstrim。各步骤退出后清理 Testcontainers 和指定 Compose 项目的测试容器、网络、卷及临时数据库。按步骤回收向量库和沙箱新引入的镜像。保留预热依赖和受 Git 管理的配置，修复任务先完成 Web 镜像打包再清理。PR 使用独立的锁和容器标签，在检查前后清理本通道。强制断电等情况留到下次启动补清。
- 全量或修复启动需要宿主至少 14 GiB、虚拟机至少 5 GiB 可用，虚拟机空间不足时再清理 uv、Go 构建缓存并压缩 Docker 构建缓存。每个全量步骤前需要宿主 13 GiB、虚拟机 4 GiB。任务运行期间每 2 秒检查虚拟机，低于 2 GiB 则终止当前步骤并标记为中断。PR 虚拟机检查启动前需要 3 GiB。空间检查是采样保护，突发写入仍可能超过预留量。
- 日报记录全量启动与结束清理后的可用空间。出现 `guest-disk`、`host-disk`、`guest-cleanup` 或 `guest-unreachable` 时，检查 `logs/nightly.log` 与对应步骤日志。环境中断不进入代码修复队列。PR 环境错误会在轮询时重试，冷却时间 10 分钟。

本地 Linux arm64 与上游多平台执行环境有差异。没有重放远程 CLI 登录和生产冒烟、全部托管向量库、云部署和镜像发布、PR 标签及评论、Codecov 上传、跨提交 bundle 体积与 Pyrefly 评论。带外部账号的场景可能跳过。测试环境专用的模型配置可置于虚拟机 `~/external.env`，只在后置套件中加载。缺少此文件会显示缺凭据。不要在此文件复用生产密钥。夜间失败显示在日报和监控中，已上线应用不自动回滚。

## 在已有 DifyShip 实例上配置

此示例要求先有项目专用的 DifyShip 目录、镜像和登录环境。其他项目从[通用控制器](../../README.md)开始，替换路径匹配、验证指令、目标仓库和状态名。用 Apple Silicon、Lima 2.3.1 和 Ubuntu 24.04 arm64 验证。预留充足的 SSD 空间，建议新环境至少留出 60 GiB。创建 VM 前核验 Ubuntu 发布的 SHA256 并在 YAML 中固定镜像摘要。已有 VM 请勿重复创建。

1. 把实例脚本放入 `~/DifyShip/bin`，解引用 `checks.py` 的相对链接。Lima 的 bin 和 libexec 放在 `~/DifyShip/ci-tools` 下。用 `ci-tools/bin/limactl start -y ./dify-ci.yaml` 新建 VM。
2. 在 VM 安装 `docker.io docker-compose-v2 build-essential jq unzip golang-go libpq-dev pkg-config libgomp1 libmagic1 python3-yaml`，用户加入 docker 组并重新登录。准备 8 GiB 交换空间，确保 Docker 和测试工具可访问软件源。把 `guest_tools.py` 传入 VM 运行，准备 Node 24、pnpm 12、Bun 1.4.5、uv 和 ast-grep 0.51.4。创建 `~/ci.env`，至少写入 `export PATH="$HOME/.local/bin:$PATH"`。启用代理时让本机和 Docker 服务名绕过代理。预拉取 `node:24-bookworm-slim`，在 VM 内针对可信快照预热 Go 工具链和模块。将 `Dockerfile.pr-ui` 复制到 VM，运行 `docker build -t dify-pr-ui:1 - < Dockerfile.pr-ui`。在可信基线上完成 browsers 任务，UI 增量测试会只读挂载已安装的 Chromium，测试期间没有外部网络。离线容器内关闭 Playwright 的 trace 录制，防止临时磁盘被跟踪文件占满。浏览器测试及断言全部执行。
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

## 夜间失败自动修复

Mac mini 上的 `local.difyship.repair` 每 120 秒检查最近三期全量记录。以日期、源码 SHA 和检查名去重，按项写入 `state/repair-*.json`。原始红灯保留，日报单列复测结果、PR、合并和实际部署版本。检查失败与超时会进入复现流程。跳过依赖被阻断的项，优先修复其前置检查。涉及外部模型凭据的任务只报告，缺配置不触发代码生成。

1. 在独占的 `dify-ci` 虚拟机中，以已部署的最新 main 快照运行依赖和原任务。已恢复的检查记录为未复现。资源、服务、配置或不确定的失败保留给维护者检查。
2. Codex 以禁用工具的只读模式从过滤后的日志定位问题，下一次调用只能提出小范围文本替换。控制器只允许选定 Web 组件、工具和 API 工具代码的已有普通文件，最多 5 个文件、16 处替换。共享 UI 组件入口仅允许替换 text-text-* 颜色令牌。自动改动不涉及测试、工作流、依赖、权限和部署。独立审查通过才向指定 fork 推送新分支并开 PR。
3. 增量测试通过后，在干净基线上应用已审查补丁，再跑同一个失败任务。浏览器任务必须有通过的场景，不能缩减已知通过与失败的总数或增加跳过数。Web 改动还会从这次构建打包 standalone 镜像，在无网络容器中请求安装页。镜像 ID 与源码树绑定。部署时只复用匹配合并树的镜像。
4. 合并前重新核对 fork、main、PR head、预合并树、审查意见、提交状态、检查和本机健康。排他锁串行处理合并。出现基线漂移就停止使用已有证明。合并后由原部署服务执行回归、备份、切换与探活。仅在版本历史出现对应提交后记为已上线。
5. 后续项目需要替换 `issues.TARGET`、作者和 fork 校验、路径策略、环境、检查表、部署及验证逻辑。切勿直接在其他项目使用本实例的写入权限或配置。

已有实例更新脚本后运行 `python3 bin/install.py`。用 `launchctl kickstart "gui/$(id -u)/local.difyship.repair"` 立即检查队列。用 `state/pause` 或 `state/hold` 暂停自动写入。查看 `state/repair.json`、`logs/repair.log` 和 `logs/repair/<任务 ID>/` 排查问题。已搁置的失败可在下一期重新评估。请勿修改队列记录来跳过测试。
