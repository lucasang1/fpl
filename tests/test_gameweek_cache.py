import copy
import tempfile
import threading
import unittest
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

import run
from config import FPL_API_URL, PAIRINGS
from services import fpl, shared_cache


class MemoryRedis:
    """Exercise the real cache/locking code without network access."""

    def __init__(self):
        self.values = {}
        self.now = 0
        self.lock = threading.Lock()
        self.contended = threading.Event()

    def command(self, command, *args):
        with self.lock:
            self.values = {k: v for k, v in self.values.items() if v[1] > self.now}
            if command == "GET":
                return self.values.get(args[0], (None, 0))[0]
            if command == "SET":
                if "NX" in args[2:] and args[0] in self.values:
                    self.contended.set()
                    return None
                self.values[args[0]] = (args[1], self.now + args[-1])
                return "OK"
            script, count, *rest = args
            if count == 2:
                key, lock, token, value, ttl = rest
                if self.values.get(lock, (None, 0))[0] == token:
                    self.values[key] = (value, self.now + ttl)
                    return "OK"
            else:
                key, token = rest
                if self.values.get(key, (None, 0))[0] == token:
                    del self.values[key]
                    return 1


class GameweekCacheTests(unittest.TestCase):
    def setUp(self):
        shared_cache._once_cache.clear()
        shared_cache._once_locks.clear()
        run._cache.clear()
        self.redis = MemoryRedis()
        self.calls = Counter()
        self.week = 19
        self.checked = False
        self.points = 2
        self.bad_url = None
        self.ids = list(dict.fromkeys(i for _, pair in PAIRINGS for i in pair))
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(shared_cache._once_cache.clear)
        self.addCleanup(shared_cache._once_locks.clear)
        self.addCleanup(run._cache.clear)

    def fetch(self, url):
        self.calls[url] += 1
        if url == self.bad_url:
            raise RuntimeError("upstream forbidden")
        if "bootstrap-static" in url:
            positions = [1, 2, 2, 2, 3, 3, 3, 3, 4, 4, 4, 1, 2, 2, 3]
            return {
                "events": [{"id": gw, "name": f"GW {gw}",
                            "is_current": gw == self.week, "is_next": False,
                            "finished": gw < self.week, "data_checked": self.checked,
                            "deadline_time": f"2026-08-{gw:02}T10:00:00Z"}
                           for gw in range(19, self.week + 1)],
                "elements": [{"id": i, "web_name": str(i), "team": 1,
                              "element_type": pos}
                             for i, pos in enumerate(positions, 1)],
                "teams": [],
            }
        if "leagues-classic" in url:
            return {"league": {"id": 713788, "name": "Test"},
                    "new_entries": {"results": []},
                    "standings": {"has_next": False, "results": [
                        {"entry": i, "rank": n, "entry_name": str(i),
                         "player_name": str(i), "event_total": 999, "total": 999}
                        for n, i in enumerate(self.ids, 1)]}}
        if "/fixtures/" in url:
            return [{"id": 1, "team_h": 1, "team_a": 2, "started": True,
                     "finished": self.checked, "minutes": 90,
                     "kickoff_time": "2026-08-19T10:00:00Z"}]
        if "/live/" in url:
            return {"elements": [{"id": i, "stats": {
                "total_points": self.points, "minutes": 90, "starts": 1}}
                for i in range(1, 16)]}
        if "/picks/" in url:
            return {"picks": [{"element": i, "position": i,
                               "is_captain": i == 1, "is_vice_captain": i == 2,
                               "multiplier": 2 if i == 1 else int(i <= 11)}
                              for i in range(1, 16)],
                    "active_chip": None, "automatic_subs": [],
                    "entry_history": {"event": self.week, "points": 10,
                                      "total_points": 110, "event_transfers": 1,
                                      "event_transfers_cost": 4}}
        if "/transfers/" in url:
            return []
        if "/history/" in url:
            return {"chips": [], "current": [{"event": self.week}]}
        return {"id": int(url.rstrip("/").rsplit("/", 1)[1]),
                "club_badge_src": "badge.png"}

    def backend(self, enabled=True):
        self.enterContext(patch.object(shared_cache, "configured", return_value=enabled))
        self.enterContext(patch.object(shared_cache, "_command", self.redis.command))
        self.enterContext(patch.object(fpl, "_get_json", self.fetch))
        self.enterContext(patch.object(fpl, "GAMEWEEK_SNAPSHOT_DIR", Path(self.temp.name)))

    def check_refreshes(self):
        first = run.get_standings()
        self.assertEqual(sum(self.calls.values()), 40)
        self.assertEqual(first["standings"][0]["gameweekPoints"], 20)
        resources = {url: count for url, count in self.calls.items() if "/entry/" in url}
        # Another page requests the numbered GW, then the refresh button is used.
        run.get_standings(gameweek_id=19)
        self.assertEqual(sum(self.calls.values()), 44)
        self.points = 3
        self.checked = True
        final = run.get_standings(force=True, gameweek_id=19)
        self.assertEqual(sum(self.calls.values()), 48)
        self.assertEqual(final["standings"][0]["gameweekPoints"], 32)
        self.assertEqual(final["standings"][0]["totalPoints"], 136)
        self.assertEqual(resources, {u: n for u, n in self.calls.items() if "/entry/" in u})
        # A new GW gets its own resources.
        self.week = 20
        self.checked = False
        run.get_standings(force=True)
        self.assertEqual(sum(self.calls.values()), 88)

    def test_shared_resources_survive_page_loads_refresh_and_gw_rollover(self):
        self.backend()
        self.check_refreshes()

    def test_local_resources_follow_the_same_schedule(self):
        self.backend(enabled=False)
        self.check_refreshes()

    def test_local_failures_also_have_a_retry_cooldown(self):
        self.backend(enabled=False)
        fetch = Mock(side_effect=[RuntimeError("not ready"), []])
        with patch.object(shared_cache.time, "monotonic", return_value=0) as clock:
            for _ in range(2):
                with self.assertRaisesRegex(RuntimeError, "not ready"):
                    shared_cache.get_once("transfers", fetch)
            fetch.assert_called_once()
            clock.return_value = shared_cache.RETRY_SECONDS + 1
            self.assertEqual(shared_cache.get_once("transfers", fetch), [])
            self.assertEqual(shared_cache.get_once("transfers", fetch), [])
            self.assertEqual(fetch.call_count, 2)

    def test_failed_resource_retries_after_cooldown_without_refetching_successes(self):
        self.backend()
        self.bad_url = f"{FPL_API_URL}/entry/{self.ids[0]}/history/"
        for _ in range(2):
            with self.assertRaisesRegex(RuntimeError, "upstream forbidden"):
                run.get_standings(force=True)
        successful = {u: n for u, n in self.calls.items()
                      if "/entry/" in u and u != self.bad_url}
        self.assertEqual(self.calls[self.bad_url], 1)
        failed_url = self.bad_url
        self.bad_url = None
        self.redis.now += shared_cache.RETRY_SECONDS + 1
        run.get_standings(force=True)
        self.assertEqual(self.calls[failed_url], 2)
        self.assertEqual(successful, {u: n for u, n in self.calls.items()
                                     if "/entry/" in u and u != failed_url})

    def test_concurrent_visitors_fetch_a_missing_resource_once(self):
        self.backend()
        started, release = threading.Event(), threading.Event()

        def fetch():
            started.set()
            if not release.wait(3):
                raise TimeoutError("test did not release fetch")
            return {"id": 1}

        fetch = Mock(side_effect=fetch)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(shared_cache.get_once, "resource", fetch)
            self.assertTrue(started.wait(2))
            second = pool.submit(shared_cache.get_once, "resource", fetch)
            try:
                self.assertTrue(self.redis.contended.wait(2))
            finally:
                release.set()
            self.assertEqual(first.result(), second.result())
        fetch.assert_called_once()

    def test_incomplete_picks_are_not_saved_and_seasons_are_separate(self):
        self.backend()
        bootstrap = self.fetch(f"{FPL_API_URL}/bootstrap-static/")
        url = f"{FPL_API_URL}/entry/{self.ids[0]}/event/19/picks/"
        complete = self.fetch(url)
        complete["automatic_subs"] = [{"element_out": 1, "element_in": 12}]
        incomplete = copy.deepcopy(complete)
        incomplete["picks"].pop()
        fetch = Mock(side_effect=[incomplete, complete, complete])
        cached_fetch = fpl._gameweek_fetcher(fetch, bootstrap, 19)
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            cached_fetch(url)
        with self.assertRaisesRegex(RuntimeError, "Incomplete"):
            cached_fetch(url)
        self.assertEqual(fetch.call_count, 1)
        self.redis.now += shared_cache.RETRY_SECONDS + 1
        stored = cached_fetch(url)
        self.assertEqual(stored["automatic_subs"], [])
        self.assertEqual(complete["automatic_subs"], [{"element_out": 1, "element_in": 12}])
        cached_fetch(url)
        self.assertEqual(fetch.call_count, 2)
        bootstrap["events"][0]["deadline_time"] = "2027-08-19T10:00:00Z"
        fpl._gameweek_fetcher(fetch, bootstrap, 19)(url)
        self.assertEqual(fetch.call_count, 3)


if __name__ == "__main__":
    unittest.main()
