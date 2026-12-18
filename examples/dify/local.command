#!/bin/bash
set -eu
umask 077
cd "$HOME/DifyShip"
source bin/session
echo '1 复测当前版本      2 检查 main 并部署待发布版本'
echo '3 打开运行状态      4 生成最近 24 小时报告'
echo '5 执行复盘          6 同步上游并评审'
echo '7 PR 增量检查       8 运行全量测试'
echo '9 打开全量测试日志'
read -r -p '选择任务 [1] ' answer
case "${answer:-1}" in
1) python3 bin/scheduled.py ;;
2) launchctl kickstart "gui/$(id -u)/local.difyship.deploy"; echo '已请求检查 main，请在状态页查看结果。' ;;
3) open "$HOME/Desktop/Dify 状态.html" ;;
4) mkdir -p reports; python3 bin/daily.py > reports/latest.md; open -t reports/latest.md ;;
5) launchctl kickstart "gui/$(id -u)/local.difyship.reflect" ;;
6) python3 bin/upstream.py && python3 bin/review.py ;;
7) python3 bin/prci.py --force ;;
8) python3 bin/nightly.py --now ;;
9) open "$HOME/DifyShip/logs/nightly" ;;
*) echo '无效选项'; exit 1 ;;
esac
