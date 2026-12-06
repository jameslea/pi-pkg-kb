#!/usr/bin/env python3
"""Pi 扩展知识库：同步 npm 上带 pi-package 关键字的包，按门槛分为 verified / quarantined，并提供检索。

数据源：npm registry 搜索接口 + 下载量接口 + packument。
用法见 README.md。所有网络请求都通过模块级 fetch_* 函数，测试可替换。
"""

from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import json
import math
import operator
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

UA = {"User-Agent": "pi-pkg-kb/0.1", "Accept": "application/json"}
SEARCH_URL = "https://registry.npmjs.org/-/v1/search"
DOWNLOADS_URL = "https://api.npmjs.org/downloads/point/last-month/"
REGISTRY_URL = "https://registry.npmjs.org/"
INSTALL_SCRIPT_KEYS = ("preinstall", "install", "postinstall")

DEFAULT_CONFIG = {
    "min_age_days": 90,
    "min_downloads_month": 500,
    "require_pi_manifest": True,
    "require_repo": True,
    "metadata_ttl_hours": 24,
    "downloads_ttl_days": 7,
    "trust_ttl_days": 30,
    "not_seen_days": 14,
    "search_default_limit": 8,
    "max_unverified_results": 5,
    "downloads_max_per_run": 1500,
    "embedding_doc_prefix": "",
    "embedding_query_prefix": "",
    "embedding_backends": [
        {"name": "lm-studio", "base_url": "http://localhost:1234/v1",
         "model": "text-embedding-nomic-embed-text-v1.5"},
    ],
    "embedding_batch": 32,
    "semantic_weight": 0.6,
    "text_weight": 0.4,
    "download_prior": 0.15,
    "idf_lexical_weight": 0.6,
    "pi_specific_boost": 1.3,
    "generic_penalty": 0.6,
    "embed_statuses": ["verified"],
    "embed_age_days": 90,
    "zh_terms_file": "zh_en_terms.json",
    "zh_dictionary_mode": "fts",
    "rewrite": {
        "enabled": False,
        "base_url": "http://localhost:1234/v1",
        "model": "google/gemma-4-e4b",
        "max_tokens": 400,
        "timeout": 60,
        "max_queries": 3,
    },
}


# ---------- 基础工具 ----------

def kb_dir() -> str:
    return os.environ.get("PI_PKG_KB_DIR") or os.path.join(
        os.path.expanduser("~"), ".pi", "agent", "pkg-kb"
    )


def db_path() -> str:
    return os.path.join(kb_dir(), "packages.sqlite")


def script_dir() -> str:
    return os.path.dirname(os.path.abspath(__file__))


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    path = os.environ.get("PI_PKG_KB_CONFIG") or os.path.join(script_dir(), "config.json")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            cfg.update(json.load(fh))
    return cfg


def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def iso(ts: dt.datetime) -> str:
    return ts.replace(microsecond=0).isoformat()


def parse_iso(value: str | None) -> dt.datetime | None:
    if not value:
        return None
    try:
        return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def age_days(value: str | None, ref: dt.datetime | None = None) -> float | None:
    ts = parse_iso(value)
    if ts is None:
        return None
    return ((ref or now()) - ts).total_seconds() / 86400.0


def log(msg: str) -> None:
    print(f"[{iso(now())}] {msg}", file=sys.stderr, flush=True)


def http_get_json(url: str, tries: int = 4, timeout: int = 60):
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode())
        except Exception as exc:  # noqa: BLE001 - 网络错误统一重试
            last = exc
            time.sleep(2.0 * (i + 1))
    raise RuntimeError(f"GET failed: {url}: {last}")


# ---------- 可替换的抓取函数 ----------

def fetch_search_page(offset: int) -> dict:
    q = urllib.parse.urlencode({"text": "keywords:pi-package", "size": 250, "from": offset})
    return http_get_json(f"{SEARCH_URL}?{q}")


def fetch_downloads_bulk(names: list[str]) -> dict:
    if not names:
        return {}
    data = http_get_json(DOWNLOADS_URL + ",".join(names))
    if isinstance(data, dict) and "downloads" in data and "package" in data:
        return {data["package"]: data["downloads"]}
    out = {}
    for key, value in (data or {}).items():
        if isinstance(value, dict) and isinstance(value.get("downloads"), int):
            out[key] = value["downloads"]
    return out


def fetch_downloads_single(name: str) -> dict:
    data = http_get_json(DOWNLOADS_URL + urllib.parse.quote(name, safe=""))
    if isinstance(data, dict) and isinstance(data.get("downloads"), int):
        return {data.get("package", name): data["downloads"]}
    return {}


def fetch_packument(name: str) -> dict:
    return http_get_json(REGISTRY_URL + urllib.parse.quote(name, safe=""))


LAST_EMBEDDING_BACKEND: str | None = None


def embedding_backends(cfg: dict) -> list[dict]:
    """返回按优先级排列的 embedding 后端；兼容旧的 embedding_base_url / embedding_model。"""
    backends = cfg.get("embedding_backends")
    if backends:
        return [b for b in backends if b.get("base_url") and b.get("model")]
    if cfg.get("embedding_base_url") and cfg.get("embedding_model"):
        return [{"name": "default", "base_url": cfg["embedding_base_url"], "model": cfg["embedding_model"]}]
    return []


