"""Check complete search ownership and safe history handover."""

import ast
import unittest
from collections import Counter
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

from search_assignment import SEARCH_TRANSFERS, assigned_search_urls, restore_moved_search_history


HERE = Path(__file__).parent


class SearchAssignmentTests(unittest.TestCase):
    def test_48_existing_links_keep_positions_and_two_popularity_searches_are_appended(self):
        original = []
        assigned = []
        for bot in (1, 2, 3):
            scanner = HERE / f"scanner_amazon_sa_bot{bot}.py"
            tree = ast.parse(scanner.read_text(encoding="utf-8"))
            urls = next(
                ast.literal_eval(node.value)
                for node in tree.body
                if isinstance(node, ast.Assign)
                and isinstance(node.value, ast.List)
                and any(getattr(target, "id", None) == "SEARCH_URLS" for target in node.targets)
            )
            expected_id = f"fast-test-bot{bot}"
            original.extend(urls)
            assigned.append(assigned_search_urls(expected_id, urls))

        existing = [assigned[0], assigned[1][:-1], assigned[2][:-1]]
        self.assertEqual(Counter(original), Counter(url for group in existing for url in group))
        self.assertEqual(len({url for group in assigned for url in group}), 50)
        deals, beauty = [parse_qs(urlsplit(group[-1]).query) for group in assigned[1:]]
        for query in (deals, beauty):
            self.assertEqual(query["s"], ["exact-aware-popularity-rank"])
            self.assertNotIn("k", query)
        self.assertEqual(deals["i"], ["merchant-items"])
        self.assertEqual(deals["me"], ["A2XPWB6MYN7ZDK"])
        self.assertEqual(deals["rh"], ["p_n_deal_type:26902956031,p_36:3100-15000"])
        self.assertEqual(beauty["i"], ["beauty"])
        self.assertIn("n:12462991031", beauty["rh"][0].split(","))
        self.assertIn("p_6:A2XPWB6MYN7ZDK", beauty["rh"][0].split(","))
        self.assertEqual(len(set(original)), 48)
        self.assertEqual([len(group) for group in assigned], [22, 11, 17])
        for source, destination, url, _ in SEARCH_TRANSFERS:
            self.assertNotIn(url, assigned[int(source[-1]) - 1])
            self.assertEqual(url, existing[int(destination[-1]) - 1][-1])

    def test_moved_search_keeps_existing_destination_history_and_restores_missing_records(self):
        source, destination, url, estimate = SEARCH_TRANSFERS[0]
        appearance = {"search_url": url, "page": 2, "seen_at": "2026-12-03T00:00:00"}
        other = {"search_url": "other", "page": 1, "seen_at": "2026-12-04T00:00:00"}
        prior = {
            "scan_state": {url: {"total_pages": 200}},
            "products": {
                "shared": {"last_seen": "2026-12-03T00:00:00", "current_price": 99,
                           "last_alert_signature": "known", "appearances": [appearance]},
                "found": {"search_url": url, "current_price": 36},
                "unrelated": {"search_url": "other", "current_price": 12},
            },
        }
        snapshot = deepcopy(prior)
        load = Mock(return_value=prior)
        state = {"products": {
            "shared": {"last_seen": "2026-12-04T00:00:00", "current_price": 55, "appearances": [other]},
        }}
        restore_moved_search_history(destination, state, load)
        restore_moved_search_history(destination, state, load)

        load.assert_called_once_with(source)
        self.assertEqual(prior, snapshot)
        self.assertEqual(state["scan_state"][url]["total_pages"], 200)
        self.assertEqual(state["search_duration_seconds"][url], estimate)
        self.assertEqual(set(state["products"]), {"shared", "found"})
        self.assertEqual(state["products"]["shared"]["current_price"], 55)
        self.assertEqual(state["products"]["shared"]["last_alert_signature"], "known")
        self.assertEqual(state["products"]["shared"]["appearances"], [appearance, other])


if __name__ == "__main__":
    unittest.main()
