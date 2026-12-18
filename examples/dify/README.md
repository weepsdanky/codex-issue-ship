# Dify Mac mini 运行实例

此目录保存对照实际运行环境核验过的项目专用脚本。共用的 [checks.py](../../loops/checks.py) 在这里通过相对链接引用。新项目使用[通用安装入口](../../README.md)。这些专用脚本绑定既有 Dify 环境、指定 fork、Compose 实例和基线镜像，直接运行这里的 install.py 会尝试注册整套 Dify 任务。仓库没有收录本机登录环境、数据库、应用配置、报告、凭据或用户数据。

| 任务 | 入口 | 触发 |
|---|---|---|
| 增量镜像、分批评审 | upstream.py、review.py | 分别每 5 分钟 |
| 独立实现和合并 | loop.py、author.py、validate.py | 每分钟，串行 |
| 指定工单的草稿 PR | issues.py | 每 5 分钟 |
| PR 增量测试 | prci.py | 每分钟检查所有开放 PR 的 head、base |
| 凌晨全量 | nightly.py、guest_ci.sh | 每日 01:00，独立 Lima VM |
| [夜间失败修复](CI.md#夜间失败自动修复) | repair.py、web_stage.py | 每 2 分钟检查，复现、独立审查、PR、复测、合并、核对版本 |
| 部署 | deploy.py、local_ci.py | 合并后通知，同时每 90 秒轮询 |
| 健康、看板 | monitor.py、board.py | 分别每 5 分钟、每分钟 |
| 社区 | feeds.py、public_x.py、community.py | 每半小时，公开索引每 6 小时 |
| 复盘、线上版本复测 | reflect.py、scheduled.py | 分别每 6 小时 |
| 日报归档 | digest.py、daily.py | 每 5 分钟检查最近一期北京时间 09:30 报告 |

## 本地 CI 与部署

`weepsdanky/dify` 关闭了 GitHub Actions。上游的标签工作流使用 `pull_request_target`，在此 fork 遇到启动限制。控制器不依赖这些工作流，也不注册能被外部 PR 调度的自托管 runner。提交记录里的历史失败仍会保留。

1. 自动候选只取可信 fork 的基线。离线容器执行新回归、已有 API 模块测试和适用的环境同步用例。第二次独立复核后写入 `dify-mini/regression` 状态。PR 未通过门槛就保留记录。
2. 每个新 main 提交在部署前用 `local_ci.py` 复跑 `scripts/test_regression_*.py` 和支持的已变更 API 模块测试。自动候选、部署、定时复测和手动重跑共用 `checks.py`。失败阻止这个版本上线，已经合并的提交不会因此被自动撤回。
3. 按改动重建 API、Web 或其他组件，备份数据库，切换容器，验证版本标记、API 和页面。启动失败时尝试恢复前一版应用，数据库不自动降级。成功才登记本地 `mini-v0.1.N` 并回帖。首次安装单列。
4. 定时复测与部署共用排他锁。日报和状态页显示最近的 CI 结果、测试数和告警。日常归档保存在 `~/DifyShip/reports/YYYY-MM-DD.md`。另有管理端的 Codex 定时任务通过 SSH 读取报告。

[本地 CI 清单及安装方法](CI.md)列出了 PR 选择规则、数据库兼容矩阵、浏览器分片、日志和覆盖边界。外部服务和平台相关的任务需要单独配置。维护者在人工合并前仍需审查 Dockerfile、Compose、工作流和迁移。

## 操作已安装的 Mac mini

双击桌面「Dify 本地 CI.command」可选当前版本复测、检查主分支并部署、状态、日报、复盘、同步评审、重跑 PR、启动全量或打开日志。也可以从本机终端执行。

```bash
cd ~/DifyShip
source bin/session
python3 bin/scheduled.py
python3 bin/local_ci.py origin/main
python3 bin/daily.py --scheduled
launchctl list | grep local.difyship
```

`scheduled.py` 更新运行状态。`local_ci.py <本地提交>` 只回放，不切换版本。对照回放中，PR [#4](https://github.com/weepsdanky/dify/pull/4) 触发已有模块测试失败，[#5](https://github.com/weepsdanky/dify/pull/5) 和 [#6](https://github.com/weepsdanky/dify/pull/6) 通过。暂停自动评审与合并可创建 `~/DifyShip/state/pause`，已进入 main 的提交仍会部署。修复告警后再移除 `hold`。
