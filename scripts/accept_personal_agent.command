#!/bin/zsh -f
# Double-click on macOS to run one isolated Chrome and Codex acceptance pass.
set -eu
export PATH="${PATH}:/opt/homebrew/bin:/usr/local/bin"
runner="${0:A:h}/accept_personal_agent.py"
if [[ -x /opt/anaconda3/bin/python3 ]]; then
  interpreter=/opt/anaconda3/bin/python3
else
  interpreter=python3
fi

if (( $# == 0 )); then
  print '将启动临时网站和独立 Chrome。确认订阅和工具隔离后，Codex 只会收到一次随机测试码。'
  set -- --codex --keep-open
fi
exec "$interpreter" -I -B "$runner" "$@"
