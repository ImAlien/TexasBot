import json
from pathlib import Path
import tempfile
import subprocess
import sys
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from hand_history import seat_record, summarize
from play import PlayerClient, parse_command, render_statistics
from poker import PokerGame
from server import Dealer, make_server


NEW_FIELDS = {"session_number", "archive", "legacy_totals", "hand_start_stacks",
              "hand_started_at", "hand_events", "hand_history_complete"}


def old_save(game):
    return {key: value for key, value in json.loads(json.dumps(game.dump())).items() if key not in NEW_FIELDS}


class HistoryTests(unittest.TestCase):
    def test_full_hand_survives_rolling_log_limit(self):
        game = PokerGame()
        game.start()
        while game.actor is not None:
            legal = game.legal(game.actor)
            game.act(game.actor, "raise", legal["min_raise_to"]) if legal["can_raise"] else game.act(game.actor, "call")
        self.assertEqual(len(game.history), 80)
        record = game.archive[0]
        self.assertGreater(len(record["history"]), 80)
        self.assertIn("手开始", record["history"][0]["text"])
        self.assertEqual(record["starting_stacks"], [1000, 1000])
        self.assertEqual(sum(record["net"]), 0)
        restored = PokerGame.restore(json.loads(json.dumps(game.dump())))
        self.assertEqual(restored.archive, json.loads(json.dumps(game.archive)))
        self.assertEqual(len(restored.archive), 1)

    def test_archives_all_hands_and_new_matches(self):
        game = PokerGame()
        for _ in range(60):
            game.start()
            game.act(game.actor, "fold")
        self.assertEqual(len(game.archive), 60)
        first = json.dumps(game.archive[0])
        game = game.new_match()
        self.assertEqual(game.stacks, [1000, 1000])
        self.assertEqual(game.session_number, 2)
        game.start()
        game.act(game.actor, "fold")
        self.assertEqual(len(game.archive), 61)
        self.assertEqual(game.archive[-1]["id"], 61)
        self.assertEqual(json.dumps(game.archive[0]), first)
        summary = summarize(game.archive, [])
        self.assertEqual(summary["hands"], 61)
        self.assertEqual(summary["players"][0]["net"], -5)
        self.assertEqual(summary["players"][0]["wins"], 30)

    def test_vpip_pfr_exclude_blinds_and_count_once_per_hand(self):
        game = PokerGame()
        game.start()
        game.act(0, "raise", 30)
        game.act(1, "raise", 80)
        game.act(0, "raise", 180)
        game.act(1, "fold")
        game.start()
        game.act(1, "call")
        game.act(0, "check")
        game.act(0, "raise", 10)
        game.act(1, "fold")
        stats = summarize(game.archive, [])["players"]
        self.assertEqual(stats[0]["vpip"], 50)
        self.assertEqual(stats[0]["pfr"], 50)
        self.assertEqual(stats[1]["vpip"], 100)
        self.assertEqual(stats[1]["pfr"], 50)
        self.assertEqual(stats[0]["postflop_bets_raises"], 1)
        self.assertEqual(stats[0]["net"], 90)
        self.assertEqual(stats[0]["bb_per_100"], 450)

    def test_all_in_refund_and_tie_accounting(self):
        game = PokerGame()
        game.stacks = [300, 1700]
        game.start()
        game.act(0, "raise", 20)
        game.act(1, "allin")
        game.act(0, "call")
        record = game.archive[0]
        self.assertEqual(record["result"]["pot"], 600)
        self.assertEqual(abs(record["net"][0]), 300)
        self.assertEqual(record["starting_stacks"], [300, 1700])
        tied = PokerGame()
        tied.start()
        tied.act(0, "call")
        tied.board = "As Ks Qs Js Ts".split()
        tied.holes = [["2h", "3h"], ["4h", "5h"]]
        tied._showdown()
        stats = summarize(tied.archive, [])["players"][0]
        self.assertEqual((stats["wins"], stats["ties"], stats["net"]), (0, 1, 0))

    def test_archive_views_hide_folded_cards_and_are_independent(self):
        game = PokerGame()
        game.start()
        game.act(0, "fold")
        for viewer in (0, 1):
            record = seat_record(game.archive[0], viewer)
            self.assertEqual(record["cards"][1 - viewer], [])
            self.assertEqual(record["cards"][viewer], game.holes[viewer])
            record["cards"][viewer].clear()
            record["history"].clear()
            self.assertEqual(len(game.archive[0]["cards"][viewer]), 2)
            self.assertTrue(game.archive[0]["history"])
        game.start()
        self.assertEqual(len(game.archive), 1)
        self.assertNotIn("archive", game.view(1))
        self.assertNotIn("hand_events", game.view(1))

    def test_legacy_migration_preserves_totals_without_inventing_hands(self):
        game = PokerGame()
        for _ in range(24):
            game.start()
            game.act(game.actor, "fold")
        restored = PokerGame.restore(old_save(game))
        self.assertEqual(restored.archive[0]["hand_number"], 24)
        self.assertTrue(restored.archive[0]["recovered"])
        self.assertIsNone(restored.archive[0]["ended_at"])
        self.assertEqual(restored.archive[0]["net"], game.archive[-1]["net"])
        summary = summarize(restored.archive, restored.legacy_totals)
        self.assertEqual((summary["hands"], summary["missing_hands"], summary["complete_hands"]), (24, 23, 1))
        self.assertEqual(summary["players"][0]["net"], game.stacks[0] - 1000)
        self.assertEqual(summary["players"][0]["wins"], game.wins[0])
        again = PokerGame.restore(json.loads(json.dumps(restored.dump())))
        self.assertEqual(len(again.archive), 1)
        self.assertEqual(again.legacy_totals, restored.legacy_totals)

    def test_legacy_partial_hand_is_not_used_for_action_statistics(self):
        game = PokerGame()
        game.start()
        game.act(0, "call")
        data = old_save(game)
        data["history"] = data["history"][-1:]
        restored = PokerGame.restore(data)
        restored.act(1, "fold")
        stats = summarize(restored.archive, restored.legacy_totals)
        self.assertEqual(stats["hands"], 1)
        self.assertEqual(stats["complete_hands"], 0)
        self.assertIsNone(stats["players"][0]["vpip"])
        self.assertEqual(stats["players"][0]["net"], 10)

    def test_legacy_all_in_reconstructs_stack_changes(self):
        game = PokerGame()
        game.start()
        game.act(0, "raise", 25)
        game.act(1, "raise", 100)
        game.act(0, "raise", 240)
        game.act(1, "allin")
        game.act(0, "call")
        restored = PokerGame.restore(old_save(game))
        self.assertEqual(restored.archive[0]["starting_stacks"], [1000, 1000])
        self.assertEqual(restored.archive[0]["net"], game.archive[0]["net"])
        self.assertEqual(restored.legacy_totals, [])


class HistoryAPITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.server = make_server(0, self.temp.name)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.client = PlayerClient(self.server.server_port)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.temp.cleanup()

    def test_reset_persistence_pagination_export_and_isolation(self):
        for _ in range(25):
            with self.server.dealer.condition:
                game = self.server.dealer.game
                game.start()
                game.act(game.actor, "fold")
                self.server.dealer.save()
        before = self.client.state()
        data = self.client.statistics()
        self.assertEqual(data["summary"]["hands"], 25)
        self.assertEqual(len(data["hands"]), 20)
        self.assertEqual(len(self.client.statistics("hands", 2)["hands"]), 5)
        self.assertEqual(self.client.statistics("hand", 1)["hands"][0]["id"], 1)
        exported = self.client.request("/api/stats?export=1")
        self.assertEqual(len(exported["hands"]), 25)
        self.assertTrue(all(not r["cards"][1] for r in exported["hands"]))
        self.client.act("reset", before["revision"])
        self.assertEqual(self.client.statistics()["summary"]["hands"], 25)
        self.assertEqual(self.client.request("/api/stats?scope=session")["summary"]["hands"], 0)
        saved = json.loads((Path(self.temp.name) / "game.json").read_text(encoding="utf-8"))
        restored = PokerGame.restore(saved)
        self.assertEqual(len(restored.archive), 25)
        self.assertEqual(restored.session_number, 2)
        self.assertIn("累计 25 手", render_statistics(data))
        self.assertIn("存档 #1", render_statistics(self.client.statistics("hand", 1), "hand"))

    def test_auth_bad_queries_and_active_hand_absence(self):
        self.client.act("start", 0)
        self.assertEqual(self.client.statistics()["hands"], [])
        for path in ("/api/agent/stats", "/api/agent/stats?view=omniscient", "/api/stats?offset=-1", "/api/stats?limit=101", "/api/stats?hand=bad", "/api/stats?scope=secret", "/api/stats?view=bad", "/api/stats?session=0"):
            with self.assertRaises(HTTPError) as caught:
                urlopen(self.client.base + path)
            self.assertIn(caught.exception.code, (400, 401))
            caught.exception.close()
        self.client.act("fold", 1)
        request = Request(self.client.base + "/api/agent/stats?export=1",
                          headers={"Authorization": "Bearer " + self.server.dealer.token})
        with urlopen(request) as response:
            agent = json.load(response)
        self.assertEqual(agent["viewer"], 1)
        self.assertEqual(agent["hands"][0]["cards"][0], [])
        self.assertEqual(len(agent["hands"][0]["cards"][1]), 2)

    def test_omniscient_review_includes_folded_holes_but_never_active_hand(self):
        self.client.act("start", 0)
        self.assertEqual(self.client.request("/api/stats?view=omniscient&export=1")["hands"], [])
        self.client.act("fold", 1)
        with self.server.dealer.condition:
            expected = json.loads(json.dumps(self.server.dealer.game.holes))
        review = self.client.statistics("review", 1)
        self.assertEqual(review["view"], "omniscient")
        self.assertEqual(review["hands"][0]["cards"], expected)
        self.assertEqual(self.client.statistics("hand", 1)["hands"][0]["cards"][1], [])
        self.client.act("start", 2)
        self.assertEqual(len(self.client.statistics("review")["hands"]), 1)
        self.assertEqual(self.client.request("/api/stats?view=omniscient&hand=2")["hands"], [])
        with self.server.dealer.condition:
            bot_view = self.server.dealer.game.view(1)
        self.assertEqual(bot_view["players"][0]["cards"], [])
        for secret in ("archive", "deck", "burned", "holes"):
            self.assertNotIn(secret, bot_view)
            self.assertNotIn(secret, review["hands"][0])
        self.assertIn("上帝视角", render_statistics(review, "review"))

    def test_agent_review_command_selects_old_match_after_reset(self):
        self.client.act("start", 0)
        self.client.act("fold", 1)
        self.client.act("reset", 2)
        result = subprocess.run(
            [sys.executable, str(Path(__file__).with_name("agent.py")), "review", "--session", "1",
             "--port", str(self.server.server_port), "--runtime", self.temp.name],
            capture_output=True, text=True, encoding="utf-8", timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data["session"], 1)
        self.assertEqual(data["summary"]["hands"], 1)
        self.assertEqual(data["view"], "omniscient")
        self.assertTrue(all(len(cards) == 2 for cards in data["hands"][0]["cards"]))
        self.assertEqual(self.client.statistics("review")["hands"], [])

    def test_failed_save_rolls_back_hand_and_statistics(self):
        self.client.act("start", 0)
        with patch("server.os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(Exception):
                self.client.act("fold", 1)
        self.assertEqual(self.client.state()["street"], "preflop")
        self.assertEqual(self.client.statistics()["summary"]["hands"], 0)
        self.client.act("fold", 1)
        self.assertEqual(self.client.statistics()["summary"]["hands"], 1)

    def test_commands(self):
        for text, expected in (("统计", ("stats", None)), ("牌谱", ("hands", 1)),
                               ("hands 2", ("hands", 2)), ("复盘 3", ("hand", 3)),
                               ("全知", ("review", None)), ("review 2", ("review", 2))):
            self.assertEqual(parse_command(text), expected)
        for text in ("hand", "hand 0", "hands -1", "stats 3", "review 0"):
            with self.assertRaises(ValueError):
                parse_command(text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
