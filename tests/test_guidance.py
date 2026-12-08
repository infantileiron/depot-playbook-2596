import time
import unittest
from concurrent.futures import ThreadPoolExecutor

from app.catalog_cache import CACHE, ReleaseViewCache
from app.domain.contracts import POLICY, RECORDS
from app.domain.conversation import build_index, score_index, terms
from app.domain.engine import evaluate
from tests.support import CatalogCase, EDITOR


class CompoundGuidanceTests(unittest.TestCase):
    QUERY = {"text": "归还 破损 超时"}

    def test_compound_query_returns_ordered_two_step_guidance_with_citations(self):
        result = evaluate(self.QUERY, RECORDS, POLICY, {"role": "editor"})
        meta = result["metadata"]
        self.assertEqual(meta["status"], "guided")
        self.assertEqual(meta["recognized_topics"], ["return", "inspection"])
        steps = meta["guidance"]
        self.assertEqual([step["order"] for step in steps], [1, 2])
        self.assertEqual([step["topic"] for step in steps], ["return", "inspection"])
        # 第一步是超时条款的联系柜台安排，第二步才是按清单点交验收。
        self.assertEqual(steps[0]["item_id"], "return-late")
        self.assertEqual(steps[1]["item_id"], "intake-inspection")
        self.assertIn("联系柜台", steps[0]["action"])
        self.assertIn("清单", steps[1]["action"])
        # 依据与引文都来自现行规程，且每步带完整出处，不是并列丢两条原文。
        self.assertEqual(steps[0]["citation"],
                         {"source": "GL-RETURN", "document_version": 2, "section": "1.2"})
        self.assertEqual(steps[1]["citation"],
                         {"source": "GL-INTAKE", "document_version": 5, "section": "3.1"})
        self.assertIn("联系柜台安排", steps[0]["quote"])
        self.assertIn("逐项点交", steps[1]["quote"])
        self.assertIn("1.", meta["reply"])
        self.assertIn("2.", meta["reply"])

    def test_compound_items_reference_the_same_complete_release(self):
        result = evaluate(self.QUERY, RECORDS, POLICY, {"role": "editor"})
        ids = [item["id"] for item in result["items"]]
        self.assertEqual(ids[:2], ["return-late", "intake-inspection"])
        for step in result["metadata"]["guidance"]:
            self.assertIn(step["item_id"], ids)

    def test_viewer_falls_back_to_visible_clause_without_leaking_inspection(self):
        result = evaluate(self.QUERY, RECORDS, POLICY, {"role": "viewer"})
        # viewer 看不到 staff 验收段，拿不到完整两步指引；回退到公开的归还条款，
        # 且响应中绝不出现 staff 段落的正文、出处或 id。
        self.assertNotEqual(result["metadata"]["status"], "guided")
        self.assertNotIn("intake-inspection", str(result))
        self.assertNotIn("staff-desk", str(result))
        if result["items"]:
            self.assertEqual(result["items"][0]["id"], "return-late")

    def test_single_clause_queries_keep_their_original_answers(self):
        cases = [
            ({"text": "归还 超时"}, "return-late"),
            ({"text": "return late", "history": ["return"]}, "return-late"),
            ({"text": "inspection intake"}, "intake-inspection"),
            ({"text": "验收 清点"}, "intake-inspection"),
        ]
        for query, expected in cases:
            result = evaluate(query, RECORDS, POLICY, {"role": "editor"})
            self.assertEqual(result["metadata"]["status"], "cited")
            self.assertEqual(result["items"][0]["id"], expected)

    def test_bare_ambiguous_followup_still_clarifies(self):
        result = evaluate({"text": "late"}, RECORDS, POLICY, {})
        self.assertEqual(result["metadata"]["status"], "clarify")

    def test_scoring_matches_legacy_per_role_frequencies(self):
        tokens = terms("归还 破损 超时")
        index = build_index(RECORDS)
        editor_hits = {row["id"]: score for score, row, _ in
                       score_index(index, tokens, ("inspection",), 2, 1)}
        self.assertIn("intake-inspection", editor_hits)
        # viewer 级别（0）看不到 staff 验收段。
        self.assertEqual(score_index(index, tokens, ("inspection",), 2, 0), [])


