"""Completed-hand records, seat-safe replays and explicitly scoped statistics."""

from copy import deepcopy
from datetime import datetime, timezone
import re


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def recover_contributions(events, button, pot):
    """Recover only a complete, structured legacy hand; never invent old bets."""
    if not events or "手开始" not in events[0]["text"]:
        return None
    paid, bets, street = [0, 0], [0, 0], "preflop"
    blinds = 0
    for event in events:
        text = event["text"]
        blind = re.search(r"支付(小|大)盲 (\d+)$", text)
        if blind:
            player = button if blind[1] == "小" else 1 - button
            paid[player] += int(blind[2])
            bets[player] += int(blind[2])
            blinds += 1
        action = event.get("public")
        if action:
            if street != action["street"]:
                street, bets = action["street"], [0, 0]
            player = action["player"]
            amount = action["amount"]
            if action["action"] == "raise":
                paid[player] += amount - bets[player]
                bets[player] = amount
            elif action["action"] == "call":
                paid[player] += amount
                bets[player] += amount
        elif re.search(r"(过牌|弃牌|跟注|加注到|下注到|全押到)", text) and "未被跟注" not in text:
            return None
        refund = re.search(r"退回(你|Codex)未被跟注的 (\d+)$", text)
        if refund:
            paid[0 if refund[1] == "你" else 1] -= int(refund[2])
    return paid if blinds == 2 and sum(paid) == pot and min(paid) >= 0 else None


def make_record(game, recovered=False):
    start = game.hand_start_stacks
    return deepcopy({
        "id": len(game.archive) + 1, "session": game.session_number,
        "hand_number": game.hand_number, "started_at": game.hand_started_at,
        "ended_at": None if recovered else timestamp(), "recovered": recovered,
        "complete": game.hand_history_complete,
        "button": game.button, "small_blind": game.small_blind, "big_blind": game.big_blind,
        "starting_stacks": start, "ending_stacks": game.stacks,
        "net": [game.stacks[p] - start[p] for p in (0, 1)] if start else None,
        "cards": game.holes, "board": game.board, "result": game.result,
        "history": game.hand_events,
    })


def seat_record(record, viewer, omniscient=False):
    record = deepcopy(record)
    if not omniscient and record["result"]["reason"] != "showdown":
        record["cards"][1 - viewer] = []
    return record


def summarize(records, legacy):
    total = len(records) + sum(item["hands"] for item in legacy)
    complete = [record for record in records if record["complete"]]
    players = []
    for player in (0, 1):
        wins = sum(item["wins"][player] for item in legacy)
        wins += sum(record["result"]["winners"] == [player] for record in records)
        ties = sum(item["ties"] for item in legacy)
        ties += sum(len(record["result"]["winners"]) == 2 for record in records)
        known = [record for record in records if record["net"] is not None]
        legacy_known = [item for item in legacy if item["net"] is not None]
        net = sum(record["net"][player] for record in known) + sum(item["net"][player] for item in legacy_known)
        net_hands = len(known) + sum(item["hands"] for item in legacy_known)
        net_bb = sum(record["net"][player] / record["big_blind"] for record in known)
        net_bb += sum(item["net"][player] / item["big_blind"] for item in legacy_known)
        vpip = pfr = raises = calls = folds = 0
        showdowns = showdown_wins = 0
        for record in complete:
            actions = [e["public"] for e in record["history"] if e.get("public", {}).get("player") == player]
            preflop = [a for a in actions if a["street"] == "preflop"]
            vpip += any(a["action"] in ("call", "raise") for a in preflop)
            pfr += any(a["action"] == "raise" for a in preflop)
            raises += sum(a["action"] == "raise" for a in actions if a["street"] != "preflop")
            calls += sum(a["action"] == "call" for a in actions if a["street"] != "preflop")
            folds += any(a["action"] == "fold" for a in actions)
            showdowns += record["result"]["reason"] == "showdown"
            showdown_wins += record["result"]["reason"] == "showdown" and record["result"]["winners"] == [player]
        players.append({
            "id": player, "hands": total, "wins": wins, "losses": total - wins - ties, "ties": ties,
            "win_rate": 100 * wins / total if total else None,
            "net": net, "net_hands": net_hands,
            "bb_per_100": 100 * net_bb / net_hands if net_hands else None,
            "action_hands": len(complete),
            "vpip": 100 * vpip / len(complete) if complete else None,
            "pfr": 100 * pfr / len(complete) if complete else None,
            "folds": folds, "showdowns": showdowns, "showdown_wins": showdown_wins,
            "aggression_factor": raises / calls if calls else None,
            "postflop_bets_raises": raises, "postflop_calls": calls,
            "biggest_win": max(0, max(r["net"][player] for r in known)) if known else None,
            "biggest_loss": min(0, min(r["net"][player] for r in known)) if known else None,
        })
    return {"hands": total, "recorded_hands": len(records), "complete_hands": len(complete),
            "missing_hands": total - len(records), "players": players}
