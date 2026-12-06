#!/usr/bin/env bash
# 第三方依赖准备脚本。
#
# 本项目只维护代码：不附带模型文件、索引库或任何二进制。需要的第三方依赖
# （Python、embedding 模型、索引数据）都通过这里的命令获取。
#
# 用法：
#   scripts/setup.sh check                 # 检查环境与依赖，给出处理建议
#   scripts/setup.sh embedding             # 确保 embedding 后端可用（LM Studio）
#   scripts/setup.sh llama-server <gguf> [端口]   # 改用 llama-server 跑 GGUF embedding 模型
#   scripts/setup.sh index                 # 首次快速建库（几分钟）
#   scripts/setup.sh all                   # check + embedding + index
#
# 环境变量：
#   PI_PKG_KB_PYTHON       Python 解释器（默认 python3）
#   PI_PKG_KB_EMBED_MODEL  embedding 模型名（默认 text-embedding-embeddinggemma-300m）
#   PI_PKG_KB_EMBED_URL    embedding 接口地址（默认 http://localhost:1234/v1）

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="${PI_PKG_KB_PYTHON:-python3}"
EMBED_MODEL="${PI_PKG_KB_EMBED_MODEL:-text-embedding-embeddinggemma-300m}"
EMBED_URL="${PI_PKG_KB_EMBED_URL:-http://localhost:1234/v1}"

say() { printf '%s\n' "$*"; }
fail() { printf '✗ %s\n' "$*" >&2; }
ok() { printf '✓ %s\n' "$*"; }

require_python() {
  if ! command -v "$PY" >/dev/null 2>&1; then
    fail "找不到 $PY。请安装 Python 3.10+，或设置 PI_PKG_KB_PYTHON。"
    exit 1
  fi
  "$PY" - <<'PY'
import sqlite3, sys
if sys.version_info < (3, 10):
    print(f"✗ Python {sys.version.split()[0]} 过旧，需要 3.10+")
    raise SystemExit(1)
conn = sqlite3.connect(":memory:")
try:
    conn.execute("CREATE VIRTUAL TABLE t USING fts5(a)")
except sqlite3.Error as exc:
    print(f"✗ SQLite 不支持 FTS5：{exc}")
    raise SystemExit(1)
print(f"✓ python {sys.version.split()[0]}，sqlite {sqlite3.sqlite_version}（FTS5 可用）")
PY
}

probe_embedding() {
  "$PY" - "$EMBED_URL" "$EMBED_MODEL" <<'PY'
import json, sys, urllib.request

url, model = sys.argv[1].rstrip("/") + "/embeddings", sys.argv[2]
body = json.dumps({"model": model, "input": ["ping"]}).encode()
req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
try:
    with urllib.request.urlopen(req, timeout=90) as resp:
        data = json.loads(resp.read().decode())
    dim = len(data["data"][0]["embedding"])
    print(f"ok {dim}")
except Exception as exc:  # noqa: BLE001
    print(f"fail {exc}")
    raise SystemExit(1)
PY
}

cmd_check() {
  require_python
  if [ -f "$ROOT/zh_en_terms.json" ]; then
    ok "中文词典 zh_en_terms.json 存在"
  else
    fail "缺少 zh_en_terms.json（中文查询会退化为纯语义）"
  fi
  if probe_embedding >/dev/null 2>&1; then
    ok "embedding 后端可用：$EMBED_URL / $EMBED_MODEL"
  else
    fail "embedding 后端不可用：$EMBED_URL / $EMBED_MODEL"
    say "  处理：运行 scripts/setup.sh embedding，或启动 LM Studio 并加载该模型"
    say "  没有 embedding 也能用，检索会自动降级为纯关键词"
  fi
  if [ -f "${PI_PKG_KB_DIR:-$HOME/.pi/agent/pkg-kb}/packages.sqlite" ]; then
    ok "索引库存在"
  else
    fail "索引库不存在"
    say "  处理：运行 scripts/setup.sh index（几分钟）"
  fi
  say ""
  say "完整自检：$PY $ROOT/kb.py doctor"
}

cmd_embedding() {
  require_python
  if probe_embedding; then
    ok "embedding 已可用，无需处理"
    return 0
  fi
  if command -v lms >/dev/null 2>&1; then
    say "尝试用 lms 加载 $EMBED_MODEL ..."
    lms load "$EMBED_MODEL" || true
    sleep 3
    if probe_embedding >/dev/null 2>&1; then
      ok "embedding 已可用"
      return 0
    fi
  fi
  fail "仍不可用。请手动处理其一："
  say "  1) 启动 LM Studio，加载 $EMBED_MODEL"
  say "  2) 用 llama-server 跑 GGUF：scripts/setup.sh llama-server /path/to/model.gguf 8081"
  say "     然后把 config.json 的 embedding_backends 指向 http://127.0.0.1:8081/v1"
  say "  3) 用 Ollama：ollama pull nomic-embed-text，并把 embedding_backends 指向 http://localhost:11434/v1"
  say "  注意：换模型后要重跑 $PY $ROOT/kb.py embed 重建向量"
  exit 1
}

cmd_llama_server() {
  local gguf="${1:-}" port="${2:-8081}"
  if [ -z "$gguf" ] || [ ! -f "$gguf" ]; then
    fail "用法：scripts/setup.sh llama-server <模型.gguf> [端口]"
    say "  GGUF 模型请自行下载，例如："
    say "    lms get <huggingface 地址> --gguf -y"
    say "    或 curl -L -o model.gguf <huggingface resolve 地址>"
    exit 1
  fi
  if ! command -v llama-server >/dev/null 2>&1; then
    fail "找不到 llama-server（brew install llama.cpp）"
    exit 1
  fi
  say "启动 llama-server：$gguf（端口 $port，CLS 池化）"
  nohup llama-server -m "$gguf" --port "$port" --embeddings --pooling cls --ctx-size 8192 \
    --host 127.0.0.1 > "${TMPDIR:-/tmp}/pi-pkg-kb-llama.log" 2>&1 &
  say "日志：${TMPDIR:-/tmp}/pi-pkg-kb-llama.log"
  say "把 config.json 的 embedding_backends 改成："
  say "  [{\"name\": \"llama\", \"base_url\": \"http://127.0.0.1:$port/v1\", \"model\": \"$(basename "${gguf%.gguf}")\"}]"
  say "然后重跑：$PY $ROOT/kb.py embed"
}

cmd_index() {
  require_python
  "$PY" "$ROOT/kb.py" bootstrap
}

cmd_all() {
  cmd_check || true
  cmd_embedding || true
  cmd_index
}

case "${1:-check}" in
  check) cmd_check ;;
  embedding) cmd_embedding ;;
  llama-server) shift; cmd_llama_server "$@" ;;
  index) cmd_index ;;
  all) cmd_all ;;
  *) say "用法：scripts/setup.sh {check|embedding|llama-server <gguf> [端口]|index|all}"; exit 1 ;;
esac
