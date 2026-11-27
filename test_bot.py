import copy
import json
from pathlib import Path
import random
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from bot import CARDS, CARD_IDS, Decision, OpponentProfile, StrongBot, packed, preflop_strength, rank_hand
from play import DealerError, PlayerClient
from poker import PokerGame, evaluate
from server import make_server


class EvaluatorTests(unittest.TestCase):
    def test_fast_evaluator_matches_independent_combinatorial_evaluator(self):
        rng = random.Random(761)
        cases = ["As 2s 3s 4s 5s Kd Kh", "As Ad Ac Ks Kd Kc 2h", "2h 3h 5h 7h 9h Jh Kh", "As Ad Ac Ah Ks Kd 2s"]
        hands = [line.split() for line in cases]
        hands += [rng.sample(list(CARDS), count) for count in (5, 6, 7) for _ in range(200)]
        for hand in hands:
            expected = evaluate(hand)["score"]
            self.assertEqual(rank_hand(tuple(CARD_IDS[c] for c in hand)), packed(expected[0], expected[1:]), hand)


class StrategyTests(unittest.TestCase):
    def test_preflop_equity_for_aces_is_reasonable(self):
        game = PokerGame()
        game.start()
        game.holes[0] = ["As", "Ah"]
        equity, _ = StrongBot(simulations=4000, seed=71).rollouts(game.view(0))
        self.assertGreater(equity, .81)
        self.assertLess(equity, .89)

    def test_hidden_cards_and_future_deck_cannot_affect_decision(self):
        game = PokerGame()
        game.start()
        game.act(0, "call")
        game.act(1, "check")
        view = game.view(1)
        changed = copy.deepcopy(view)
        changed["players"][0]["cards"] = ["not-a-card", "secret"]
        changed["deck"] = ["secret-future-river"]
        changed["burned"] = ["secret-burn"]
        a = StrongBot(simulations=150, seed=46).decide(view)
        b = StrongBot(simulations=150, seed=46).decide(changed)
        self.assertEqual(a, b)

    def test_nuts_never_fold_and_shared_board_tie_calls(self):
        game = PokerGame()
        game.start()
        game.street = "river"
        game.board = ["Qs", "Js", "Ts", "2d", "3d"]
        game.holes[0] = ["As", "Ks"]
        game.actor = 0
        game.current_bet, game.bets = 500, [0, 500]
        game.stacks, game.contributions = [900, 400], [100, 600]
        game.pending, game.acted = [0], [1]
        bot = StrongBot(seed=2)
        equity, _ = bot.rollouts(game.view(0))
        self.assertAlmostEqual(equity, 1)
        self.assertEqual(bot.decide(game.view(0)).action, "raise")
        game.board = ["As", "Ks", "Qs", "Js", "Ts"]
        game.holes[0] = ["2d", "3d"]
        game.stacks, game.contributions = [900, 0], [100, 1000]
        game.current_bet, game.bets = 1000, [100, 1000]
        self.assertAlmostEqual(bot.rollouts(game.view(0))[0], .5)
        self.assertEqual(bot.decide(game.view(0)).action, "call")

    def test_range_respects_blockers_and_tightens_after_reraise(self):
        game = PokerGame()
        game.start()
        game.act(0, "raise", 25)
        bot = StrongBot(simulations=50, seed=3)
        view = game.view(1)
        _, pairs, weights = bot.range_for(view)
        average = sum(preflop_strength(pair) * w for pair, w in zip(pairs, weights)) / sum(weights)
        game.act(1, "raise", 100)
        game.act(0, "raise", 250)
        _, tight_pairs, tight_weights = bot.range_for(game.view(1))
        tight_average = sum(preflop_strength(pair) * w for pair, w in zip(tight_pairs, tight_weights)) / sum(tight_weights)
        self.assertGreater(tight_average, average + .04)
        known = {CARD_IDS[c] for c in view["players"][1]["cards"]}
        self.assertTrue(all(not known.intersection(pair) for pair in pairs))

    def test_short_stack_raises_are_legal_and_chips_conserved(self):
        rng = random.Random(39)
        for hand in range(35):
            game = PokerGame()
            split = rng.choice([7, 18, 43, 120, 1000, 1810, 1997])
            game.stacks = [split, 2000 - split]
            deck = list(CARDS)
            rng.shuffle(deck)
            game.start(deck)
            bot = StrongBot(simulations=40, seed=hand)
            for _ in range(100):
                if game.actor is None:
                    break
                view = game.view(game.actor)
                decision = bot.decide(view)
                game.act(game.actor, decision.action, decision.amount)
                self.assertEqual(sum(game.stacks) + game.pot, 2000)
            self.assertEqual(game.street, "complete")

    def test_profile_uses_public_actions_once(self):
        game = PokerGame()
        game.start()
        game.act(0, "raise", 25)
        game.act(1, "raise", 100)
        game.act(0, "fold")
        profile = OpponentProfile()
        self.assertTrue(profile.observe(game.view(1)))
        self.assertFalse(profile.observe(game.view(1)))
        self.assertEqual((profile.hands, profile.vpip, profile.folds), (1, 1, 1))
        self.assertNotIn("cards", json.dumps(profile.dump()))

    def test_preflop_folds_do_not_imply_postflop_overfolding(self):
        profile = OpponentProfile(faced=100, folds=95)
        self.assertGreater(profile.fold_rate, .8)
        self.assertAlmostEqual(profile.postflop_fold_rate, .35)
        profile.postflop_faced = 30
        profile.postflop_folds = 2
        self.assertLess(profile.postflop_fold_rate, .2)


class AutomaticDealerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.server = make_server(0, self.temp.name, simulations=100)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.client = PlayerClient(self.server.server_port)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.temp.cleanup()

    def test_bot_plays_full_hands_without_chat(self):
        state = self.client.act("bot", 0)
        for _ in range(6):
            if state["match_over"]:
                break
            state = self.client.act("start", state["revision"])
            deadline = time.monotonic() + 8
            while state["street"] != "complete" and time.monotonic() < deadline:
                if state["actor"] == 0:
                    self.assertEqual(state["players"][1]["cards"], [])
                    state = self.client.act("check" if state["legal"]["can_check"] else "call", state["revision"])
                else:
                    state = self.client.wait(state["revision"])
            self.assertNotEqual(state["bot_status"], "error")
            self.assertEqual(state["street"], "complete")
            self.assertEqual(sum(p["stack"] for p in state["players"]), 2000)

    def test_switching_mode_cancels_inflight_decision(self):
        entered, release = threading.Event(), threading.Event()

        def slow_decision(view):
            self.assertEqual(view["players"][0]["cards"], [])
            self.assertNotIn("deck", view)
            entered.set()
            release.wait(timeout=4)
            return Decision("check")

        with patch.object(self.server.dealer.bot, "decide", side_effect=slow_decision):
            state = self.client.act("bot", 0)
            state = self.client.act("start", state["revision"])
            state = self.client.act("call", state["revision"])
            self.assertTrue(entered.wait(timeout=3))
            state = self.client.act("chat", state["revision"])
            revision = state["revision"]
            release.set()
            deadline = time.monotonic() + 2
            while self.server.dealer.bot_status == "thinking" and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertEqual(self.client.state()["revision"], revision)
            self.assertEqual(self.client.state()["actor"], 1)

    def test_old_saved_game_without_action_metadata_still_works(self):
        state = self.client.act("start", 0)
        state = self.client.act("call", state["revision"])
        with self.server.dealer.condition:
            for entry in self.server.dealer.game.history:
                entry.pop("public", None)
            snapshot = self.server.dealer.game.view(1)
        decision = StrongBot(simulations=60, seed=13).decide(snapshot)
        self.assertIn(decision.action, ("check", "raise"))

    def test_computation_failure_pauses_without_submitting_a_bet(self):
        with patch.object(self.server.dealer.bot, "decide", side_effect=RuntimeError("test failure")):
            state = self.client.act("bot", 0)
            state = self.client.act("start", state["revision"])
            state = self.client.act("call", state["revision"])
            revision = state["revision"]
            state = self.client.wait(revision)
            self.assertEqual(state["bot_status"], "error")
            self.assertEqual(state["revision"], revision)
            self.assertEqual(state["actor"], 1)
            self.assertEqual(state["pot"], 20)
            state = self.client.act("chat", revision)
            self.assertEqual(state["bot_status"], "off")

    def test_match_reset_clears_saved_learning_statistics(self):
        self.client.act("start", 0)
        self.client.act("fold", 1)
        with self.server.dealer.condition:
            self.server.dealer.bot.profile.hands = 10
            self.server.dealer.save_profile()
        self.client.act("reset", 2)
        saved = json.loads((Path(self.temp.name) / "bot-profile.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["hands"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