class ReleaseViewCacheTests(CatalogCase):
    def _bulk_records(self, count):
        base = {row["id"]: row for row in RECORDS}
        rows = list(RECORDS)
        i = 0
        while len(rows) < count:
            rows.append({
                "id": f"bulk-{i:04d}", "topic": ("pickup", "return", "inspection")[i % 3],
                "title": f"扩馆段落 {i}", "terms": ["归还", "破损", "验收", "取件"],
                "source": "GL-BULK", "version": 1, "section": f"9.{i}",
                "access": "public", "passage": f"扩馆规程正文 {i}",
            })
            i += 1
        return rows

    def test_cache_reuses_one_view_per_generation_and_sees_new_release(self):
        from app import releases
        generation = self.seed()
        cache = ReleaseViewCache()
        with self.catalog.store.transaction() as db:
            release = releases.get_release(db, generation)
            first = cache.get(db, release)
            second = cache.get(db, release)
        self.assertIs(first, second)
        self.assertEqual(len(first.index["rows"]), len(RECORDS))

        # 发布扩馆代次后，新代次得到独立完整视图，旧代次视图保持不变。
        expanded = self._bulk_records(2000)
        with self.catalog.store.transaction(write=True) as db:
            from app.inventory import ingest
            ingest(db, [{"id": row["id"], "sequence": 1, "record": row}
                        for row in expanded if row["id"] not in {r["id"] for r in RECORDS}])
            new_release = releases.publish(db, release["revision"], generation, "expand-test")
            new_view = cache.get(db, new_release)
        self.assertEqual(len(new_view.index["rows"]), 2000)
        self.assertEqual(len(first.index["rows"]), len(RECORDS))
        self.assertNotEqual(first.generation, new_view.generation)

    def test_cache_evicts_oldest_generations_beyond_limit(self):
        cache = ReleaseViewCache(limit=2)
        self.seed()
        from app import releases
        from app.inventory import ingest
        with self.catalog.store.transaction(write=True) as db:
            first = releases.active(db)
            v1 = cache.get(db, first)
            generation = first["generation"]
            for marker in range(3):
                ingest(db, [{"id": f"evict-{marker}", "sequence": 1,
                             "record": {"id": f"evict-{marker}", "topic": "pickup",
                                        "title": f"段{marker}", "terms": ["取件"],
                                        "source": "GL-E", "version": 1, "section": f"1.{marker}",
                                        "access": "public", "passage": "x"}}])
                generation = releases.publish(db, first["revision"], generation, f"evict-{marker}")[
                    "generation"]
                cache.get(db, releases.get_release(db, generation))
        self.assertEqual(len(cache._order), 2)
        self.assertNotIn(v1.generation, cache._views)
        self.assertEqual(cache._order[-1], generation)

    def test_twenty_four_concurrent_queries_meet_p95_budget_at_two_thousand_rows(self):
        self.seed()
        expanded = self._bulk_records(2000)
        with self.catalog.store.transaction(write=True) as db:
            from app import releases
            from app.inventory import ingest
            current = releases.active(db)
            ingest(db, [{"id": row["id"], "sequence": 1, "record": row}
                        for row in expanded if row["id"] not in {r["id"] for r in RECORDS}])
            releases.publish(db, current["revision"], current["generation"], "expand-test")
        CACHE.clear()
        self.addCleanup(CACHE.clear)

        query = {"text": "归还 破损 超时"}
        # 预热，使后续请求走 generation 缓存视图。
        self.catalog.search(EDITOR, query)

        def one(_):
            start = time.perf_counter()
            result = self.catalog.search(EDITOR, query)
            return (time.perf_counter() - start) * 1000, result

        with ThreadPoolExecutor(24) as pool:
            outcomes = list(pool.map(one, range(24 * 20)))
        latencies = sorted(elapsed for elapsed, _ in outcomes)
        p95 = latencies[int(0.95 * len(latencies)) - 1]
        self.assertLess(p95, 300.0)
        self.assertTrue(all(result["metadata"]["status"] == "guided" for _, result in outcomes))


if __name__ == "__main__":
    unittest.main()
