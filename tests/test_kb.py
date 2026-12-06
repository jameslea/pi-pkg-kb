#!/usr/bin/env python3
"""kb.py 的离线测试：全部使用临时库和替换的抓取函数，不访问网络。"""

import importlib.util
import json
import os
import tempfile
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("kb", os.path.join(HERE, "kb.py"))
kb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kb)


def make_pkg(name, days_ago, downloads, manifest=True, repo="https://github.com/x/y", seen_days_ago=0):
    import datetime as dt

    now = kb.now()
    return {
        "name": name,
        "version": "1.0.0",
        "description": f"{name} description",
        "keywords": json.dumps(["pi-package"]),
        "author": "tester",
        "published_at": kb.iso(now - dt.timedelta(days=days_ago)),
        "created_at": kb.iso(now - dt.timedelta(days=days_ago)),
        "npm_url": f"https://www.npmjs.com/package/{name}",
        "repo_url": repo,
        "first_seen_at": kb.iso(now - dt.timedelta(days=days_ago)),
        "last_seen_at": kb.iso(now - dt.timedelta(days=seen_days_ago)),
        "downloads_month": downloads,
        "downloads_at": kb.iso(now),
        "has_pi_manifest": 1 if manifest else 0,
        "pi_manifest": json.dumps({"extensions": ["./index.ts"]}) if manifest else None,
        "has_repo": 1 if repo else 0,
        "install_scripts": "[]",
        "has_provenance": 0,
        "maintainers": 1,
        "readme_snippet": "",
        "trust_checked_at": kb.iso(now),
        "status": "quarantined",
        "status_reason": None,
        "pinned": 0,
    }


class KbTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["PI_PKG_KB_DIR"] = self.tmp.name
        self.conn = kb.connect()
        self.cfg = dict(kb.DEFAULT_CONFIG)
        for pkg in [
            make_pkg("pi-old-good", 200, 5000),
            make_pkg("pi-young", 10, 9000),
            make_pkg("pi-low-dl", 200, 100),
            make_pkg("pi-no-manifest", 200, 5000, manifest=False),
            make_pkg("pi-no-repo", 200, 5000, repo=None),
            make_pkg("pi-gone", 200, 5000, seen_days_ago=30),
        ]:
            cols = list(pkg)
            self.conn.execute(
                f"INSERT INTO packages({','.join(cols)}) VALUES({','.join('?' * len(cols))})",
                [pkg[c] for c in cols],
            )
        self.conn.commit()
        kb.rebuild_fts(self.conn)
        # 默认离线：语义检索不可用，测试不访问网络
        self._real_fetch_embeddings = kb.fetch_embeddings
        kb.fetch_embeddings = lambda texts, cfg, primary_only=False: (_ for _ in ()).throw(RuntimeError("offline"))

    def tearDown(self):
        kb.fetch_embeddings = self._real_fetch_embeddings
        self.conn.close()
        self.tmp.cleanup()
        os.environ.pop("PI_PKG_KB_DIR", None)

    def test_evaluate_gates(self):
        detail = kb.evaluate(self.conn, self.cfg)
        self.assertIn("verified=1", detail)
        rows = {r["name"]: r for r in self.conn.execute("SELECT * FROM packages")}
        self.assertEqual(rows["pi-old-good"]["status"], "verified")
        self.assertEqual(rows["pi-young"]["status"], "quarantined")
        self.assertEqual(rows["pi-low-dl"]["status"], "quarantined")
        self.assertEqual(rows["pi-no-manifest"]["status"], "quarantined")
        self.assertEqual(rows["pi-no-repo"]["status"], "quarantined")
        self.assertEqual(rows["pi-gone"]["status"], "quarantined")
        self.assertIn("发布仅", rows["pi-young"]["status_reason"])

    def test_pin_overrides_gates_but_keeps_reason(self):
        kb.set_pin(self.conn, "pi-young", True)
        kb.evaluate(self.conn, self.cfg)
        row = self.conn.execute("SELECT * FROM packages WHERE name='pi-young'").fetchone()
        self.assertEqual(row["status"], "verified")
        self.assertIn("pinned", row["status_reason"])
        self.assertIn("发布仅", row["status_reason"])

    def test_search_hides_unverified_by_default(self):
        kb.evaluate(self.conn, self.cfg)
        results = kb.search(self.conn, self.cfg, "old good", 8, False)
        names = [r["name"] for r in results]
        self.assertIn("pi-old-good", names)
        self.assertNotIn("pi-young", names)
        self.assertNotIn("pi-low-dl", names)

    def test_search_include_unverified_and_ranking(self):
        kb.evaluate(self.conn, self.cfg)
        results = kb.search(self.conn, self.cfg, "pi", 8, True)
        names = [r["name"] for r in results]
        self.assertEqual(names[0], "pi-old-good")  # verified 永远排在未验证之前
        self.assertIn("pi-young", names)
        unverified = [r for r in results if r["status"] != "verified"]
        self.assertLessEqual(len(unverified), self.cfg["max_unverified_results"])
        self.assertTrue(all("未验证" in r["risk_flags"] for r in unverified))

    def test_verified_not_crowded_out_by_name_matches(self):
        for i in range(120):
            pkg = make_pkg(f"pi-mcp-filler-{i}", 5, 10)
            cols = list(pkg)
            self.conn.execute(
                f"INSERT INTO packages({','.join(cols)}) VALUES({','.join('?' * len(cols))})",
                [pkg[c] for c in cols],
            )
        self.conn.execute("UPDATE packages SET description='MCP adapter for pi' WHERE name='pi-old-good'")
        self.conn.commit()
        kb.rebuild_fts(self.conn)
        kb.evaluate(self.conn, self.cfg)
        names = [r["name"] for r in kb.search(self.conn, self.cfg, "mcp", 8, False)]
        self.assertIn("pi-old-good", names)

    def test_semantic_match_without_keyword_overlap(self):
        kb.evaluate(self.conn, self.cfg)
        self.conn.execute(
            "UPDATE packages SET description='Headless Chrome driver for agents' WHERE name='pi-old-good'")
        self.conn.commit()
        kb.rebuild_fts(self.conn)

        # 假嵌入：查询与 pi-old-good 方向一致，其余正交
        def fake(texts, cfg, primary_only=False):
            return [[1.0, 0.0] if "browser" in t or "Headless" in t else [0.0, 1.0] for t in texts]

        kb.fetch_embeddings = fake
        kb.sync_embeddings(self.conn, self.cfg)
        notes = []
        results = kb.search(self.conn, self.cfg, "browser", 8, False, notes)
        names = [r["name"] for r in results]
        self.assertIn("pi-old-good", names)
        self.assertEqual(results[0]["match"], "语义")
        self.assertEqual(notes, [])

    def test_fallback_when_embedding_unavailable(self):
        kb.evaluate(self.conn, self.cfg)
        notes = []
        results = kb.search(self.conn, self.cfg, "old good", 8, False, notes)
        self.assertTrue(any("语义检索不可用" in n for n in notes))
        self.assertIn("pi-old-good", [r["name"] for r in results])

    def test_cjk_query_expands_with_dictionary(self):
        kb.evaluate(self.conn, self.cfg)
        self.conn.execute(
            "UPDATE packages SET description='Headless Chrome driver for agents' WHERE name='pi-old-good'")
        self.conn.commit()
        kb.rebuild_fts(self.conn)
        kb.fetch_embeddings = lambda texts, cfg, primary_only=False: [[1.0, 0.0] if "Chrome" in t or "web page" in t else [0.0, 1.0] for t in texts]
        kb.sync_embeddings(self.conn, self.cfg)
        notes = []
        results = kb.search(self.conn, self.cfg, "我想让 agent 打开网页", 8, False, notes)
        self.assertTrue(any("已扩展英文检索词" in n for n in notes), notes)
        self.assertIn("pi-old-good", [r["name"] for r in results])

    def test_cjk_query_without_dictionary_hits_falls_back_to_semantics(self):
        kb.evaluate(self.conn, self.cfg)
        kb.fetch_embeddings = lambda texts, cfg, primary_only=False: [[1.0, 0.0] for _ in texts]
        kb.sync_embeddings(self.conn, self.cfg)
        notes = []
        kb.search(self.conn, self.cfg, "帮我搞定这件事", 8, False, notes)
        self.assertTrue(any("按原文英文词 + 语义匹配" in n for n in notes), notes)

    def test_augment_query_longest_match_first(self):
        augmented, hits = kb.augment_query("我想做浏览器自动化并截图", self.cfg)
        self.assertIn("browser automation", hits)
        self.assertIn("screenshot", hits)
        self.assertIn("browser automation", augmented)
        self.assertEqual(kb.augment_query("no chinese here", self.cfg), ("no chinese here", []))

    def test_generic_packages_are_downweighted(self):
        kb.evaluate(self.conn, self.cfg)
        self.conn.execute(
            "INSERT INTO packages(name, version, description, keywords, published_at, created_at, "
            "last_seen_at, downloads_month, downloads_at, has_pi_manifest, pi_manifest, has_repo, repo_url, "
            "install_scripts, has_provenance, maintainers, readme_snippet, trust_checked_at, status, status_reason, pinned) "
            "VALUES('generic-tool', '1.0.0', 'Context compression for all agents', '[]', ?, ?, ?, 900000, ?, 1, "
            "'{\"extensions\": [\"./index.ts\"]}', 1, 'https://github.com/x/y', '[]', 0, 1, '', ?, 'verified', "
            "'通过全部门槛', 0)",
            (kb.iso(kb.now() - __import__("datetime").timedelta(days=300)), kb.iso(kb.now()),
             kb.iso(kb.now()), kb.iso(kb.now()), kb.iso(kb.now())),
        )
        self.conn.commit()
        kb.rebuild_fts(self.conn)
        kb.evaluate(self.conn, self.cfg)
        rows = {r["name"]: r["pi_specific"] for r in self.conn.execute("SELECT name, pi_specific FROM packages")}
        self.assertEqual(rows["pi-old-good"], 1)
        self.assertEqual(rows["generic-tool"], 0)

    def test_sync_embeddings_skips_unchanged(self):
        kb.evaluate(self.conn, self.cfg)
        calls = []

        def fake(texts, cfg, primary_only=False):
            calls.append(len(texts))
            return [[0.1, 0.2, 0.3] for _ in texts]

        kb.fetch_embeddings = fake
        detail = kb.sync_embeddings(self.conn, self.cfg)
        # verified 1 个 + 年龄达标的隔离区包（embed_age_days=90）4 个
        self.assertIn("embedded=5", detail)
        self.assertEqual(kb.sync_embeddings(self.conn, self.cfg), "nothing to do")
        self.conn.execute("UPDATE packages SET description='changed' WHERE name='pi-old-good'")
        self.conn.commit()
        self.assertIn("embedded=1", kb.sync_embeddings(self.conn, self.cfg))

    def test_embedding_backend_fallback(self):
        kb.fetch_embeddings = self._real_fetch_embeddings
        calls = []

        def fake_post(backend, texts):
            calls.append(backend["name"])
            if backend["name"] == "primary":
                raise RuntimeError("connection refused")
            return [[0.1, 0.2] for _ in texts]

        kb._post_embeddings = fake_post
        cfg = {**self.cfg, "embedding_backends": [
            {"name": "primary", "base_url": "http://a/v1", "model": "m1"},
            {"name": "secondary", "base_url": "http://b/v1", "model": "m1"},
        ]}
        vectors = kb.fetch_embeddings(["x"], cfg)
        self.assertEqual(len(vectors), 1)
        self.assertEqual(calls, ["primary", "secondary"])
        self.assertEqual(kb.LAST_EMBEDDING_BACKEND, "secondary")

    def test_embedding_all_backends_fail(self):
        kb.fetch_embeddings = self._real_fetch_embeddings

        def fake_post(backend, texts):
            raise RuntimeError("down")

        kb._post_embeddings = fake_post
        cfg = {**self.cfg, "embedding_backends": [
            {"name": "primary", "base_url": "http://a/v1", "model": "m1"},
        ]}
        with self.assertRaises(RuntimeError) as ctx:
            kb.fetch_embeddings(["x"], cfg)
        self.assertIn("primary", str(ctx.exception))
        self.assertIsNone(kb.LAST_EMBEDDING_BACKEND)

    def test_search_requires_model_match(self):
        kb.evaluate(self.conn, self.cfg)
        kb.set_meta(self.conn, "embedding_model", "model-a")
        kb.fetch_embeddings = lambda texts, cfg, primary_only=False: (_ for _ in ()).throw(
            AssertionError("不应请求：模型不一致"))
        cfg = {**self.cfg, "embedding_backends": [
            {"name": "other", "base_url": "http://b/v1", "model": "model-b"},
        ]}
        notes = []
        results = kb.search(self.conn, cfg, "old good", 8, False, notes)
        self.assertTrue(any("模型" in n for n in notes), notes)
        self.assertIn("pi-old-good", [r["name"] for r in results])

    def test_idf_prefers_rare_term_over_stopword(self):
        kb.evaluate(self.conn, self.cfg)
        self.conn.execute(
            "UPDATE packages SET description='Generic tool that can take many things' WHERE name='pi-low-dl'")
        self.conn.execute(
            "UPDATE packages SET description='Takes mermaid screenshots of pages' WHERE name='pi-old-good'")
        self.conn.execute("UPDATE packages SET status='verified', downloads_month=900 WHERE name='pi-low-dl'")
        self.conn.commit()
        kb.rebuild_fts(self.conn)
        kb.fetch_embeddings = lambda texts, cfg, primary_only=False: [[1.0, 0.0] for _ in texts]
        kb.sync_embeddings(self.conn, self.cfg)
        names = [r["name"] for r in kb.search(self.conn, self.cfg, "take mermaid screenshots", 5, False)]
        self.assertEqual(names[0], "pi-old-good", names)

    def test_stopwords_are_downweighted(self):
        idf = kb.token_idf(self.conn, ["take", "mermaid"])
        self.assertLess(idf["take"], idf["mermaid"])

    def test_doctor_reports_all_green(self):
        kb.evaluate(self.conn, self.cfg)
        kb.set_meta(self.conn, "metadata_synced_at", kb.iso(kb.now()))
        kb.set_meta(self.conn, "downloads_synced_at", kb.iso(kb.now()))
        kb.set_meta(self.conn, "embedding_model", "m1")
        kb._post_embeddings = lambda backend, texts: [[0.1, 0.2] for _ in texts]
        cfg = {**self.cfg, "embedding_backends": [{"name": "fake", "base_url": "http://x/v1", "model": "m1"}]}
        report = kb.doctor(self.conn, cfg)
        names = {c["check"]: c["ok"] for c in report["checks"]}
        self.assertTrue(names["python"])
        self.assertTrue(names["sqlite-fts5"])
        self.assertTrue(names["index"])
        self.assertTrue(names["embedding"])
        self.assertIn("全部通过", kb.format_doctor(report))

    def test_doctor_flags_empty_index_and_dead_backend(self):
        empty_dir = tempfile.mkdtemp()
        os.environ["PI_PKG_KB_DIR"] = empty_dir
        conn = kb.connect()
        kb._post_embeddings = lambda backend, texts: (_ for _ in ()).throw(RuntimeError("connection refused"))
        report = kb.doctor(conn, self.cfg)
        by_name = {c["check"]: c for c in report["checks"]}
        self.assertFalse(by_name["index"]["ok"])
        self.assertIn("bootstrap", by_name["index"]["fix"])
        self.assertFalse(by_name["embedding"]["ok"])
        self.assertFalse(report["ok"])
        conn.close()
        os.environ["PI_PKG_KB_DIR"] = self.tmp.name
        import shutil

        shutil.rmtree(empty_dir, ignore_errors=True)

    def test_quick_downloads_only_fetches_promotable(self):
        self.conn.execute("UPDATE packages SET downloads_at=NULL")
        self.conn.commit()
        fetched = []

        def bulk(names):
            fetched.extend(names)
            return {n: 42 for n in names}

        kb.fetch_downloads_bulk = bulk
        kb.fetch_downloads_single = lambda name: {name: 43}
        detail = kb.sync_downloads(self.conn, self.cfg, quick=True)
        # 只有年龄达标的包（pi-old-good 等 5 个 200 天包）和已 pin 的包会被抓
        self.assertNotIn("pi-young", fetched)
        self.assertIn("pi-old-good", fetched)
        self.assertIn("quick" if False else "updated=", detail)

    def test_search_notes_empty_index(self):
        conn = kb.connect()
        out = kb.format_results([], "browser", conn, False, ["索引为空：首次使用需要先建立索引"])
        self.assertIn("索引为空", out)
        conn.close()

    def test_audit_records_transitions(self):
        kb.evaluate(self.conn, self.cfg)
        rows = self.conn.execute("SELECT * FROM status_audit").fetchall()
        self.assertTrue(rows)
        names = {r["name"] for r in rows}
        self.assertIn("pi-old-good", names)

    def test_status_reports_stale(self):
        st = kb.status(self.conn, self.cfg)
        self.assertIn("metadata", st["stale"])
        self.assertIn("downloads", st["stale"])
        self.assertEqual(st["total"], 6)

    def test_metadata_sync_dedupes_and_stalls(self):
        pages = {
            0: {"objects": [{"package": {"name": "pi-old-good", "version": "2.0.0", "description": "updated",
                                         "keywords": ["pi-package"], "date": kb.iso(kb.now()),
                                         "links": {"npm": "https://www.npmjs.com/package/pi-old-good"}}}],
                "total": 3},
            250: {"objects": [{"package": {"name": "pi-brand-new", "version": "0.1.0", "description": "new",
                                           "keywords": ["pi-package"], "date": kb.iso(kb.now())}}], "total": 3},
            500: {"objects": [{"package": {"name": "pi-brand-new", "version": "0.1.0", "description": "new",
                                           "keywords": ["pi-package"], "date": kb.iso(kb.now())}}], "total": 3},
            750: {"objects": [], "total": 3},
        }
        kb.fetch_search_page = lambda offset: pages[offset]
        detail = kb.sync_metadata(self.conn)
        self.assertIn("total=7", detail)
        row = self.conn.execute("SELECT version FROM packages WHERE name='pi-old-good'").fetchone()
        self.assertEqual(row["version"], "2.0.0")

    def test_metadata_sync_pages_through_known_packages(self):
        # 库中已有全部包时，仍应翻完所有分页并刷新 last_seen_at
        pages = {}
        for i in range(4):
            pages[i * 250] = {"objects": [
                {"package": {"name": f"pi-page{i}-{j}", "version": "1.0.0", "description": "d",
                             "keywords": ["pi-package"], "date": kb.iso(kb.now())}}
                for j in range(3)
            ], "total": 12}
        pages[1000] = {"objects": [], "total": 12}
        kb.fetch_search_page = lambda offset: pages[offset]
        first = kb.sync_metadata(self.conn)
        self.assertIn("pages=4", first)
        second = kb.sync_metadata(self.conn)
        self.assertIn("pages=4", second)  # 不会因为“库里都有”而提前停止
        rows = self.conn.execute(
            "SELECT COUNT(*) c FROM packages WHERE last_seen_at IS NOT NULL").fetchone()["c"]
        self.assertEqual(rows, 6 + 12)

    def test_downloads_sync_only_stale(self):
        self.conn.execute("UPDATE packages SET downloads_at=NULL")
        self.conn.commit()
        kb.fetch_downloads_bulk = lambda names: {n: 42 for n in names}
        kb.fetch_downloads_single = lambda name: {name: 43}
        detail = kb.sync_downloads(self.conn, self.cfg)
        self.assertIn("updated=6", detail)
        row = self.conn.execute("SELECT downloads_month FROM packages WHERE name='pi-old-good'").fetchone()
        self.assertEqual(row["downloads_month"], 42)
        # 第二次运行没有过期数据，不应再请求
        kb.fetch_downloads_bulk = lambda names: (_ for _ in ()).throw(AssertionError("不应请求"))
        self.assertEqual(kb.sync_downloads(self.conn, self.cfg), "nothing to do")


if __name__ == "__main__":
    unittest.main()
