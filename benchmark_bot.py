"""Reproducible duplicate-deal benchmark, never connects to a live dealer."""

import argparse
import hashlib
import json
from pathlib import Path
import random
import statistics
import time

from bot import CARDS, CARD_IDS, Decision, StrongBot, features, preflop_strength, rank_hand
from poker import PokerGame


def reference_policy(view, style, rng):
    me = view["viewer"]
    own, other = view["players"][me], view["players"][1 - me]
    hole = tuple(CARD_IDS[c] for c in own["cards"])
    board = tuple(CARD_IDS[c] for c in view["board"])
    legal, pot = view["legal"], view["pot"]
    if style == "calling-station":
        return Decision("check" if legal["can_check"] else "call")
    if style == "tight-aggressive":
        quality, draw = features(hole, board)
        if not board:
            threshold = .60 if own["button"] else .64
            if quality > .70:
                action = StrongBot(simulations=40).raise_to(view, max(30, max(p["bet"] for p in view["players"]) * 3))
                if action:
                    return action
            return Decision("check" if legal["can_check"] else "call" if quality > threshold else "fold")
        if quality > .65:
            action = StrongBot(simulations=40).raise_to(view, own["bet"] + legal["call"] + .75 * (pot + legal["call"]))
            if action:
                return action
        return Decision("check" if legal["can_check"] else "call" if quality + draw > .53 else "fold")
    # Independent Monte Carlo reference, with uniform opponent cards and a
    # fixed equity-threshold policy (no action-conditioned ranges or learning).
    remaining = [c for c in range(52) if c not in hole + board]
    equity = 0.0
    for _ in range(100):
        sample = rng.sample(remaining, 7 - len(board))
        community = board + tuple(sample[2:])
        a, b = rank_hand(hole + community), rank_hand(tuple(sample[:2]) + community)
        equity += 1 if a > b else .5 if a == b else 0
    equity /= 100
    if equity > (.68 if board else .64):
        action = StrongBot(simulations=40).raise_to(view, own["bet"] + legal["call"] + .75 * (pot + legal["call"]))
        if action:
            return action
    odds = legal["call"] / max(1, pot + legal["call"])
    return Decision("check" if legal["can_check"] else "call" if equity >= odds + .09 else "fold")


def benchmark(pairs=200, simulations=300, seed=20261127, opponents=("calling-station", "tight-aggressive", "uniform-equity")):
    reports = []
    for style in opponents:
        dealer_rng, policy_rng = random.Random(seed), random.Random(seed + 1)
        bot = StrongBot(simulations=simulations, seed=seed + 2)
        payoffs, latencies = [], []
        start = time.perf_counter()
        for pair_index in range(pairs):
            deck = list(CARDS)
            dealer_rng.shuffle(deck)
            duplicate_profit = 0
            for seat in (0, 1):
                game = PokerGame()
                game.hand_number = pair_index
                game.revision = pair_index * 1000 + seat * 400
                game.start(deck)
                for _ in range(150):
                    if game.actor is None:
                        break
                    view = game.view(game.actor)
                    if game.actor == seat:
                        t0 = time.perf_counter()
                        decision = bot.decide(view)
                        latencies.append(time.perf_counter() - t0)
                    else:
                        decision = reference_policy(view, style, policy_rng)
                    game.act(game.actor, decision.action, decision.amount)
                if game.street != "complete" or sum(game.stacks) != 2000:
                    raise AssertionError("Invalid benchmark hand")
                bot.profile.observe(game.view(seat))
                duplicate_profit += (game.stacks[seat] - 1000) / game.big_blind
            payoffs.append(duplicate_profit / 2)
        mean = statistics.mean(payoffs) * 100
        error = 1.96 * statistics.stdev(payoffs) / len(payoffs) ** .5 * 100 if len(payoffs) > 1 else 0
        reports.append({
            "opponent": style, "hands": pairs * 2, "bb_per_100": round(mean, 2),
            "ci95": [round(mean - error, 2), round(mean + error, 2)],
            "median_decision_ms": round(statistics.median(latencies) * 1000, 1),
            "p95_decision_ms": round(sorted(latencies)[int(len(latencies) * .95)] * 1000, 1),
            "seconds": round(time.perf_counter() - start, 1),
        })
        print(json.dumps(reports[-1]), flush=True)
    source_hash = hashlib.sha256(Path(__file__).with_name("bot.py").read_bytes()).hexdigest()
    return {"seed": seed, "source_sha256": source_hash, "duplicate_pairs_per_opponent": pairs, "simulations": simulations, "results": reports,
            "limits": "Scripted baseline opponents only; not a GTO, human, or professional-strength certification. Confidence intervals use paired deals."}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pairs", type=int, default=200)
    parser.add_argument("--simulations", type=int, default=300)
    parser.add_argument("--seed", type=int, default=20261127)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--opponents", nargs="+", choices=("calling-station", "tight-aggressive", "uniform-equity"), default=("calling-station", "tight-aggressive", "uniform-equity"))
    args = parser.parse_args()
    result = benchmark(args.pairs, args.simulations, args.seed, args.opponents)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(result, indent=2), encoding="utf-8")
