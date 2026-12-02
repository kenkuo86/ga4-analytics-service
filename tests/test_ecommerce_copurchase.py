from datetime import date
import unittest

import duckdb
import sqlglot

from capability_registry import capability_registry
from semantic_catalog import semantic_catalog


class EcommerceCopurchaseTests(unittest.TestCase):
    def setUp(self):
        self.db = duckdb.connect()
        self.addCleanup(self.db.close)
        self.db.execute("""
            CREATE TABLE mar_ga_events (
                event_date DATE,
                event_name VARCHAR,
                transaction_id VARCHAR,
                items STRUCT(item_id VARCHAR, item_name VARCHAR, quantity INTEGER)[]
            )
        """)

    def add_event(self, order_id, item_ids, *, event_date="2026-11-23", event="purchase"):
        items = [
            {"item_id": sku, "item_name": name, "quantity": amount}
            for sku, name, amount in item_ids
        ]
        self.db.execute(
            "INSERT INTO mar_ga_events VALUES (?, ?, ?, ?)",
            [event_date, event, order_id, items],
        )

    def query(self, metric_id):
        sql, _ = semantic_catalog.compile_sql(
            "ecommerce", metric_id, "fixture-project", "ga4_mar", 1
        )
        local_sql = sqlglot.transpile(
            sql.replace("`fixture-project.ga4_mar.mar_ga_events`", "mar_ga_events"),
            read="bigquery",
            write="duckdb",
        )[0]
        row = self.db.execute(
            local_sql,
            {"start_date": date(2026, 11, 1), "end_date": date(2026, 11, 30)},
        ).fetchone()
        return dict(zip((column[0] for column in self.db.description), row))

    def test_multi_item_order_and_ranked_pairs(self):
        item_a = ("A", "床墊", 1)
        item_b = ("B", "床包", 1)
        item_c = ("C", "被套", 1)
        self.add_event("multi", [item_a, item_b])
        self.add_event(" multi ", [item_b, item_a, item_a])
        self.add_event("three", [item_a, item_b, item_c])
        self.add_event("single", [("A", "床墊", 2)])
        self.add_event("missing-item", [item_a, (None, "未知", 1)])
        self.add_event("empty-items", [])
        self.add_event("conflict", [item_a, item_b])
        self.add_event("conflict", [item_a])
        self.add_event(None, [item_a, item_b])
        self.add_event(" ", [item_a, item_b])
        self.add_event("outside", [item_a, item_b], event_date="2026-12-01")
        self.add_event("cart", [item_a, item_b], event="add_to_cart")

        self.assertEqual(
            self.query("multi_item_order_rate"),
            {
                "identified_order_count": 6,
                "events_missing_order_id": 2,
                "eligible_order_count": 3,
                "multi_item_order_count": 2,
                "multi_item_order_rate": 2 / 3,
            },
        )
        self.assertEqual(
            self.query("item_pair_order_count")["item_pairs"],
            [
                {
                    "item_a_id": "A",
                    "item_a_name": "床墊",
                    "item_b_id": "B",
                    "item_b_name": "床包",
                    "order_count": 2,
                },
                {
                    "item_a_id": "A",
                    "item_a_name": "床墊",
                    "item_b_id": "C",
                    "item_b_name": "被套",
                    "order_count": 1,
                },
                {
                    "item_a_id": "B",
                    "item_a_name": "床包",
                    "item_b_id": "C",
                    "item_b_name": "被套",
                    "order_count": 1,
                },
            ],
        )

    def test_empty_period(self):
        rate = self.query("multi_item_order_rate")
        self.assertEqual(rate["eligible_order_count"], 0)
        self.assertEqual(rate["multi_item_order_count"], 0)
        self.assertIsNone(rate["multi_item_order_rate"])
        self.assertEqual(self.query("item_pair_order_count"), {"item_pairs": []})

    def test_capability_and_period_boundary(self):
        today = date(2026, 11, 24)
        result = capability_registry.resolve(
            "近 30 天多商品訂單率與共購商品組合排行", today=today
        )
        self.assertEqual(result["resolution"], "supported")
        supported_ids = {metric["metric_id"] for metric in result["metric_candidates"]}
        self.assertTrue({"multi_item_order_rate", "item_pair_order_count"} <= supported_ids)
        self.assertEqual(
            capability_registry.resolve("近三個月的共購組合", today=today)["reason_code"],
            "date_range_too_large",
        )
        self.assertEqual(
            capability_registry.resolve("近 30 天的加購率與加購品", today=today)["reason_code"],
            "addon_role_unavailable",
        )
        self.assertEqual(
            capability_registry.resolve("近 30 天的共購組合與門市庫存", today=today)[
                "reason_code"
            ],
            "unresolved_mixed_request",
        )
        self.assertEqual(
            semantic_catalog.search("共購組合", profile="ecommerce")["metrics"][0][
                "metric_id"
            ],
            "item_pair_order_count",
        )
        self.assertEqual(
            semantic_catalog.search("共購組合", profile="non_ecommerce")["metrics"], []
        )

    def test_mixed_copurchase_requests_keep_unresolved_intents(self):
        today = date(2026, 11, 24)
        for request in (
            "近 30 天熊棉共購組合跟門市庫存",
            "共購組合、門市庫存",
            "共購組合和供應商進貨成本",
            "門市庫存和共購組合",
            "查「共購組合」跟門市庫存",
            "看熊棉共購組合搭配門市庫存",
            "共購組合與 GA4 流量摘要",
            "使用門市庫存估算共購組合",
            "根據供應商進貨成本列出近 30 天的共購排行",
            "給我熊棉近 30 天按裝置分類的共購組合",
            "Show co-purchase item pairs by device for Bear Cotton",
        ):
            with self.subTest(request=request):
                result = capability_registry.resolve(request, today=today)
                self.assertEqual(result["reason_code"], "unresolved_mixed_request")
                self.assertEqual(result["next_action"]["type"], "ask_user")

    def test_explicit_copurchase_requests_and_addon_exclusion(self):
        today = date(2026, 11, 24)
        for request in (
            "近 30 天多商品訂單率和共購組合",
            "近 30 天多商品訂單率以及共購組合",
            "近 30 天共購組合，客戶：「熊棉」",
            "「熊棉」的共購組合和「熊棉」的多商品訂單率",
            "請查「熊棉」在 2026-08-27 到 2026-11-24 之間的共購組合",
            "請查「熊棉」的共購組合，日期：2026-11-23",
            "近 30 天「熊棉」共購組合，並列出每組同單次數",
            'Show co-purchase item pairs for customer "Barn and Mill" in the last 30 days',
            "「熊棉」近 30 天的共購組合有哪些？",
            "「熊棉」近 30 天的多商品訂單率是多少？",
            'What were the co-purchase item pairs for customer "Bear Cotton" in the last 30 days?',
            'What was the multi-item order rate for customer "Bear Cotton" in the last 30 days?',
            "不要查加購率，近 30 天只看「熊棉」共購組合",
            "查「熊棉」在 2026-11-23 的多商品訂單率與共購商品組合。"
            "請列出可分析訂單數、多商品訂單數，以及每組商品的同單次數。",
        ):
            with self.subTest(request=request):
                result = capability_registry.resolve(request, today=today)
                self.assertEqual(result["resolution"], "supported")
                self.assertEqual(result["next_action"]["tool"], "search_ga4_metrics")

    def test_copurchase_requires_a_supported_shape_for_every_clause(self):
        today = date(2026, 11, 24)
        for metric in ("共購組合", "多商品訂單率"):
            for qualifier in (
                "按商品類別", "依折扣碼分組", "排除退貨後", "限會員訂單",
                "只計滿千的訂單", "分別統計每種付款方式", "來源等於 Direct",
            ):
                for request in (
                    f"近 30 天{qualifier}的{metric}",
                    f"查「熊棉」近 30 天的{metric}，{qualifier}",
                    f"近 30 天{qualifier}查「熊棉」的{metric}",
                ):
                    with self.subTest(request=request):
                        result = capability_registry.resolve(request, today=today)
                        self.assertEqual(result["reason_code"], "unresolved_mixed_request")
                        self.assertEqual(result["next_action"]["type"], "ask_user")
        for request in (
            "co-purchase item pairs for paid orders",
            "exclude returned orders before calculating the multi-item order rate",
            "co-purchase item pairs, by category",
            'show co-purchase item pairs for "Bear Cotton" excluding returned orders',
            "熊棉近 30 天的共購組合",
            "查「店家」的共購組合和「門市庫存」",
            'Show co-purchase item pairs and "inventory"',
            '查「店家」的共購組合，for "paid orders"',
            "「客戶乙」的共購組合和「客戶甲」的多商品訂單率",
            "查「客戶乙」的共購組合，客戶：「客戶甲」",
        ):
            with self.subTest(request=request):
                result = capability_registry.resolve(request, today=today)
                self.assertEqual(result["reason_code"], "unresolved_mixed_request")
                self.assertEqual(result["next_action"]["type"], "ask_user")

    def test_copurchase_metric_discovery_ignores_quoted_customer_text(self):
        result = capability_registry.resolve(
            "查「共購家居」2026-11-23 的多商品訂單率",
            today=date(2026, 11, 24),
        )
        self.assertEqual(result["resolution"], "supported")
        self.assertEqual(
            [metric["metric_id"] for metric in result["metric_candidates"]],
            ["multi_item_order_rate"],
        )