def _post_embeddings(backend: dict, texts: list[str]) -> list[list[float]]:
    url = backend["base_url"].rstrip("/") + "/embeddings"
    body = json.dumps({"model": backend["model"], "input": texts}).encode()
    req = urllib.request.Request(url, data=body, headers={**UA, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=180) as resp:
        data = json.loads(resp.read().decode())
    items = sorted(data.get("data") or [], key=lambda item: item.get("index", 0))
    if len(items) != len(texts):
        raise RuntimeError(f"返回 {len(items)} 条向量，期望 {len(texts)} 条")
    return [item["embedding"] for item in items]


def fetch_embeddings(texts: list[str], cfg: dict, primary_only: bool = False) -> list[list[float]]:
    """调用 OpenAI 兼容的 /embeddings。全部后端失败时抛异常，由调用方降级为纯关键词。

    primary_only=True 时只用第一个后端：建索引不能混用不同模型的向量空间。
    """
    global LAST_EMBEDDING_BACKEND
    if not texts:
        return []
    backends = embedding_backends(cfg)
    if primary_only:
        backends = backends[:1]
    errors = []
    for backend in backends:
        try:
            vectors = _post_embeddings(backend, texts)
            LAST_EMBEDDING_BACKEND = backend.get("name") or backend["base_url"]
            return vectors
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{backend.get('name') or backend['base_url']}: {exc}")
    LAST_EMBEDDING_BACKEND = None
    raise RuntimeError("; ".join(errors) or "没有配置 embedding 后端")


# ---------- 数据库 ----------

SCHEMA = """
CREATE TABLE IF NOT EXISTS packages (
  name TEXT PRIMARY KEY,
  version TEXT,
  description TEXT,
  keywords TEXT,
  author TEXT,
  published_at TEXT,
  created_at TEXT,
  npm_url TEXT,
  repo_url TEXT,
  first_seen_at TEXT,
  last_seen_at TEXT,
  downloads_month INTEGER,
  downloads_at TEXT,
  has_pi_manifest INTEGER,
  pi_manifest TEXT,
  has_repo INTEGER,
  install_scripts TEXT,
  has_provenance INTEGER,
  maintainers INTEGER,
  readme_snippet TEXT,
  trust_checked_at TEXT,
  status TEXT DEFAULT 'quarantined',
  status_reason TEXT,
  pinned INTEGER DEFAULT 0,
  pi_specific INTEGER
);
CREATE VIRTUAL TABLE IF NOT EXISTS package_fts USING fts5(
  name, description, keywords, readme
);
CREATE TABLE IF NOT EXISTS sync_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT, started_at TEXT, finished_at TEXT, ok INTEGER, detail TEXT
);
CREATE TABLE IF NOT EXISTS status_audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT, old_status TEXT, new_status TEXT, reason TEXT, at TEXT
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS embeddings (
  name TEXT PRIMARY KEY, model TEXT, dim INTEGER, hash TEXT, vec BLOB, updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_packages_status ON packages(status);
CREATE INDEX IF NOT EXISTS idx_packages_downloads ON packages(downloads_month);
"""


def connect() -> sqlite3.Connection:
    os.makedirs(kb_dir(), exist_ok=True)
    conn = sqlite3.connect(db_path(), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    try:
        conn.execute("PRAGMA journal_mode=WAL")
    except sqlite3.Error:
        pass
    # 旧库可能把 package_fts 建成了普通表，需要重建为 FTS5
    row = conn.execute("SELECT sql FROM sqlite_master WHERE name='package_fts'").fetchone()
    if row and row["sql"] and "fts5" not in row["sql"].lower():
        conn.execute("DROP TABLE package_fts")
    conn.executescript(SCHEMA)
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(packages)")}
    for col, decl in (("pi_specific", "INTEGER"), ("created_at", "TEXT")):
        if col not in cols:
            conn.execute(f"ALTER TABLE packages ADD COLUMN {col} {decl}")
    conn.commit()
    return conn


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )


def get_meta(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else None


def run_sync(conn: sqlite3.Connection, kind: str, fn) -> bool:
    started = iso(now())
    cur = conn.execute(
        "INSERT INTO sync_runs(kind, started_at, ok) VALUES(?, ?, 0)", (kind, started)
    )
    run_id = cur.lastrowid
    conn.commit()
    try:
        detail = fn() or ""
        conn.execute(
            "UPDATE sync_runs SET finished_at=?, ok=1, detail=? WHERE id=?",
            (iso(now()), str(detail)[:500], run_id),
        )
        conn.commit()
        log(f"{kind} 完成: {str(detail)[:300]}")
        return True
    except Exception as exc:  # noqa: BLE001
        conn.execute(
            "UPDATE sync_runs SET finished_at=?, detail=? WHERE id=?",
            (iso(now()), f"ERROR {exc}"[:500], run_id),
        )
        conn.commit()
        log(f"{kind} 失败: {exc}")
        return False


# ---------- 同步：元数据 ----------

def sync_metadata(conn: sqlite3.Connection) -> str:
    seen = 0
    pages = 0
    stall = 0
    # 库已有的包不算“停滞”：只有本次运行内重复的页才算
    known: set[str] = set()
    ts = iso(now())
    while pages < 40:
        data = fetch_search_page(pages * 250)
        objs = data.get("objects") or []
        if not objs:
            break
        new = 0
        for obj in objs:
            pkg = obj.get("package") or {}
            name = pkg.get("name")
            if not name or name in known:
                continue
            known.add(name)
            new += 1
            links = pkg.get("links") or {}
            conn.execute(
                """
                INSERT INTO packages(name, version, description, keywords, author, published_at,
                                     npm_url, repo_url, first_seen_at, last_seen_at)
                VALUES(?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(name) DO UPDATE SET
                  version=excluded.version, description=excluded.description,
                  keywords=excluded.keywords, author=excluded.author,
                  published_at=excluded.published_at, npm_url=excluded.npm_url,
                  repo_url=COALESCE(packages.repo_url, excluded.repo_url),
                  last_seen_at=excluded.last_seen_at
                """,
                (
                    name,
                    pkg.get("version"),
                    (pkg.get("description") or "")[:1000],
                    json.dumps(pkg.get("keywords") or [], ensure_ascii=False),
                    (pkg.get("author") or {}).get("name")
                    or (pkg.get("publisher") or {}).get("username"),
                    pkg.get("date"),
                    links.get("npm") or f"https://www.npmjs.com/package/{name}",
                    links.get("repository"),
                    ts,
                    ts,
                ),
            )
            seen += 1
        conn.commit()
        pages += 1
        if new == 0:
            stall += 1
            if stall >= 2:
                break
        else:
            stall = 0
    rebuild_fts(conn)
    set_meta(conn, "metadata_synced_at", iso(now()))
    conn.commit()
    db_total = conn.execute("SELECT COUNT(*) c FROM packages").fetchone()["c"]
    return f"pages={pages} seen={seen} unique={len(known)} total={db_total}"


def rebuild_fts(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM package_fts")
    conn.execute(
        "INSERT INTO package_fts(name, description, keywords, readme) "
        "SELECT name, COALESCE(description,''), COALESCE(keywords,''), COALESCE(readme_snippet,'') FROM packages"
    )
    conn.commit()


# ---------- 同步：下载量 ----------

def sync_downloads(conn: sqlite3.Connection, cfg: dict, workers: int = 1,
                   limit: int | None = None, sleep: float = 0.2, quick: bool = False) -> str:
    ttl = cfg["downloads_ttl_days"]
    cutoff = iso(now() - dt.timedelta(days=ttl))
    # 优先：已 pin 的包，其次最老的包（只有老包才可能转正）
    rows = conn.execute(
        """
        SELECT name, published_at, created_at, pinned FROM packages
        WHERE downloads_at IS NULL OR downloads_at < ?
        ORDER BY pinned DESC, COALESCE(created_at, published_at) ASC
        """,
        (cutoff,),
    ).fetchall()
    if quick:
        # 首次快速建库：只抓可能转正的包（年龄达标或已 pin），几分钟内得到可用索引
        min_age = cfg["min_age_days"]
        rows = [
            r for r in rows
            if r["pinned"] or (age_days(r["created_at"] or r["published_at"]) or 0) >= min_age
        ]
    todo = [r["name"] for r in rows]
    if limit:
        todo = todo[:limit]
    if not todo:
        return "nothing to do"
    unscoped = [n for n in todo if not n.startswith("@")]
    scoped = [n for n in todo if n.startswith("@")]
    done = 0
    ts = iso(now())

    def store(mapping: dict) -> None:
        nonlocal done
        for name, value in mapping.items():
            if not isinstance(value, int):
                continue
            conn.execute(
                "UPDATE packages SET downloads_month=?, downloads_at=? WHERE name=?",
                (value, ts, name),
            )
            done += 1

    for i in range(0, len(unscoped), 100):
        store(fetch_downloads_bulk(unscoped[i : i + 100]))
        conn.commit()
        if i % 1000 == 0:
            log(f"downloads bulk {i}/{len(unscoped)}")

    def one(name: str) -> dict:
        try:
            return fetch_downloads_single(name)
        except Exception as exc:  # noqa: BLE001
            log(f"downloads single 失败 {name}: {exc}")
            return {}

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for j, mapping in enumerate(pool.map(one, scoped)):
            store(mapping)
            conn.commit()
            time.sleep(sleep)
            if j % 50 == 0:
                log(f"downloads scoped {j}/{len(scoped)}")
    conn.commit()
    set_meta(conn, "downloads_synced_at", iso(now()))
    conn.commit()
    return f"unscoped={len(unscoped)} scoped={len(scoped)} updated={done}"


# ---------- 同步：信任信号 ----------

def candidate_names(conn: sqlite3.Connection, cfg: dict, limit: int | None = None) -> list[str]:
    """只对可能转正的包做信任检查：已固定、年龄达标，或下载量远高于门槛（活跃维护的老包）。"""
    cutoff = iso(now() - dt.timedelta(days=cfg["trust_ttl_days"]))
    rows = conn.execute(
        """
        SELECT name, published_at, created_at, downloads_month, pinned FROM packages
        WHERE trust_checked_at IS NULL OR trust_checked_at < ?
        ORDER BY COALESCE(downloads_month, 0) DESC
        """,
        (cutoff,),
    ).fetchall()
    out = []
    for r in rows:
        if r["pinned"]:
            out.append(r["name"])
            continue
        age = age_days(r["created_at"] or r["published_at"])
        dl = r["downloads_month"] or 0
        if (age is not None and age >= cfg["min_age_days"]) or dl >= cfg["min_downloads_month"] * 10:
            out.append(r["name"])
    return out[:limit] if limit else out


def normalize_readme(text: str | None, limit: int = 1200) -> str:
    if not text:
        return ""
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"[#*_>`\[\]()!|]", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


def sync_trust(conn: sqlite3.Connection, cfg: dict, limit: int | None = None) -> str:
    names = candidate_names(conn, cfg, limit)
    if not names:
        return "nothing to do"
    ok = 0
    for i, name in enumerate(names):
        try:
            doc = fetch_packument(name)
        except Exception as exc:  # noqa: BLE001
            log(f"trust 失败 {name}: {exc}")
            continue
        latest = (doc.get("dist-tags") or {}).get("latest")
        ver = (doc.get("versions") or {}).get(latest) or {}
        manifest = ver.get("pi")
        scripts = ver.get("scripts") or {}
        install_scripts = sorted(k for k in INSTALL_SCRIPT_KEYS if k in scripts)
        repo = ver.get("repository")
        repo_url = repo.get("url") if isinstance(repo, dict) else repo
        if isinstance(repo_url, str):
            repo_url = repo_url.replace("git+", "").removesuffix(".git")
        created = (doc.get("time") or {}).get("created")
        conn.execute(
            """
            UPDATE packages SET has_pi_manifest=?, pi_manifest=?, has_repo=?, repo_url=COALESCE(?, repo_url),
              install_scripts=?, has_provenance=?, maintainers=?, readme_snippet=?, created_at=COALESCE(?, created_at),
              trust_checked_at=?
            WHERE name=?
            """,
            (
                1 if manifest else 0,
                json.dumps(manifest, ensure_ascii=False) if manifest else None,
                1 if repo_url else 0,
                repo_url,
                json.dumps(install_scripts),
                1 if (ver.get("dist") or {}).get("attestations") else 0,
                len(doc.get("maintainers") or []),
                normalize_readme(doc.get("readme")),
                created,
                iso(now()),
                name,
            ),
        )
        ok += 1
        if i % 50 == 0:
            conn.commit()
            log(f"trust {i}/{len(names)}")
    conn.commit()
    rebuild_fts(conn)
    set_meta(conn, "trust_synced_at", iso(now()))
    conn.commit()
    return f"candidates={len(names)} updated={ok}"


# ---------- 评估：verified / quarantined ----------

PI_SPECIFIC_RE = re.compile(r"(^|[^a-z0-9])pi([^a-z0-9]|$)", re.I)


def is_pi_specific(name: str, description: str | None) -> int:
    """包本身是给 pi 用的（而不是蹭关键字的通用工具）时返回 1。"""
    text = f"{name} {description or ''}"
    return 1 if PI_SPECIFIC_RE.search(text) else 0


def evaluate(conn: sqlite3.Connection, cfg: dict) -> str:
    rows = conn.execute("SELECT * FROM packages").fetchall()
    changed = 0
    counts = {"verified": 0, "quarantined": 0}
    for r in rows:
        reasons = []
        age = age_days(r["created_at"] or r["published_at"])
        if age is None:
            reasons.append("未知发布时间")
        elif age < cfg["min_age_days"]:
            reasons.append(f"发布仅 {int(age)} 天（门槛 {cfg['min_age_days']}）")
        dl = r["downloads_month"]
        if dl is None:
            reasons.append("下载量未知")
        elif dl < cfg["min_downloads_month"]:
            reasons.append(f"月下载 {dl}（门槛 {cfg['min_downloads_month']}）")
        if cfg["require_pi_manifest"] and not r["has_pi_manifest"]:
            reasons.append("无 pi manifest")
        if cfg["require_repo"] and not (r["has_repo"] or r["repo_url"]):
            reasons.append("无公开仓库")
        seen_age = age_days(r["last_seen_at"])
        if seen_age is not None and seen_age > cfg["not_seen_days"]:
            reasons.append(f"{int(seen_age)} 天未在搜索结果出现")
        status = "verified" if not reasons else "quarantined"
        reason = "; ".join(reasons) if reasons else "通过全部门槛"
        if r["pinned"]:
            status = "verified"
            reason = f"pinned（{'门槛未通过: ' + reason if reasons else '通过全部门槛'}）"
        counts[status] += 1
        specific = is_pi_specific(r["name"], r["description"])
        if specific != r["pi_specific"]:
            conn.execute("UPDATE packages SET pi_specific=? WHERE name=?", (specific, r["name"]))
        if status != r["status"] or reason != r["status_reason"]:
            conn.execute(
                "UPDATE packages SET status=?, status_reason=? WHERE name=?",
                (status, reason, r["name"]),
            )
            conn.execute(
                "INSERT INTO status_audit(name, old_status, new_status, reason, at) VALUES(?,?,?,?,?)",
                (r["name"], r["status"], status, reason, iso(now())),
            )
            changed += 1
    conn.commit()
    set_meta(conn, "evaluated_at", iso(now()))
    conn.commit()
    return f"verified={counts['verified']} quarantined={counts['quarantined']} changed={changed}"


# ---------- 向量：嵌入与相似度 ----------

def embed_text(row, cfg: dict | None = None) -> str:
    keywords = row["keywords"] or ""
    try:
        keywords = " ".join(json.loads(keywords))
    except Exception:  # noqa: BLE001
        pass
    parts = [f"{row['name']}: {row['description'] or ''}"]
    if keywords:
        parts.append(f"keywords: {keywords}")
    if row["readme_snippet"]:
        parts.append(row["readme_snippet"][:600])
    text = " | ".join(parts)[:1500]
    prefix = (cfg or {}).get("embedding_doc_prefix") or ""
    return f"{prefix}{text}" if prefix else text


def text_hash(text: str, model: str) -> str:
    import hashlib

    return hashlib.sha1(f"{model}\n{text}".encode()).hexdigest()


def pack_vector(vec: list[float]) -> bytes:
    import array

    return array.array("f", vec).tobytes()


def unpack_vector(blob: bytes) -> array.array:
    import array

    arr = array.array("f")
    arr.frombytes(blob)
    return arr


def cosine(a, b) -> float:
    import math

    if len(a) != len(b):
        return 0.0
    dot = sum(map(operator.mul, a, b))
    na = math.sqrt(sum(map(operator.mul, a, a)))
    nb = math.sqrt(sum(map(operator.mul, b, b)))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def sync_embeddings(conn: sqlite3.Connection, cfg: dict, limit: int | None = None) -> str:
    statuses = cfg.get("embed_statuses") or ["verified"]
    marks = ",".join("?" * len(statuses))
    min_age = cfg.get("embed_age_days")
    rows = conn.execute(
        f"SELECT * FROM packages WHERE status IN ({marks}) OR pinned=1", statuses
    ).fetchall()
    if min_age:
        # 年龄达标的隔离区包也建向量：它们是 include_unverified 查询的主要候选
        for r in conn.execute("SELECT * FROM packages WHERE status NOT IN ({})".format(marks), statuses):
            age = age_days(r["created_at"] or r["published_at"])
            if age is not None and age >= min_age:
                rows.append(r)
    backends = embedding_backends(cfg)
    if not backends:
        return "no embedding backend configured"
    model = backends[0]["model"]
    existing = {
        r["name"]: (r["hash"], r["model"])
        for r in conn.execute("SELECT name, hash, model FROM embeddings")
    }
    todo = []
    for r in rows:
        text = embed_text(r, cfg)
        h = text_hash(text, model)
        if existing.get(r["name"]) != (h, model):
            todo.append((r["name"], text, h))
    if limit:
        todo = todo[:limit]
    if not todo:
        return "nothing to do"
    batch = max(1, int(cfg.get("embedding_batch") or 32))
    done = 0
    for i in range(0, len(todo), batch):
        chunk = todo[i : i + batch]
        try:
            vectors = fetch_embeddings([t for _, t, _ in chunk], cfg, primary_only=True)
        except Exception as exc:  # noqa: BLE001
            log(f"embed 失败（已中止，避免混用不同模型的向量）: {exc}")
            break
        for (name, _text, h), vec in zip(chunk, vectors):
            conn.execute(
                """
                INSERT INTO embeddings(name, model, dim, hash, vec, updated_at)
                VALUES(?,?,?,?,?,?)
                ON CONFLICT(name) DO UPDATE SET model=excluded.model, dim=excluded.dim,
                  hash=excluded.hash, vec=excluded.vec, updated_at=excluded.updated_at
                """,
                (name, model, len(vec), h, pack_vector(vec), iso(now())),
            )
            done += 1
        conn.commit()
        if i % (batch * 5) == 0:
            log(f"embed {i}/{len(todo)}")
    set_meta(conn, "embeddings_synced_at", iso(now()))
    set_meta(conn, "embedding_model", model)
    conn.commit()
    return f"candidates={len(todo)} embedded={done} model={model}"


# ---------- 检索 ----------

TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*")


# 英文查询里常见的动词/虚词：文档频率低但没有检索意义，IDF 反而高，必须降权
STOPWORDS = {
    "a", "an", "the", "of", "for", "to", "and", "or", "in", "on", "with", "is", "are", "be", "do", "does",
    "my", "me", "i", "we", "you", "it", "that", "this", "take", "takes", "make", "made", "get", "use",
    "using", "run", "running", "before", "after", "ask", "asking", "let", "so", "can", "could", "would",
    "should", "will", "from", "into", "by", "at", "as", "if", "then", "than", "very", "just", "also",
    "about", "need", "needs", "want", "wants", "help", "helps", "please", "how", "what", "when", "where",
    "which", "who", "all", "any", "some", "more", "most", "other", "such", "own", "same", "too",
}
STOPWORD_WEIGHT = 0.25


def token_idf(conn: sqlite3.Connection, tokens: list[str]) -> dict[str, float]:
    """每个查询词的逆文档频率：稀有词（screenshot、mermaid）权重高，泛词（web、tool）权重低。"""
    total = conn.execute("SELECT COUNT(*) c FROM package_fts").fetchone()["c"] or 1
    idf: dict[str, float] = {}
    for token in tokens:
        try:
            df = conn.execute(
                "SELECT COUNT(*) c FROM package_fts WHERE package_fts MATCH ?", (f'"{token}"*',)
            ).fetchone()["c"]
        except sqlite3.Error:
            df = total
        weight = math.log((total + 1) / (df + 1)) + 0.1
        if token in STOPWORDS:
            weight *= STOPWORD_WEIGHT
        idf[token] = weight
    return idf


def fts_query(text: str) -> str | None:
    tokens = [t.lower() for t in TOKEN_RE.findall(text) if len(t) > 1]
    if not tokens:
        return None
    return " OR ".join(f'"{t}"*' for t in tokens[:12])


def risk_flags(row: sqlite3.Row, cfg: dict) -> list[str]:
    flags = []
    age = age_days(row["created_at"] or row["published_at"])
    if age is not None and age < cfg["min_age_days"]:
        flags.append(f"新包 {int(age)} 天")
    dl = row["downloads_month"]
    if dl is None or dl < cfg["min_downloads_month"]:
        flags.append(f"低下载 {dl if dl is not None else '未知'}")
    if not row["has_pi_manifest"]:
        flags.append("无 pi manifest")
    if not (row["has_repo"] or row["repo_url"]):
        flags.append("无仓库")
    if row["install_scripts"] and row["install_scripts"] != "[]":
        flags.append("含 install 脚本")
    if not row["has_provenance"]:
        flags.append("无 provenance")
    if row["status"] != "verified":
        flags.append("未验证")
    return flags


CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_ZH_TERMS_CACHE: dict[str, str] | None = None


def zh_en_terms(cfg: dict) -> dict[str, str]:
    """中文能力词 → 英文检索词。文件缺失时返回空表（退化为纯语义）。"""
    global _ZH_TERMS_CACHE
    if _ZH_TERMS_CACHE is not None:
        return _ZH_TERMS_CACHE
    path = cfg.get("zh_terms_file") or "zh_en_terms.json"
    if not os.path.isabs(path):
        path = os.path.join(script_dir(), path)
    terms: dict[str, str] = {}
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as fh:
                terms = {k: v for k, v in json.load(fh).items() if not k.startswith("_")}
        except Exception as exc:  # noqa: BLE001
            log(f"中文词典读取失败: {exc}")
    _ZH_TERMS_CACHE = terms
    return terms


def augment_query(query: str, cfg: dict) -> tuple[str, list[str]]:
    """把中文查询扩展成「原文 + 命中的英文检索词」。"""
    terms = zh_en_terms(cfg)
    hits: list[str] = []
    for zh in sorted(terms, key=len, reverse=True):
        if zh in query:
            en = terms[zh]
            if en not in hits:
                hits.append(en)
    if not hits:
        return query, []
    return f"{query} {' '.join(hits)}", hits


def rewrite_query(query: str, cfg: dict) -> list[str]:
    """可选：用本地 chat 模型把中文请求改写成英文检索短语。失败返回空列表。"""
    rw = cfg.get("rewrite") or {}
    if not rw.get("enabled"):
        return []
    prompt = (
        "Convert this Chinese request into 2 short English search phrases for finding a coding-agent extension. "
        "Reply with ONLY a JSON array of strings.\n"
        f"Request: {query}"
    )
    body = json.dumps(
        {
            "model": rw.get("model"),
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": rw.get("max_tokens", 400),
            "temperature": 0,
        }
    ).encode()
    url = (rw.get("base_url") or "").rstrip("/") + "/chat/completions"
    try:
        req = urllib.request.Request(url, data=body, headers={**UA, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=rw.get("timeout", 60)) as resp:
            data = json.loads(resp.read().decode())
        msg = data["choices"][0]["message"]
        text = msg.get("content") or msg.get("reasoning_content") or ""
        match = re.search(r"\[.*?\]", text, re.S)
        phrases = json.loads(match.group(0)) if match else []
        return [p.strip() for p in phrases if isinstance(p, str) and p.strip()][: rw.get("max_queries", 3)]
    except Exception as exc:  # noqa: BLE001
        log(f"查询改写失败: {exc}")
        return []


def search(conn: sqlite3.Connection, cfg: dict, query: str, limit: int,
           include_unverified: bool, notes: list[str] | None = None) -> list[dict]:
    original = query
    cjk = bool(CJK_RE.search(query))
    rewritten: list[str] = []
    zh_hits: list[str] = []
    mode = cfg.get("zh_dictionary_mode", "both")
    fts_text = query
    embed_query = query
    if cjk:
        augmented, zh_hits = augment_query(query, cfg)
        if zh_hits and mode != "off":
            # both：关键词与向量都用扩展词；fts：只给关键词用，向量保留中文原文
            fts_text = augmented
            embed_query = augmented if mode == "both" else original
            if notes is not None:
                notes.append("中文查询：已扩展英文检索词 " + ", ".join(zh_hits))
        elif not zh_hits:
            rewrite_enabled = bool((cfg.get("rewrite") or {}).get("enabled"))
            rewritten = rewrite_query(original, cfg)
            if rewritten and notes is not None:
                notes.append("中文查询：已改写为 " + " / ".join(rewritten))
            elif notes is not None:
                if rewrite_enabled:
                    notes.append("中文查询未命中词典，改写也未返回结果：按原文英文词 + 语义匹配，结果可能不准")
                else:
                    notes.append("中文查询未命中词典且未启用改写（config.json 的 rewrite.enabled）：按原文英文词 + 语义匹配，结果可能不准")
    tokens = [t.lower() for t in TOKEN_RE.findall(fts_text)]
    # 中文查询也要保留原文里的 ASCII 词（GitHub、issue、shell、MCP 等）做关键词匹配
    match = fts_query(fts_text)
    text_rows: list[sqlite3.Row] = []
    if rewritten:
        # 改写出的每个英文短语各取一批候选，合并后统一打分
        for phrase in rewritten:
            sub = fts_query(phrase)
            if not sub:
                continue
            try:
                text_rows += conn.execute(
                    """
                    SELECT p.*, bm25(package_fts, 8.0, 4.0, 2.0, 1.0) AS rank
                    FROM package_fts JOIN packages p ON p.name = package_fts.name
                    WHERE package_fts MATCH ? AND p.status='verified'
                    ORDER BY rank LIMIT 60
                    """,
                    (sub,),
                ).fetchall()
            except sqlite3.Error as exc:
                log(f"FTS 查询失败: {exc}")
        fts_text = original + " " + " ".join(rewritten)
        embed_query = fts_text

    def fts_pool(status_filter: str, pool_limit: int) -> list[sqlite3.Row]:
        if not match:
            return []
        try:
            return conn.execute(
                f"""
                SELECT p.*, bm25(package_fts, 8.0, 4.0, 2.0, 1.0) AS rank
                FROM package_fts JOIN packages p ON p.name = package_fts.name
                WHERE package_fts MATCH ?{status_filter}
                ORDER BY rank LIMIT {pool_limit}
                """,
                (match,),
            ).fetchall()
        except sqlite3.Error as exc:
            log(f"FTS 查询失败: {exc}")
            return []

    text_rows += fts_pool(" AND p.status='verified'", 400)
    if include_unverified:
        text_rows += fts_pool(" AND p.status!='verified'", 150)
    if len(text_rows) < 5:
        like = f"%{fts_text.strip()}%"
        extra = conn.execute(
            "SELECT *, 0 AS rank FROM packages WHERE (name LIKE ? OR description LIKE ?)"
            + ("" if include_unverified else " AND status='verified'")
            + " LIMIT 40",
            (like, like),
        ).fetchall()
        seen = {r["name"] for r in text_rows}
        text_rows += [r for r in extra if r["name"] not in seen]

    rows_by_name: dict[str, sqlite3.Row] = {}
    text_scores: dict[str, float] = {}
    idf = token_idf(conn, tokens) if tokens else {}
    idf_total = sum(idf.values()) or 1.0
    idf_weight = cfg.get("idf_lexical_weight", 0.6)
    for r in text_rows:
        rows_by_name[r["name"]] = r
        # bm25 越负越相关；LIKE 兜底结果的 rank 为 0
        score = abs(r["rank"]) if r["rank"] else 0.5
        name = r["name"].lower()
        desc = (r["description"] or "").lower()
        extra = f"{(r['keywords'] or '').lower()} {(r['readme_snippet'] or '').lower()}"
        if any(t in name for t in tokens):
            score *= 1.6
        elif any(t in desc for t in tokens):
            score *= 1.3
        if tokens:
            # 稀有词加权覆盖：命中稀有词的文档明显优于只命中泛词的文档
            got = 0.0
            for t in tokens:
                if t in name:
                    got += idf.get(t, 0.1)
                elif t in desc:
                    got += 0.7 * idf.get(t, 0.1)
                elif t in extra:
                    got += 0.4 * idf.get(t, 0.1)
            score *= (1.0 - idf_weight) + idf_weight * (got / idf_total)
        text_scores[r["name"]] = score

    # 语义检索：查询向量与已嵌入的包做余弦相似度
    vec_scores: dict[str, float] = {}
    stored_model = get_meta(conn, "embedding_model")
    usable = [b for b in embedding_backends(cfg) if not stored_model or b["model"] == stored_model]
    try:
        if not usable:
            raise RuntimeError(f"没有与索引向量模型（{stored_model}）一致的后端")
        qprefix = cfg.get("embedding_query_prefix") or ""
        qvec = fetch_embeddings([qprefix + embed_query], {**cfg, "embedding_backends": usable})[0]
        scope = "" if include_unverified else " AND p.status='verified'"
        vrows = conn.execute(
            f"SELECT e.name, e.vec FROM embeddings e JOIN packages p ON p.name=e.name WHERE 1=1{scope}"
        ).fetchall()
        for r in vrows:
            vec_scores[r["name"]] = cosine(qvec, unpack_vector(r["vec"]))
        if vec_scores:
            top = sorted(vec_scores.items(), key=lambda kv: -kv[1])[:120]
            values = [v for _, v in top]
            mean = sum(values) / len(values)
            var = sum((v - mean) ** 2 for v in values) / max(1, len(values) - 1)
            std = math.sqrt(var) or 1.0
            # 余弦分数通常挤在很窄的区间，用 z-score 拉开差距
            vec_scores = {n: min(1.0, max(0.0, 0.5 + (v - mean) / (4 * std))) for n, v in top}
    except Exception as exc:  # noqa: BLE001
        if notes is not None:
            notes.append(f"语义检索不可用，仅按关键词匹配（{exc}）")
        semantic_backend = None
    else:
        semantic_backend = LAST_EMBEDDING_BACKEND

    missing = [n for n in vec_scores if n not in rows_by_name]
    for i in range(0, len(missing), 200):
        chunk = missing[i : i + 200]
        marks = ",".join("?" * len(chunk))
        for r in conn.execute(f"SELECT *, 0 AS rank FROM packages WHERE name IN ({marks})", chunk):
            rows_by_name[r["name"]] = r

    max_text = max(text_scores.values(), default=0.0)
    max_vec = 1.0 if vec_scores else 0.0
    w_text, w_vec = cfg.get("text_weight", 0.4), cfg.get("semantic_weight", 0.6)
    if not vec_scores:
        w_text, w_vec = 1.0, 0.0
    elif not text_scores:
        w_text, w_vec = 0.0, 1.0

    scored = []
    for name, r in rows_by_name.items():
        if r["status"] != "verified" and not include_unverified:
            continue
        base = 0.0
        how = []
        if name in text_scores and max_text > 0:
            base += w_text * text_scores[name] / max_text
            how.append("关键词")
        if name in vec_scores and max_vec > 0:
            base += w_vec * max(0.0, vec_scores[name]) / max_vec
            how.append("语义")
        if base <= 0:
            continue
        dl = r["downloads_month"] or 0
        score = base * (1.0 + cfg.get("download_prior", 0.15) * math.log10(1 + dl))
        # 蹭 pi-package 关键字的通用工具降权，pi 专用包加权
        score *= cfg.get("pi_specific_boost", 1.3) if r["pi_specific"] else cfg.get("generic_penalty", 0.6)
        age = age_days(r["created_at"] or r["published_at"])
        if age is not None and age < cfg["min_age_days"]:
            score *= 0.5
        scored.append((score, r, "+".join(how)))
    scored.sort(key=lambda triple: -triple[0])

    verified = [t for t in scored if t[1]["status"] == "verified"][:limit]
    unverified = [t for t in scored if t[1]["status"] != "verified"][: cfg["max_unverified_results"]]
    out = []
    for score, r, how in verified + unverified:
        manifest = json.loads(r["pi_manifest"]) if r["pi_manifest"] else {}
        kinds = [k for k in ("extensions", "skills", "prompts", "themes") if k in manifest]
        out.append(
            {
                "name": r["name"],
                "version": r["version"],
                "description": r["description"],
                "status": r["status"],
                "reason": r["status_reason"],
                "downloads_month": r["downloads_month"],
                "age_days": int(age_days(r["created_at"] or r["published_at"]) or 0),
                "kinds": kinds,
                "repo": r["repo_url"],
                "npm": r["npm_url"],
                "install": f"pi install npm:{r['name']}",
                "risk_flags": risk_flags(r, cfg),
                "match": how,
                "score": round(score, 4),
            }
        )
    return out


def kb_search_semantic_available() -> bool:
    """最近一次 search 是否成功用到语义向量。"""
    return LAST_EMBEDDING_BACKEND is not None


def format_results(results: list[dict], query: str, conn: sqlite3.Connection,
                   include_unverified: bool, notes: list[str] | None = None) -> str:
    total = conn.execute("SELECT COUNT(*) c FROM packages").fetchone()["c"]
    verified = conn.execute("SELECT COUNT(*) c FROM packages WHERE status='verified'").fetchone()["c"]
    synced = get_meta(conn, "metadata_synced_at") or "未知"
    head = (
        f"扩展知识库（数据截至 {synced}；verified {verified} / 共 {total} 条）\n"
        f"查询: {query!r} — 命中 {len(results)} 条"
        + ("（含未验证包，仅供参考，不要直接推荐安装）" if include_unverified else "")
    )
    if notes:
        head += "\n注意: " + "；".join(notes)
    if not results:
        return head + "\n没有符合条件的扩展。可换关键词，或用 include_unverified=true 查看未验证包。"
    lines = [head, ""]
    for i, r in enumerate(results, 1):
        mark = "✓verified" if r["status"] == "verified" else "⚠unverified"
        lines.append(f"{i}. {r['name']}@{r['version']}  {mark}  匹配: {r.get('match', '关键词')}")
        if r["description"]:
            lines.append(f"   {r['description'][:160]}")
        kinds = "/".join(r["kinds"]) or "未知类型"
        lines.append(
            f"   类型 {kinds} | 月下载 {r['downloads_month'] if r['downloads_month'] is not None else '未知'}"
            f" | 发布 {r['age_days']} 天前 | 仓库 {r['repo'] or '无'}"
        )
        lines.append(f"   安装: {r['install']}")
        flags = [f for f in r["risk_flags"] if f != "未验证" or r["status"] != "verified"]
        if flags:
            lines.append("   风险: " + "、".join(flags))
        if r["status"] != "verified" and r["reason"]:
            lines.append(f"   未通过门槛: {r['reason']}")
        lines.append("")
    lines.append("仅推荐，不安装。安装前请审查源码，并由用户确认后自行执行 pi install。")
    return "\n".join(lines)


# ---------- 状态 / pin ----------

def status(conn: sqlite3.Connection, cfg: dict) -> dict:
    counts = {
        r["status"]: r["c"]
        for r in conn.execute("SELECT status, COUNT(*) c FROM packages GROUP BY status")
    }
    meta_synced = get_meta(conn, "metadata_synced_at")
    dl_synced = get_meta(conn, "downloads_synced_at")
    trust_synced = get_meta(conn, "trust_synced_at")
    meta_age = age_days(meta_synced)
    dl_age = age_days(dl_synced)
    stale = []
    if meta_age is None or meta_age * 24 > cfg["metadata_ttl_hours"]:
        stale.append("metadata")
    if dl_age is None or dl_age > cfg["downloads_ttl_days"]:
        stale.append("downloads")
    last_runs = [
        dict(r)
        for r in conn.execute(
            "SELECT kind, started_at, finished_at, ok, detail FROM sync_runs ORDER BY id DESC LIMIT 6"
        )
    ]
    lock_path = os.path.join(kb_dir(), "sync.lock")
    running = False
    if os.path.exists(lock_path):
        try:
            with open(lock_path, "w") as fh:
                try:
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(fh, fcntl.LOCK_UN)
                except BlockingIOError:
                    running = True
        except OSError:
            running = False
    return {
        "db": db_path(),
        "counts": counts,
        "total": sum(counts.values()),
        "empty": sum(counts.values()) == 0,
        "sync_running": running,
        "metadata_synced_at": meta_synced,
        "downloads_synced_at": dl_synced,
        "trust_synced_at": trust_synced,
        "evaluated_at": get_meta(conn, "evaluated_at"),
        "embeddings_synced_at": get_meta(conn, "embeddings_synced_at"),
        "embeddings": conn.execute("SELECT COUNT(*) c FROM embeddings").fetchone()["c"],
        "stale": stale,
        "config": cfg,
        "recent_runs": last_runs,
    }


def set_pin(conn: sqlite3.Connection, name: str, pinned: bool) -> str:
    cur = conn.execute("UPDATE packages SET pinned=? WHERE name=?", (1 if pinned else 0, name))
    conn.commit()
    if cur.rowcount == 0:
        return f"知识库里没有 {name}"
    return f"{name} pinned={pinned}"


def seed_installed_pins(conn: sqlite3.Connection) -> str:
    """把 pi settings.json 里已安装的 npm 包标记为 pinned。"""
    paths = [os.path.join(os.path.expanduser("~"), ".pi", "agent", "settings.json")]
    pinned = []
    for path in paths:
        if not os.path.exists(path):
            continue
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except Exception:  # noqa: BLE001
            continue
        for spec in data.get("packages") or []:
            if not isinstance(spec, str) or not spec.startswith("npm:"):
                continue
            raw = spec[4:]
            if raw.startswith("@"):
                pkg = raw.rsplit("@", 1)[0] if raw.count("@") > 1 else raw
            else:
                pkg = raw.split("@")[0]
            pinned.append(pkg)
    for pkg in pinned:
        conn.execute("UPDATE packages SET pinned=1 WHERE name=?", (pkg,))
    conn.commit()
    return f"pinned from settings: {pinned}"


# ---------- 环境自检 ----------

def doctor(conn: sqlite3.Connection, cfg: dict) -> dict:
    """一次性检查环境与索引状态，给普通用户可读的结论。"""
    checks: list[dict] = []

    def add(name: str, ok: bool, detail: str, fix: str = "") -> None:
        checks.append({"check": name, "ok": ok, "detail": detail, "fix": fix})

    py = sys.version_info
    add("python", py >= (3, 10), f"{py.major}.{py.minor}.{py.micro}", "需要 Python 3.10+")
    try:
        probe = sqlite3.connect(":memory:")
        probe.execute("CREATE VIRTUAL TABLE t USING fts5(a)")
        probe.close()
        add("sqlite-fts5", True, f"sqlite {sqlite3.sqlite_version}")
    except sqlite3.Error as exc:
        add("sqlite-fts5", False, str(exc), "需要带 FTS5 的 SQLite（换 Python 发行版或升级 SQLite）")

    total = conn.execute("SELECT COUNT(*) c FROM packages").fetchone()["c"]
    verified = conn.execute("SELECT COUNT(*) c FROM packages WHERE status='verified'").fetchone()["c"]
    if total == 0:
        add("index", False, "索引为空", "运行 `python3 kb.py bootstrap`（几分钟）或 `python3 kb.py all`（完整）")
    else:
        add("index", True, f"{total} 个包，verified {verified}")

    st = status(conn, cfg)
    add("freshness", not st["stale"], "全部新鲜" if not st["stale"] else "待刷新: " + ", ".join(st["stale"]),
        "运行 `python3 kb.py all` 或在 pi 里 /pkg-kb sync")
    add("sync-lock", not st["sync_running"], "同步进行中" if st["sync_running"] else "空闲",
        "等待当前同步结束；若无进程却一直显示进行中，删除 ~/.pi/agent/pkg-kb/sync.lock")

    stored_model = get_meta(conn, "embedding_model")
    backends = embedding_backends(cfg)
    if not backends:
        add("embedding", False, "未配置 embedding_backends", "在 config.json 里配置 embedding_backends")
    else:
        usable = [b for b in backends if not stored_model or b["model"] == stored_model]
        if stored_model and not usable:
            add("embedding", False, f"没有与索引向量模型（{stored_model}）一致的后端",
                "在 config.json 里把 embedding_backends 的 model 改成 " + stored_model + "，或重跑 `python3 kb.py embed`")
        else:
            ok_backend = None
            errors = []
            for backend in usable:
                try:
                    _post_embeddings(backend, ["ping"])
                    ok_backend = backend
                    break
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{backend.get('name') or backend['base_url']}: {exc}")
            if ok_backend:
                add("embedding", True, f"{ok_backend.get('name')} / {ok_backend['model']} 可用")
            else:
                add("embedding", False, "；".join(errors) or "全部后端不可用",
                    "语义检索会自动降级为纯关键词；启动 LM Studio 并加载 embedding 模型可恢复")

    terms_path = cfg.get("zh_terms_file") or "zh_en_terms.json"
    if not os.path.isabs(terms_path):
        terms_path = os.path.join(script_dir(), terms_path)
    if os.path.exists(terms_path):
        add("zh-terms", True, f"{len(zh_en_terms(cfg))} 条中文能力词")
    else:
        add("zh-terms", False, f"缺少 {terms_path}", "中文查询将只走语义匹配，效果变差")

    return {"ok": all(c["ok"] for c in checks), "checks": checks}


def format_doctor(report: dict) -> str:
    lines = ["环境自检：" + ("全部通过" if report["ok"] else "有问题")]
    for c in report["checks"]:
        mark = "✓" if c["ok"] else "✗"
        lines.append(f"  {mark} {c['check']}: {c['detail']}")
        if not c["ok"] and c["fix"]:
            lines.append(f"      处理: {c['fix']}")
    return "\n".join(lines)


# ---------- 导入探测缓存 ----------

def import_probe(conn: sqlite3.Connection, search_json: str | None, downloads_json: str | None) -> str:
    ts = iso(now())
    added = 0
    if search_json:
        with open(search_json, encoding="utf-8") as fh:
            data = json.load(fh)
        for name, pkg in data.items():
            conn.execute(
                """
                INSERT INTO packages(name, version, description, keywords, author, published_at,
                                     npm_url, repo_url, first_seen_at, last_seen_at)
                VALUES(?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(name) DO UPDATE SET version=excluded.version, description=excluded.description,
                  keywords=excluded.keywords, author=excluded.author, published_at=excluded.published_at,
                  last_seen_at=excluded.last_seen_at
                """,
                (
                    name,
                    pkg.get("version"),
                    (pkg.get("desc") or "")[:1000],
                    json.dumps(pkg.get("keywords") or [], ensure_ascii=False),
                    pkg.get("author"),
                    pkg.get("date"),
                    (pkg.get("links") or {}).get("npm") or f"https://www.npmjs.com/package/{name}",
                    (pkg.get("links") or {}).get("repository"),
                    ts,
                    ts,
                ),
            )
            added += 1
        set_meta(conn, "metadata_synced_at", ts)
    if downloads_json:
        with open(downloads_json, encoding="utf-8") as fh:
            dl = json.load(fh)
        for name, value in dl.items():
            if isinstance(value, int):
                conn.execute(
                    "UPDATE packages SET downloads_month=?, downloads_at=? WHERE name=?",
                    (value, ts, name),
                )
        set_meta(conn, "downloads_synced_at", ts)
    conn.commit()
    rebuild_fts(conn)
    return f"imported packages={added}"


# ---------- CLI ----------

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="pi 扩展知识库")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("metadata")
    p = sub.add_parser("downloads")
    p.add_argument("--workers", type=int, default=1)
    p.add_argument("--limit", type=int)
    p.add_argument("--sleep", type=float, default=0.2)
    p = sub.add_parser("trust")
    p.add_argument("--limit", type=int)
    sub.add_parser("evaluate")
    p = sub.add_parser("all")
    p.add_argument("--quick", action="store_true", help="只抓可能转正的包，适合首次建库")
    sub.add_parser("bootstrap")
    sub.add_parser("pin-installed")
    p = sub.add_parser("doctor")
    p.add_argument("--json", action="store_true")
    sub.add_parser("status")
    p = sub.add_parser("embed")
    p.add_argument("--limit", type=int)
    p = sub.add_parser("search")
    p.add_argument("--query", required=True)
    p.add_argument("--limit", type=int)
    p.add_argument("--include-unverified", action="store_true")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("pin")
    p.add_argument("name")
    p = sub.add_parser("unpin")
    p.add_argument("name")
    p = sub.add_parser("import-probe")
    p.add_argument("--search-json")
    p.add_argument("--downloads-json")

    args = parser.parse_args(argv)
    cfg = load_config()
    conn = connect()

    try:
        if args.cmd == "search":
            limit = args.limit or cfg["search_default_limit"]
            notes: list[str] = []
            if conn.execute("SELECT COUNT(*) c FROM packages").fetchone()["c"] == 0:
                notes.append("索引为空：首次使用需要先建立索引，运行 `python3 kb.py bootstrap`（几分钟）或在 pi 里执行 /pkg-kb quick")
            results = search(conn, cfg, args.query, limit, args.include_unverified, notes)
            if args.json:
                print(json.dumps({
                    "results": results,
                    "notes": notes,
                    "semantic": {"available": kb_search_semantic_available(), "backend": LAST_EMBEDDING_BACKEND},
                }, ensure_ascii=False, indent=2))
            else:
                print(format_results(results, args.query, conn, args.include_unverified, notes))
            return 0
        if args.cmd == "status":
            print(json.dumps(status(conn, cfg), ensure_ascii=False, indent=2))
            return 0
        if args.cmd == "pin":
            print(set_pin(conn, args.name, True))
            print(evaluate(conn, cfg))
            return 0
        if args.cmd == "unpin":
            print(set_pin(conn, args.name, False))
            print(evaluate(conn, cfg))
            return 0
        if args.cmd == "import-probe":
            print(import_probe(conn, args.search_json, args.downloads_json))
            return 0
        if args.cmd == "doctor":
            report = doctor(conn, cfg)
            print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else format_doctor(report))
            return 0 if report["ok"] else 1
        if args.cmd == "pin-installed":
            print(seed_installed_pins(conn))
            print(evaluate(conn, cfg))
            return 0

        # 以下命令会写库，加锁避免并发同步
        os.makedirs(kb_dir(), exist_ok=True)
        lock_path = os.path.join(kb_dir(), "sync.lock")
        with open(lock_path, "w") as lock_fh:
            try:
                fcntl.flock(lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                log("已有同步在运行，跳过")
                return 0
            if args.cmd == "bootstrap" or (args.cmd == "all" and args.quick):
                print(seed_installed_pins(conn))
                ok = run_sync(conn, "metadata", lambda: sync_metadata(conn))
                ok = run_sync(conn, "downloads", lambda: sync_downloads(conn, cfg, 1, None, 0.2, True)) and ok
                ok = run_sync(conn, "trust", lambda: sync_trust(conn, cfg)) and ok
                ok = run_sync(conn, "evaluate", lambda: evaluate(conn, cfg)) and ok
                ok = run_sync(conn, "embed", lambda: sync_embeddings(conn, cfg)) and ok
            elif args.cmd == "metadata":
                ok = run_sync(conn, "metadata", lambda: sync_metadata(conn))
            elif args.cmd == "downloads":
                ok = run_sync(
                    conn,
                    "downloads",
                    lambda: sync_downloads(conn, cfg, args.workers, args.limit, args.sleep),
                )
            elif args.cmd == "trust":
                ok = run_sync(conn, "trust", lambda: sync_trust(conn, cfg, args.limit))
            elif args.cmd == "evaluate":
                ok = run_sync(conn, "evaluate", lambda: evaluate(conn, cfg))
            elif args.cmd == "embed":
                ok = run_sync(conn, "embed", lambda: sync_embeddings(conn, cfg, args.limit))
            else:
                print(seed_installed_pins(conn))
                ok = run_sync(conn, "metadata", lambda: sync_metadata(conn))
                ok = run_sync(
                    conn,
                    "downloads",
                    lambda: sync_downloads(conn, cfg, 1, cfg.get("downloads_max_per_run"), 0.2, args.quick),
                ) and ok
                ok = run_sync(conn, "trust", lambda: sync_trust(conn, cfg)) and ok
                ok = run_sync(conn, "evaluate", lambda: evaluate(conn, cfg)) and ok
                ok = run_sync(conn, "embed", lambda: sync_embeddings(conn, cfg)) and ok
            return 0 if ok else 1
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
