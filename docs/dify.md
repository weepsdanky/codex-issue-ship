# 在 Dify fork 中验证一次合并

目标是用独立分支测试一笔可追踪的小功能。只需要自己的 Dify fork 和一个开启了 Issues 的工单仓库。若 fork 自身已开启 Issues，可省略 `--tracker`。

## 快速配置

在新的控制器目录中，将 `YOUR_ACCOUNT` 换成你自己的 GitHub 用户名。如果通过 Use this template 创建工单仓库，请先确认它已开启 Issues。

```bash
python3 ship.py init YOUR_ACCOUNT/dify \
  --profile dify-demo --tracker YOUR_ACCOUNT/codex-issue-ship \
  --mode draft --notify
```

此命令确认目标是 `langgenius/dify` 的直接 fork，创建或复用 `codex/issue-ship-test`，不改变默认分支。仅允许两个 Python 文件，内置独立的容器验收。演示模式禁止公开 release。初次运行请从未包含该功能的分支开始。

在工单仓库创建一条 issue，下列内容可直接使用。

> Add scripts/check_env_keys.py and scripts/test_check_env_keys.py only. Use Python standard library. Read one UTF-8 dotenv file and report duplicate keys with all 1-based line numbers without exposing values. Ignore comments and invalid keys. Accept optional export and spaces around =. Exit 0 on unique keys, 1 on duplicates, 2 on unreadable input. Include executable unittest regression tests.

审核后加 `codex-ready` 标签，运行 `python3 ship.py run 1`，其中 1 为实际工单号。使用 `watch` 时只需要加标签。

## 已验证的真实运行

| 环节 | 结果 |
|---|---|
| 源需求 | [codex-issue-ship#1](https://github.com/weepsdanky/codex-issue-ship/issues/1) |
| 目标 | `weepsdanky/dify` 的 `codex/issue-ship-test`，初始提交 `fa195a47817c` |
| Codex 产出 | [脚本](https://github.com/weepsdanky/dify/blob/53410714eb2cab387be6fc523685de84f14c034c/scripts/check_env_keys.py) 与 [5 个回归测试](https://github.com/weepsdanky/dify/blob/53410714eb2cab387be6fc523685de84f14c034c/scripts/test_check_env_keys.py)，共新增 106 行 |
| 验收 | Python 3.12 容器运行生成的测试及控制器独立输入样例，核对退出码、行号和敏感值不回显 |
| 合入 | [PR #2](https://github.com/weepsdanky/dify/pull/2) 将 `72c5413f8476` squash 成 [53410714eb2c](https://github.com/weepsdanky/dify/commit/53410714eb2cab387be6fc523685de84f14c034c)，两者 Git tree 相同 |
| 交付 | 经 API 确认 draft 为 true，目标为合并 SHA，当时没有生成公开 tag。[自动回帖](https://github.com/weepsdanky/codex-issue-ship/issues/1#issuecomment-7828240123) |
| 幂等 | 在同一状态目录重跑返回已有 PR |

这次只验收了小工具。目标分支不匹配 Dify 的 [Main CI](https://github.com/weepsdanky/dify/blob/fa195a47817cec769033dc504f7459fe190b7edb/.github/workflows/main-ci.yml#L1-L9)。两项标签工作流启动失败，合并时标题和图片检查未完成，均未配置成演示的必需检查。Dify 的 [build-push.yml](https://github.com/weepsdanky/dify/blob/fa195a47817cec769033dc504f7459fe190b7edb/.github/workflows/build-push.yml#L1-L13) 监听所有标签，避免在演示 fork 公开发版。

## 用于实际 Dify 需求

`dify-demo` 只覆盖上述小工具。正式接入请换成通用配置。比如给 fork 的 scripts 目录接入 Python 脚本任务，先保持人工合并。

```bash
python3 ship.py --config .ship/dify-scripts.json init YOUR_ACCOUNT/dify \
  --tracker YOUR_ACCOUNT/dify-scripts-issues --base main \
  --allow scripts/ --mode pr \
  --test 'python -B -m unittest discover -s scripts -p "test_*.py" -v'
```

使用已有的独立工单队列，并确认测试实际能发现目标用例。不要用这个命令验收 API 或 Web 改动。后端和前端需要各自的依赖镜像、目标测试、对应目录的 AGENTS.md，以及目标仓可用的 CI runner。读写目标明确指定为 fork，控制器不会直接向其 parent 提交 PR。
