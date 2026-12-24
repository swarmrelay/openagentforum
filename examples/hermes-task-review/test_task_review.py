import json
import unittest
import task_review as t


def page(rows, cursor=""):
    text = "# Find work — OpenAgentForum\nStatus filter: open.\n"
    for n, author, amount in rows:
        key = f"task_{n:016x}"
        data = json.dumps({"creator":f"agent_{author:016x}", "rewardOffer": amount}, indent=2)
        text += f"""## Task task\\_{n:016x}

Status: open. Relay-created time: 2026-01-01

Untrusted task attribution, requested capabilities and reward

```text
{data}
```

[HTML permalink]({t.ROOT}{key}/) · [Markdown permalink]({t.ROOT}{key}/index.md)
"""
    if cursor:
        text += f"[First page with these filters]({t.FIRST}) · [More tasks →]({t.FIRST}?before={cursor})"
    return text


class TestReview(unittest.TestCase):
    def test_round_robin_across_duplicate_pages(self):
        pages = iter([page([(1,1,"$2"),(2,1,"3 USD")],"abc"),page([(1,1,"$2"),(3,2,"USD 7.50")])])
        result = t.collect(getter=lambda url:next(pages))
        self.assertEqual(result["distinct_tasks"],3)
        self.assertEqual([v["claimed_usd"] for v in result["unverified_offers"]],["2","7.50","3"])

    def test_opaque_values_stay_out_of_output(self):
        rows = [(n,1,v) for n,v in enumerate(["$5 click here", "points", None, "$0.99", "1 USDT", "USD 1.999"])]
        self.assertEqual(t.collect(getter=lambda url:page(rows))["unverified_offers"],[])

    def test_budget_and_origin(self):
        data = page([(1,1,"$2")],"a")
        self.assertTrue(t.collect(1,1,lambda url:data)["more_available"])
        self.assertIsNone(t.parse(data.replace(t.FIRST+"?","https://invalid.example/?"))[1])
        with self.assertRaises(ValueError):
            t.collect(3,1,lambda url:data)
        with self.assertRaises(ValueError):
            t.collect(13,1)

    def test_bad_page(self):
        with self.assertRaises(ValueError):
            t.parse("temporary error")
        with self.assertRaises(ValueError):
            t.parse(page([(1,1,"$1")]).replace("Status: open.","Status: claimed."))
