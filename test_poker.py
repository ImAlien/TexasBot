import json
from pathlib import Path
import random
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from poker import PokerGame, evaluate, evaluate_five
from server import make_server


class HandTests(unittest.TestCase):
    def test_all_nine_hand_categories(self):
        cases = [
            ("As Jd 9c 6h 3s", 0), ("As Ad 9c 6h 3s", 1),
            ("As Ad 9c 9h 3s", 2), ("As Ad Ac 6h 3s", 3),
            ("As 2d 3c 4h 5s", 4), ("As Js 9s 6s 3s", 5),
            ("As Ad Ac 6h 6s", 6), ("As Ad Ac Ah 3s", 7),
            ("As Ks Qs Js Ts", 8),
        ]
        for cards, category in cases:
            with self.subTest(cards=cards):
                self.assertEqual(evaluate_five(cards.split())[0], category)

    def test_wheel_loses_to_six_high(self):
        self.assertLess(evaluate_five("As 2d 3c 4h 5s".split()), evaluate_five("2s 3d 4c 5h 6s".split()))

    def test_kickers_and_two_pair(self):
        self.assertGreater(evaluate_five("As Ad Kc 6h 3s".split()), evaluate_five("Ah Ac Qc Jh Ts".split()))
        self.assertGreater(evaluate_five("As Ad 2c 2h Ks".split()), evaluate_five("Kh Kd Qc Qh As".split()))

    def test_best_five_and_board_plays(self):
        board = "As Ks Qs Js Ts".split()
        self.assertEqual(evaluate(board + ["2d", "3d"])["score"], evaluate(board + ["Ah", "Ad"])["score"])
        self.assertEqual(evaluate("As Ad Ac Kh Kd Kc 2s".split())["score"], (6, 14, 13))

    def test_duplicate_cards_rejected(self):
        with self.assertRaises(ValueError):
            evaluate("As As 2d 3d 4d".split())


