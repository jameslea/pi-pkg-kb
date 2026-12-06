#!/usr/bin/env python3
"""排序基准：用一组「查询 → 期望包名片段」评估检索质量，并对比不同权重配置。

用法：
    python3 scripts/eval_ranking.py                 # 评估当前 config.json
    python3 scripts/eval_ranking.py --variants      # 对比几组权重变体
    python3 scripts/eval_ranking.py --show          # 打印每条查询的前 5 名

指标：hit@3 / hit@5（期望片段命中数 ÷ 期望片段总数）与 MRR（第一个命中结果的倒数排名）。
相关性按「包名 + 描述」判定（只看包名会漏掉描述里命中的相关结果）。
依赖已同步的索引库；语义检索需要 embedding 服务可用，否则只评估关键词部分。
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
spec = importlib.util.spec_from_file_location("kb", os.path.join(ROOT, "kb.py"))
kb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kb)

# 查询 → 期望相关的包名片段（任一命中即算该片段命中）
QUERIES: list[tuple[str, list[str]]] = [
    ("block dangerous shell commands before they run",
     ["gate", "guardrail", "safety", "permission", "sandbox"]),
    ("prevent secret leaks and credential exposure",
     ["secret", "redact", "safety", "security"]),
    ("persistent memory so the agent remembers past sessions",
     ["memory", "engram", "recall"]),
    ("browser automation", ["browser", "playwright", "chrome", "wright"]),
    ("search the web and fetch pages", ["web", "search", "fetch"]),
    ("run long tasks in parallel with sub agents",
     ["subagent", "background", "herd", "swarm", "fleet"]),
    ("pretty terminal output with syntax highlighting",
     ["pretty", "highlight", "tui", "markdown"]),
    ("connect to MCP servers", ["mcp"]),
    ("git worktrees and diff review", ["git", "worktree", "diff", "review"]),
    ("schedule recurring jobs", ["cron", "schedul", "timer", "loop"]),
]

# 中文任务描述：直接查询（不翻译），用于评估中文词典扩展的效果
ZH_QUERIES: list[tuple[str, list[str]]] = [
    ("我想让 agent 自动打开网页并截图", ["browser", "playwright", "chrome", "wright", "screenshot"]),
    ("让 agent 记住上次会话的内容", ["memory", "engram", "recall"]),
    ("防止 agent 执行危险的 shell 命令", ["gate", "guardrail", "safety", "permission", "sandbox"]),
    ("搜索网页并抓取内容", ["web", "search", "fetch"]),
    ("把长任务拆给多个子代理并行执行", ["subagent", "background", "herd", "swarm", "fleet"]),
    ("给终端输出加上语法高亮", ["pretty", "highlight", "tui", "markdown"]),
    ("连接 MCP 服务器", ["mcp"]),
    ("帮我审查代码改动", ["review", "diff", "lint"]),
    ("每天定时执行任务", ["cron", "schedul", "timer", "loop"]),
    ("在 GitHub 上管理 issue", ["issue", "github", "ticket"]),
]

VARIANTS: dict[str, dict] = {
    "current": {},
    "mild-pi-specific": {"pi_specific_boost": 1.15, "generic_penalty": 0.85},
    "no-pi-specific": {"pi_specific_boost": 1.0, "generic_penalty": 1.0},
    "semantic-heavy": {"text_weight": 0.25, "semantic_weight": 0.75},
    "text-heavy": {"text_weight": 0.6, "semantic_weight": 0.4},
    "no-download-prior": {"download_prior": 0.0},
}


def evaluate(conn, cfg: dict, show: bool = False, queries=None) -> dict:
    hits3 = hits5 = expected_total = 0
    rr = 0.0
    per_query = []
    for query, expected in (queries or QUERIES):
        results = kb.search(conn, cfg, query, 5, False)
        # 相关性按「名称 + 描述」判定，只看包名会漏掉描述里命中的相关结果
        names = [f"{r['name']} {r['description'] or ''}".lower() for r in results]
        if show:
            print(f"\n{query}")
            for i, r in enumerate(results, 1):
                print(f"  {i}. {r['name']:<36} {r['match']:<10} {r['score']}")
        got3 = sum(1 for e in expected if any(e in n for n in names[:3]))
        got5 = sum(1 for e in expected if any(e in n for n in names[:5]))
        hits3 += got3
        hits5 += got5
        expected_total += len(expected)
        first = next((i for i, n in enumerate(names, 1) if any(e in n for e in expected)), 0)
        rr += 1.0 / first if first else 0.0
        per_query.append({"query": query, "hit3": got3, "hit5": got5, "expected": len(expected), "first_rank": first})
    total_queries = len(queries or QUERIES)
    return {
        "hit@3": round(hits3 / expected_total, 3),
        "hit@5": round(hits5 / expected_total, 3),
        "mrr": round(rr / total_queries, 3),
        "per_query": per_query,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="排序基准")
    parser.add_argument("--variants", action="store_true", help="对比多组权重")
    parser.add_argument("--show", action="store_true", help="打印每条查询的前 5 名")
    parser.add_argument("--grid", action="store_true", help="网格搜索 download_prior × pi_specific 权重")
    parser.add_argument("--zh", action="store_true", help="评估中文任务描述（不翻译直接查）")
    parser.add_argument("--full", action="store_true", help="使用 scripts/eval_queries.json 的 30 条扩展集")
    parser.add_argument("--show-weak", action="store_true", help="只列出 top3 命中不足一半的查询")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args()

    cfg = kb.load_config()
    conn = kb.connect()
    try:
        if args.grid:
            rows = []
            for dp in (0.0, 0.05, 0.15):
                for boost, penalty in ((1.3, 0.6), (1.15, 0.85), (1.0, 1.0)):
                    merged = {**cfg, "download_prior": dp, "pi_specific_boost": boost, "generic_penalty": penalty}
                    m = evaluate(conn, merged)
                    rows.append({"download_prior": dp, "boost": boost, "penalty": penalty,
                                 **{k: v for k, v in m.items() if k != "per_query"}})
            rows.sort(key=lambda r: (-r["hit@5"], -r["hit@3"]))
            print(f"{'dl_prior':>9} {'boost':>6} {'penalty':>8} {'hit@3':>7} {'hit@5':>7} {'mrr':>6}")
            for r in rows:
                print(f"{r['download_prior']:>9} {r['boost']:>6} {r['penalty']:>8} {r['hit@3']:>7} {r['hit@5']:>7} {r['mrr']:>6}")
            return 0
        if args.variants:
            rows = []
            for name, overrides in VARIANTS.items():
                merged = {**cfg, **overrides}
                metrics = evaluate(conn, merged)
                rows.append({"variant": name, **{k: v for k, v in metrics.items() if k != "per_query"}})
            if args.json:
                print(json.dumps(rows, ensure_ascii=False, indent=2))
            else:
                print(f"{'variant':<20} {'hit@3':>7} {'hit@5':>7} {'mrr':>7}")
                for r in rows:
                    print(f"{r['variant']:<20} {r['hit@3']:>7} {r['hit@5']:>7} {r['mrr']:>7}")
            return 0
        queries = None
        if args.full:
            data = json.load(open(os.path.join(HERE, "eval_queries.json"), encoding="utf-8"))
            key = "zh" if args.zh else "en"
            queries = [(item["q"], item["e"]) for item in data[key]]
        elif args.zh:
            queries = ZH_QUERIES
        metrics = evaluate(conn, cfg, show=args.show, queries=queries)
        if args.json:
            print(json.dumps(metrics, ensure_ascii=False, indent=2))
        else:
            print(f"hit@3={metrics['hit@3']} hit@5={metrics['hit@5']} mrr={metrics['mrr']}")
            for q in metrics["per_query"]:
                if args.show_weak and q["hit3"] * 2 >= q["expected"]:
                    continue
                print(f"  {q['hit3']}/{q['expected']} first_rank={q['first_rank'] or '-'}  {q['query']}")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
