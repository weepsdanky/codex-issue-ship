# Codex Issue Ship

给 GitHub 项目接一条从需求到发布的工作流。维护者给 issue 打上 `codex-ready` 后，Codex 在独立 checkout 实现需求，控制程序检查改动范围、用 Docker 验收、创建 PR，并按配置合并、创建 GitHub Release、回到原帖通知。

[真实需求](https://github.com/weepsdanky/codex-issue-ship/issues/1) · [已合并的 Dify fork PR](https://github.com/weepsdanky/dify/pull/2) · [Dify 接入指南](docs/dify.md) · [运行与排错](docs/operations.md)

```mermaid
flowchart LR
  A["维护者标记 Issue"] --> B["检查权限与编辑时间"]
  B --> C["codex exec 实现"]
  C --> D["检查 diff 与容器测试"]
  D --> E["PR"]
  E -->|自动合并模式| F["核对检查结果与 SHA"]
  F --> G["Squash merge"]
  G --> H["核对 Git 树和合并后检查"]
  H --> I["Release"]
  I --> J["可选回帖"]
```

**默认停在草稿 PR**。控制程序运行在你的机器或专用运行器上，使用本机 Codex CLI 和 GitHub CLI 的登录态。无需把个人登录凭证上传到目标仓库，也不用改它的工作流。使用一个专门的工作目录保存配置和进度。

## 快速开始

需要 macOS 或 Linux、Python 3.11+、Git、已登录的 `gh` 和 `codex`、可运行 Linux 容器的 Docker。支持 github.com。先在你有写权限的仓库上试。请审查 issue 和目标分支，再授权运行。

```bash
git clone https://github.com/weepsdanky/codex-issue-ship.git
cd codex-issue-ship
gh auth status
codex login status
docker info
```

下面示例用于采用 Python 标准库 unittest 的项目。将 `OWNER/REPO`、允许修改的路径和测试命令换成目标项目的值。目录末尾要有 `/`，不支持 glob。`init` 会检查目标仓库，必要时创建标签并写入本地 `.ship/config.json`。

```bash
python3 ship.py init OWNER/REPO --allow src/ --allow tests/ \
  --test 'python -B -m unittest discover -s tests -v'
```

由目标仓库具备写权限的维护者在 GitHub 给审核过的 issue 打 `codex-ready`。单次处理或持续监听二选一。

```bash
python3 ship.py run 42
python3 ship.py watch --interval 300
```

也可以通过 `uv tool install git+https://github.com/weepsdanky/codex-issue-ship.git@v0.1.0` 安装，在任意可信的空目录中把 `python3 ship.py` 换成 `issue-ship`。使用 GitHub 的 **Use this template** 可以保留一份独立控制器，方便自定义安全策略。

## 自动合并与发版

用新的配置文件管理另一条工作流。下面的示例要求 PR 提交和合并后提交分别通过指定的 GitHub 检查。先把检查名替换为实际的 check run 名称。`stable` 会真实发布并设置 Latest，首次试跑建议使用 `draft`。

```bash
python3 ship.py --config .ship/service.json init OWNER/REPO \
  --allow src/ --allow tests/ --image python:3.12-slim-bookworm \
  --test 'python -B -m unittest discover -s tests -v' \
  --check 'unit' --post-check 'main-tests' --mode stable --notify
python3 ship.py --config .ship/service.json watch
```

| 模式 | 验收通过后的动作 |
|---|---|
| `pr` | 打开草稿 PR，交给人审查，后续不会自动合并 |
| `merge` | 创建正式 PR 并 squash 合并 |
| `draft` | 合并并创建未公开的 GitHub Release 草稿 |
| `prerelease` | 合并并公开预发布版本 |
| `stable` | 合并并公开正式版，设置 Latest |

- `--check` 和 `--post-check` 可重复。未指定时只要求控制器的容器验收及仓库本身的合并限制，**不会等待其他 GitHub Actions**。建议对正式分支开启保护并配置必需检查。
- 发布名默认为 `codex-issue-<issue号>-<合并SHA前12位>`，通过 `--prefix` 调整前缀。发布的是 GitHub 源码版本。二进制构建、签名、包管理器、应用部署、语义化版本和变更日志可继续使用项目自己的 CI。已有发版管道的项目建议用 `merge`，避免双重发布。
- `--notify` 在自动合并或发版完成后回帖，默认关闭。保留 issue 等反馈。`--tracker` 允许单独的工单仓库，适合未开启 Issues 的 fork。
- `watch` 在前台轮询。停止进程即停止监听。队列按标签人工准入，未通过本地测试不会推送。配置和状态保留在本地，请勿让多个运行器同时处理同一目标。

## 使用边界

控制器面向小范围、受信任的工程改动。它不会读取 issue 评论或自动执行外部贡献者的补丁，不会批准自己的 PR，也不绕过分支保护。Codex 的 workspace-write 限制写入范围，不保证隔离主机上的敏感读取。对于公共项目，请在独立低权限账号或一次性虚拟机上运行，给出窄范围路径和独立验收，先走 `pr` 模式。详情见[运行说明](docs/operations.md)。

## 开发与验证

```bash
python3 -m unittest discover -s tests -v
python3 ship.py --help
```

本仓库的 [CI](.github/workflows/ci.yml) 测试控制器本身，在匹配项目版本的 `v*` 标签上上传 `ship.py` 和 `SHA256SUMS`。接入其他项目无需复制此 YAML。

设计参考了 [yetone 介绍的反馈循环](https://x.com/yetone/status/2109855710444237018) 和 [Magpie 验收标准](https://github.com/yetone/magpie/blob/2cf5f35ef09add4d86eb5d5bdf613897b12688be/docs/code-standards.md#L49-L206)。执行接口见 [Codex 非交互模式](https://developers.openai.com/codex/noninteractive/)、[GitHub 按 SHA 合并 PR](https://docs.github.com/en/rest/pulls/pulls#merge-a-pull-request) 和 [GitHub Releases API](https://docs.github.com/en/rest/releases/releases#create-a-release)。