class GameTests(unittest.TestCase):
    def setUp(self):
        self.game = PokerGame()
        self.game.start()

    def assert_chips(self, game):
        self.assertEqual(sum(game.stacks) + game.pot, 2000)
        self.assertTrue(all(s >= 0 for s in game.stacks))

    def test_blinds_and_hole_card_isolation(self):
        game = self.game
        self.assertEqual(game.stacks, [995, 990])
        self.assertEqual(game.actor, 0)
        self.assertEqual(game.pot, 15)
        for player in (0, 1):
            view = game.view(player)
            self.assertEqual(len(view["players"][player]["cards"]), 2)
            self.assertEqual(view["players"][1 - player]["cards"], [])
            for secret in ("deck", "burned", "holes"):
                self.assertNotIn(secret, view)

    def test_big_blind_option_and_postflop_order(self):
        game = self.game
        game.act(0, "call")
        self.assertEqual(game.street, "preflop")
        self.assertEqual(game.actor, 1)
        self.assertTrue(game.legal(1)["can_raise"])
        game.act(1, "check")
        self.assertEqual(game.street, "flop")
        self.assertEqual(game.actor, 1)
        self.assertEqual(len(game.board), 3)
        self.assertEqual(len(game.burned), 1)

    def test_checks_through_showdown(self):
        game = self.game
        game.act(0, "call")
        for _ in range(7):
            game.act(game.actor, "check")
        self.assertEqual(game.street, "complete")
        self.assertEqual(len(game.board), 5)
        self.assertEqual(len(game.burned), 3)
        self.assertEqual(len(game.view(0)["players"][1]["cards"]), 2)
        self.assert_chips(game)

    def test_fold_does_not_reveal_other_cards(self):
        game = self.game
        game.act(0, "fold")
        self.assertEqual(game.stacks, [995, 1005])
        self.assertEqual(game.view(0)["players"][1]["cards"], [])
        self.assertEqual(game.view(1)["players"][0]["cards"], [])
        game.start()
        self.assertEqual(game.button, 1)
        self.assertEqual(game.actor, 1)

    def test_invalid_actions_do_not_mutate(self):
        game = self.game
        before = json.dumps(game.dump())
        for player, action, amount in [(1, "call", None), (0, "check", None), (0, "raise", 19), (0, "raise", 1001), (0, "raise", True), (0, "raise", 20.5), (0, "unknown", None)]:
            with self.subTest(action=action, amount=amount):
                with self.assertRaises(ValueError):
                    game.act(player, action, amount)
                self.assertEqual(json.dumps(game.dump()), before)

    def test_full_raise_reopens_betting(self):
        game = self.game
        game.act(0, "raise", 30)
        self.assertEqual(game.legal(1)["min_raise_to"], 50)
        game.act(1, "raise", 70)
        self.assertTrue(game.legal(0)["can_raise"])
        self.assertEqual(game.legal(0)["min_raise_to"], 110)

    def test_unequal_all_in_refunds_uncalled_chips(self):
        game = PokerGame()
        game.stacks = [300, 1700]
        game.start()
        game.act(0, "raise", 20)
        game.act(1, "allin")
        self.assertFalse(game.legal(0)["can_raise"])
        game.act(0, "call")
        self.assertEqual(game.result["pot"], 600)
        self.assertGreaterEqual(game.stacks[1], 1400)
        self.assertEqual(len(game.board), 5)
        self.assert_chips(game)

    def test_short_all_in_and_minimum_raise(self):
        game = PokerGame()
        game.stacks = [1000, 1000]
        game.start()
        game.act(0, "raise", 600)
        game.act(1, "allin")
        self.assertFalse(game.legal(0)["can_raise"])
        self.assertEqual(game.legal(0)["call"], 400)
        game.act(0, "call")
        self.assertEqual(game.result["pot"], 2000)
        self.assert_chips(game)

    def test_short_blind_runout_and_call(self):
        for stacks in ([3, 1997], [1993, 7]):
            game = PokerGame()
            game.stacks = list(stacks)
            game.start()
            if game.actor is not None:
                self.assertEqual(game.legal(game.actor)["call"], 2)
                self.assertFalse(game.legal(game.actor)["can_raise"])
                game.act(game.actor, "call")
            self.assertEqual(game.street, "complete")
            self.assertEqual(game.result["pot"], min(stacks) * 2)
            self.assert_chips(game)

    def test_tie_splits_pot(self):
        game = self.game
        game.holes = [["2h", "3h"], ["4h", "5h"]]
        game.board = "As Ks Qs Js Ts".split()
        game.stacks = [900, 900]
        game.contributions = [100, 100]
        game._showdown()
        self.assertEqual(game.result["winners"], [0, 1])
        self.assertEqual(game.stacks, [1000, 1000])

    def test_saved_game_restores_legals(self):
        game = self.game
        game.act(0, "raise", 40)
        restored = PokerGame.restore(json.loads(json.dumps(game.dump())))
        self.assertEqual(restored.view(1), game.view(1))

    def test_random_games_preserve_chips_and_terminate(self):
        rng = random.Random(818)
        for _ in range(250):
            game = PokerGame()
            split = rng.randint(1, 1999)
            game.stacks = [split, 2000 - split]
            game.start()
            for _ in range(100):
                self.assert_chips(game)
                if game.actor is None:
                    break
                actor = game.actor
                legal = game.legal(actor)
                choices = ["check" if legal["can_check"] else "call", "fold"]
                if legal["can_raise"]:
                    choices += ["raise", "allin"]
                action = rng.choice(choices)
                amount = rng.randint(min(legal["min_raise_to"], legal["max_raise_to"]), legal["max_raise_to"]) if action == "raise" else None
                game.act(actor, action, amount)
                cards = game.deck + game.burned + game.board + game.holes[0] + game.holes[1]
                self.assertEqual(len(cards), 52)
                self.assertEqual(len(set(cards)), 52)
            self.assertEqual(game.street, "complete")
            self.assert_chips(game)


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.server = make_server(0, self.temp.name)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.token = (Path(self.temp.name) / "agent.token").read_text()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.temp.cleanup()

    def request(self, path, body=None, agent=False, extra_headers=None):
        headers = {"Content-Type": "application/json"}
        if agent:
            headers["Authorization"] = "Bearer " + self.token
        headers.update(extra_headers or {})
        req = Request(self.base + path, data=None if body is None else json.dumps(body).encode(), headers=headers)
        try:
            with urlopen(req, timeout=5) as response:
                return response.status, json.load(response)
        except HTTPError as error:
            return error.code, json.load(error)

    def test_auth_and_static_file_boundaries(self):
        self.assertEqual(self.request("/api/agent/state")[0], 401)
        self.assertEqual(self.request("/.runtime/game.json")[0], 404)
        self.assertEqual(self.request("/api/state", extra_headers={"Origin": "http://evil.example"})[0], 403)
        self.assertEqual(self.request("/api/state", extra_headers={"Host": "evil.example"})[0], 403)

    def test_full_api_hand_and_persistence(self):
        status, human = self.request("/api/start", {"revision": 0})
        self.assertEqual(status, 200)
        self.assertEqual(human["players"][1]["cards"], [])
        _, agent = self.request("/api/agent/state", agent=True)
        self.assertEqual(agent["players"][0]["cards"], [])
        self.assertEqual(len(agent["players"][1]["cards"]), 2)
        self.assertEqual(self.request("/api/action", {"revision": 0, "action": "call"})[0], 409)
        self.assertEqual(self.request("/api/agent/action", {"revision": 1, "action": "call"}, agent=True)[0], 400)
        _, human = self.request("/api/action", {"revision": 1, "action": "call"})
        self.assertEqual(human["actor"], 1)
        self.assertEqual(self.request("/api/action", {"revision": 2, "action": "check"})[0], 400)
        _, agent = self.request("/api/agent/action", {"revision": 2, "action": "fold"}, agent=True)
        self.assertEqual(agent["street"], "complete")
        self.assertEqual(agent["players"][0]["cards"], [])
        restored = PokerGame.restore(json.loads((Path(self.temp.name) / "game.json").read_text(encoding="utf-8")))
        self.assertEqual(restored.revision, agent["revision"])
        self.assertEqual(sum(restored.stacks), 2000)

    def test_reset_and_start_rejected_mid_hand(self):
        self.request("/api/start", {"revision": 0})
        self.assertEqual(self.request("/api/start", {"revision": 1})[0], 400)
        self.assertEqual(self.request("/api/reset", {"revision": 1})[0], 400)
        _, state = self.request("/api/action", {"revision": 1, "action": "fold"})
        status, state = self.request("/api/reset", {"revision": state["revision"]})
        self.assertEqual(status, 200)
        self.assertEqual(state["street"], "ready")
        self.assertEqual(state["players"][0]["stack"], 1000)


if __name__ == "__main__":
    unittest.main(verbosity=2)
