import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from rbxhelper.api import ApiError, AuthRequired  # noqa: E402
from rbxhelper.approx import (BASIS_FOLLOWER, BASIS_FOLLOWING, BASIS_MUTUAL, VERDICT_CONFIRMED,  # noqa: E402
                              VERDICT_NOT_FRIEND, VERDICT_UNVERIFIED, build_pool, friend_ids, verdict, walk_ids)


class FakeHttp:
    """Serves scripted pages keyed by (endpoint, cursor). An Exception value is raised instead."""

    def __init__(self, pages):
        self.pages = pages
        self.calls = []

    def request(self, method, url, *, params=None, ttl=0, auth=False, **kw):
        kind = url.rsplit("/", 1)[-1]
        cursor = (params or {}).get("cursor", "")
        self.calls.append((kind, cursor))
        page = self.pages[(kind, cursor)]
        if isinstance(page, Exception):
            raise page
        return page


class BuildPoolTests(unittest.TestCase):
    def test_mutual_first_then_one_way_each_sorted(self):
        pool = build_pool({5, 2, 9}, {2, 7, 5})
        self.assertEqual(pool, [(2, BASIS_MUTUAL), (5, BASIS_MUTUAL),
                                (7, BASIS_FOLLOWING),
                                (9, BASIS_FOLLOWER)])

    def test_empty_sets(self):
        self.assertEqual(build_pool(set(), set()), [])


class VerdictTests(unittest.TestCase):
    def test_target_in_visible_list_is_confirmed(self):
        self.assertEqual(verdict(frozenset({1, 42}), True, 42), VERDICT_CONFIRMED)

    def test_target_in_partial_list_is_still_confirmed(self):
        self.assertEqual(verdict(frozenset({42}), False, 42), VERDICT_CONFIRMED)

    def test_absent_from_complete_list_is_not_friend(self):
        self.assertEqual(verdict(frozenset({1}), True, 42), VERDICT_NOT_FRIEND)

    def test_absent_from_partial_list_is_unverified(self):
        self.assertEqual(verdict(frozenset({1}), False, 42), VERDICT_UNVERIFIED)

    def test_refused_list_is_unverified(self):
        self.assertEqual(verdict(None, False, 42), VERDICT_UNVERIFIED)


class WalkTests(unittest.TestCase):
    def test_walks_all_pages_keeping_ids(self):
        http = FakeHttp({
            ("followers", ""): {"data": [{"id": 1}], "nextPageCursor": "c1"},
            ("followers", "c1"): {"data": [{"id": 2}], "nextPageCursor": None},
        })
        w = walk_ids(http, 99, "followers")
        self.assertEqual(w.ids, frozenset({1, 2}))
        self.assertTrue(w.complete)
        self.assertFalse(w.refused)
        self.assertEqual(http.calls, [("followers", ""), ("followers", "c1")])

    def test_refusal_on_later_page_is_refused_with_no_ids(self):
        http = FakeHttp({
            ("followers", ""): {"data": [{"id": 1}], "nextPageCursor": "c1"},
            ("followers", "c1"): ApiError("refused", status=403),
        })
        w = walk_ids(http, 99, "followers")
        self.assertTrue(w.refused)
        self.assertEqual(w.ids, frozenset())

    def test_other_error_is_raised(self):
        http = FakeHttp({("followings", ""): ApiError("boom", status=500)})
        with self.assertRaises(ApiError):
            walk_ids(http, 99, "followings")

    def test_placeholder_ids_dropped(self):
        http = FakeHttp({("followers", ""): {"data": [{"id": -1}, {"id": 5}]}})
        self.assertEqual(walk_ids(http, 99, "followers").ids, frozenset({5}))

    def test_rejects_unknown_kind(self):
        with self.assertRaises(ValueError):
            walk_ids(FakeHttp({}), 99, "friends")


class FriendIdsTests(unittest.TestCase):
    def test_complete_friend_list(self):
        http = FakeHttp({("friends", ""): {"data": [{"id": 3}, {"id": 4}]}})
        self.assertEqual(friend_ids(http, 7), (frozenset({3, 4}), True))

    def test_refused_friend_list_is_none(self):
        http = FakeHttp({("friends", ""): ApiError("hidden", status=403)})
        self.assertEqual(friend_ids(http, 7), (None, False))

    def test_no_cookie_propagates_auth_required(self):
        http = FakeHttp({("friends", ""): AuthRequired("no cookie")})
        with self.assertRaises(AuthRequired):
            friend_ids(http, 7)


if __name__ == "__main__":
    unittest.main()
