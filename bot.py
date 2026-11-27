"""Range-based heads-up opponent. Input is ONLY a redacted seat view.

No dealer, filesystem, network, deck or opponent-hole-card access in this module.
This is an approximate opponent model + rollout policy, not a solved GTO policy.
"""

from dataclasses import asdict, dataclass
from functools import lru_cache
from itertools import combinations
import math
import random
import re

RANKS = "23456789TJQKA"
SUITS = "shdc"
CARDS = tuple(r + s for r in RANKS for s in SUITS)
CARD_IDS = {card: i for i, card in enumerate(CARDS)}


def straight_high(mask):
    for high in range(14, 5 - 1, -1):
        if (mask >> (high - 4)) & 31 == 31:
            return high
    return 5 if mask & 0x403C == 0x403C else 0


def packed(category, ranks):
    value = category << 20
    for index, rank in enumerate(ranks):
        value |= rank << (16 - 4 * index)
    return value


def rank_hand(cards):
    """Exact 5–7 card ranking, without enumerating 21 five-card subsets."""
    counts = [0] * 15
    suits = [0] * 4
    mask = 0
    for card in cards:
        rank = (card >> 2) + 2
        counts[rank] += 1
        suits[card & 3] |= 1 << rank
        mask |= 1 << rank
    flush = next((bits for bits in suits if bits.bit_count() >= 5), 0)
    if flush:
        high = straight_high(flush)
        if high:
            return packed(8, [high])
    ranks = [r for r in range(14, 1, -1) if counts[r]]
    quads = [r for r in ranks if counts[r] == 4]
    if quads:
        return packed(7, [quads[0], next(r for r in ranks if r != quads[0])])
    trips = [r for r in ranks if counts[r] >= 3]
    if trips:
        pairs = [r for r in ranks if counts[r] >= 2 and r != trips[0]]
        if pairs:
            return packed(6, [trips[0], pairs[0]])
    if flush:
        return packed(5, [r for r in range(14, 1, -1) if flush & (1 << r)][:5])
    high = straight_high(mask)
    if high:
        return packed(4, [high])
    if trips:
        return packed(3, [trips[0]] + [r for r in ranks if r != trips[0]][:2])
    pairs = [r for r in ranks if counts[r] == 2]
    if len(pairs) >= 2:
        return packed(2, pairs[:2] + [next(r for r in ranks if r not in pairs[:2])])
    if pairs:
        return packed(1, [pairs[0]] + [r for r in ranks if r != pairs[0]][:3])
    return packed(0, ranks[:5])


@lru_cache(maxsize=1326)
def preflop_strength(hole):
    high, low = sorted(((c >> 2) + 2 for c in hole), reverse=True)
    if high == low:
        return .44 + .029 * high
    suited = hole[0] % 4 == hole[1] % 4
    gap = high - low
    return .5 + .02 * (high - 8) + .013 * (low - 8) + .035 * suited - .002 * max(0, gap - 1) + (.006 if gap == 1 else 0)


@lru_cache(maxsize=65000)
def features(hole, board):
    if not board:
        return preflop_strength(hole), 0.0
    cards = hole + board
    score = rank_hand(cards)
    category = score >> 20
    hr = [(c >> 2) + 2 for c in hole]
    br = [(c >> 2) + 2 for c in board]
    board_pairs = {r for r in br if br.count(r) >= 2}
    if category >= 4:
        quality = {4: .85, 5: .92, 6: .97, 7: .995, 8: 1.0}[category]
    elif category == 3:
        quality = .84 if any(hr.count(r) + br.count(r) >= 3 and br.count(r) < 3 for r in hr) else .28 + max(hr) * .012
    elif category == 2:
        own_pairs = [r for r in hr if hr.count(r) + br.count(r) >= 2 and r not in board_pairs]
        quality = .77 if not board_pairs else (.50 + .012 * max(own_pairs) if own_pairs else .28 + max(hr) * .01)
    elif category == 1:
        pair = (score >> 16) & 15
        if pair in board_pairs:
            quality = .19 + max(hr) * .012
        elif pair > max(br):
            quality = .72
        elif pair == max(br):
            quality = .60 + .004 * max(r for r in hr if r != pair) if hr[0] != hr[1] else .64
        else:
            quality = .44 + .006 * pair - .025 * sum(r > pair for r in set(br))
    else:
        quality = .08 + max(hr) * .011
    draw = 0.0
    if len(board) < 5:
        if any(sum(c % 4 == s for c in cards) == 4 and any(c % 4 == s for c in hole) for s in range(4)):
            draw += .21
        mask = sum(1 << r for r in set(hr + br))
        if not straight_high(mask):
            outs = sum(bool(straight_high(mask | (1 << r))) for r in range(2, 15) if not mask & (1 << r))
            draw += .15 if outs >= 2 else .075 if outs else 0
        if len(board) == 3 and any(sum(c % 4 == s for c in cards) == 3 and all(c % 4 == s for c in hole) for s in range(4)):
            draw += .025
    return min(.995, quality), min(.32, draw)


def public_actions(view):
    """Use structured public events; replay text for pre-upgrade saved hands."""
    street, board_count, pot, bets, raises = "preflop", 0, 0, [0, 0], 0
    events = []
    for entry in view["history"]:
        if entry["hand"] != view["hand_number"]:
            continue
        text = entry["text"]
        if text in ("发出翻牌", "发出转牌", "发出河牌"):
            street, board_count = {"发出翻牌": ("flop", 3), "发出转牌": ("turn", 4), "发出河牌": ("river", 5)}[text]
            bets, raises = [0, 0], 0
            continue
        match = re.match(r"^(你|Codex)(支付[小大]盲|全押跟注|跟注|下注到|加注到|全押到|过牌|弃牌)\s*(\d+)?$", text)
        if not match:
            continue
        player = 0 if match[1] == "你" else 1
        verb, amount = match[2], int(match[3] or 0)
        if verb.startswith("支付"):
            bets[player] += amount
            pot += amount
            continue
        action = "check" if verb == "过牌" else "fold" if verb == "弃牌" else "call" if "跟注" in verb else "raise"
        event = {"player": player, "action": action, "street": street, "board": view["board"][:board_count], "pot": pot, "to_call": max(bets) - bets[player], "amount": amount, "raises": raises}
        if "public" in entry:
            event.update(entry["public"])
        events.append(event)
        if action == "raise":
            pot += amount - bets[player]
            bets[player] = amount
            raises += 1
        elif action == "call":
            pot += amount
            bets[player] += amount
    return events


@dataclass
class OpponentProfile:
    hands: int = 0
    vpip: int = 0
    preflop_raises: int = 0
    bets: int = 0
    calls: int = 0
    checks: int = 0
    postflop_bets: int = 0
    postflop_calls: int = 0
    postflop_checks: int = 0
    postflop_faced: int = 0
    postflop_folds: int = 0
    faced: int = 0
    folds: int = 0
    last_revision: int = -1

    @property
    def looseness(self):
        return (self.vpip + 14) / (self.hands + 20)

    @property
    def aggression(self):
        return (self.postflop_bets + 6) / (self.postflop_bets + self.postflop_calls + self.postflop_checks + 20)

    @property
    def fold_rate(self):
        return (self.folds + 7) / (self.faced + 20)

    @property
    def postflop_fold_rate(self):
        return (self.postflop_folds + 7) / (self.postflop_faced + 20)

    def observe(self, view):
        if view["street"] != "complete" or view["revision"] <= self.last_revision:
            return False
        opponent = 1 - view["viewer"]
        events = [e for e in public_actions(view) if e["player"] == opponent]
        self.hands += 1
        self.vpip += any(e["street"] == "preflop" and e["action"] in ("raise", "call") for e in events)
        self.preflop_raises += any(e["street"] == "preflop" and e["action"] == "raise" for e in events)
        for event in events:
            self.bets += event["action"] == "raise"
            self.calls += event["action"] == "call"
            self.checks += event["action"] == "check"
            if event["street"] != "preflop":
                self.postflop_bets += event["action"] == "raise"
                self.postflop_calls += event["action"] == "call"
                self.postflop_checks += event["action"] == "check"
                self.postflop_faced += event["to_call"] > 0
                self.postflop_folds += event["action"] == "fold" and event["to_call"] > 0
            self.faced += event["to_call"] > 0
            self.folds += event["action"] == "fold" and event["to_call"] > 0
        self.last_revision = view["revision"]
        return True

    def dump(self):
        return asdict(self)


def sigmoid(value):
    return 1 / (1 + math.exp(max(-40, min(40, -value))))


def action_likelihood(hole, event, profile, big_blind):
    action = event["action"]
    if event["street"] == "preflop":
        strength = preflop_strength(hole)
        if action == "check":
            return .95 - .6 * sigmoid((strength - .64) / .045)
        if action == "raise":
            threshold = .45 if event["raises"] == 0 else .61 if event["raises"] == 1 else .72
            threshold += .025 * max(0, math.log2(max(1, event["amount"] / big_blind / (3 if event["raises"] == 0 else 10))))
        else:
            threshold = .37 if event["raises"] == 0 else .43 if event["raises"] == 1 else .57 if event["raises"] == 2 else .66
        # A tight player's FIRST voluntary entry is much more selective;
        # re-raises are already conditioned on a strong base range.
        adaptation = .50 if event["raises"] <= (0 if action == "raise" else 1) else .22
        threshold += (.7 - profile.looseness) * adaptation
        probability = .025 + .95 * sigmoid((strength - threshold) / .055)
        if action == "call" and strength > .77:
            probability *= .45  # Premiums frequently re-raise; traps remain possible.
        return probability
    board = tuple(CARD_IDS[c] for c in event["board"])
    quality, draw = features(hole, board)
    if action == "check":
        return max(.18, .90 - .65 * quality)
    fraction = (event["to_call"] if action == "call" else event["amount"]) / max(big_blind, event["pot"])
    if action == "call":
        threshold = .32 + .13 * min(2, fraction)
        return .035 + .93 * sigmoid((quality + draw - threshold) / .10)
    threshold = .48 + .12 * min(2, fraction) + (.13 if event["to_call"] else 0)
    threshold += (.3 - profile.aggression) * .22 + max(0, .6 - profile.looseness) * .20
    bluff = (.018 + .16 * profile.aggression) * min(1.3, .45 + profile.looseness) + draw * .6
    return min(.98, bluff + (1 - bluff) * sigmoid((quality - threshold) / .095))


@dataclass(frozen=True)
class Decision:
    action: str
    amount: int | None = None


class StrongBot:
    def __init__(self, simulations=2400, seed=None, profile=None):
        self.simulations = max(40, int(simulations))
        self.rng = random.Random(seed)
        self.profile = profile or OpponentProfile()

    def range_for(self, view):
        viewer = view["viewer"]
        # Intentionally never read players[opponent]['cards'], even at showdown.
        known = {CARD_IDS[c] for c in view["players"][viewer]["cards"] + view["board"]}
        remaining = [c for c in range(52) if c not in known]
        events = [e for e in public_actions(view) if e["player"] != viewer and e["action"] != "fold"]
        pairs, weights = [], []
        for pair in combinations(remaining, 2):
            weight = 1.0
            for event in events:
                weight *= action_likelihood(pair, event, self.profile, view["big_blind"])
            pairs.append(pair)
            weights.append(max(1e-10, weight))
        return remaining, pairs, weights

    def rollouts(self, view):
        remaining, pairs, weights = self.range_for(view)
        hero = tuple(CARD_IDS[c] for c in view["players"][view["viewer"]]["cards"])
        board = tuple(CARD_IDS[c] for c in view["board"])
        trials = []
        if len(board) == 5:
            hero_score = rank_hand(hero + board)
            total = sum(weights)
            for pair, weight in zip(pairs, weights):
                opponent_score = rank_hand(pair + board)
                outcome = 1.0 if hero_score > opponent_score else .5 if hero_score == opponent_score else 0.0
                trials.append((outcome, *features(pair, board), weight / total))
        else:
            for pair in self.rng.choices(pairs, weights=weights, k=self.simulations):
                runout = []
                while len(runout) < 5 - len(board):
                    card = self.rng.choice(remaining)
                    if card not in pair and card not in runout:
                        runout.append(card)
                complete_board = board + tuple(runout)
                hero_score, opponent_score = rank_hand(hero + complete_board), rank_hand(pair + complete_board)
                outcome = 1.0 if hero_score > opponent_score else .5 if hero_score == opponent_score else 0.0
                trials.append((outcome, *features(pair, board), 1 / self.simulations))
        return sum(t[0] * t[3] for t in trials), trials

    def raise_to(self, view, target):
        legal = view["legal"]
        if not legal["can_raise"]:
            return None
        own, other = view["players"][view["viewer"]], view["players"][1 - view["viewer"]]
        effective_max = min(legal["max_raise_to"], other["bet"] + other["stack"])
        if effective_max < legal["min_raise_to"]:
            # Only a true own-stack all-in may be a short raise.
            if legal["max_raise_to"] < legal["min_raise_to"]:
                return Decision("raise", legal["max_raise_to"])
            return None
        amount = min(effective_max, max(legal["min_raise_to"], int(round(target))))
        return Decision("raise", amount) if amount > own["bet"] else None

    def preflop(self, view, equity):
        me = view["viewer"]
        own, other = view["players"][me], view["players"][1 - me]
        hole = tuple(CARD_IDS[c] for c in own["cards"])
        high, low = sorted(((c >> 2) + 2 for c in hole), reverse=True)
        strength = preflop_strength(hole)
        suited = hole[0] % 4 == hole[1] % 4
        bb, legal = view["big_blind"], view["legal"]
        current = max(own["bet"], other["bet"])
        effective = min(own["stack"] + own["bet"], other["stack"] + other["bet"])
        premium = high == low and high >= 12 or high == 14 and low == 13
        candidate = None
        if current <= bb:
            if own["button"]:
                if effective <= 12 * bb and strength >= .55:
                    candidate = self.raise_to(view, effective)
                elif strength > .45 or self.profile.fold_rate > .55:
                    candidate = self.raise_to(view, (2 if effective < 30 * bb else 2.5) * bb)
                elif strength > .39 and self.rng.random() < .65:
                    return Decision("call")
                else:
                    return Decision("fold")
            elif strength >= .60 or suited and high == 14 and self.rng.random() < .4:
                candidate = self.raise_to(view, 4 * bb)
            return candidate or Decision("check" if legal["can_check"] else "call")
        if high == low and high >= 13:
            candidate = self.raise_to(view, effective if current >= 15 * bb or effective < current * 4 else current * (2.4 if own["button"] else 4))
        elif current <= 4 * bb and (strength >= .70 and equity >= .60 or suited and high == 14 and low <= 5 and self.profile.fold_rate > .4 and self.rng.random() < .17):
            candidate = self.raise_to(view, max(9 * bb, current * 4))
        elif premium and current <= 12 * bb:
            candidate = self.raise_to(view, effective if effective < current * 3.5 else current * 2.4)
        if candidate:
            return candidate
        # Compare with the contestable pot, excluding an unmatched overshove.
        pot = view["pot"] - max(0, other["bet"] - own["bet"] - own["stack"])
        odds = legal["call"] / max(1, pot + legal["call"])
        realization = 1.0 if legal["call"] == own["stack"] or other["stack"] == 0 else (.95 if own["button"] else .82) + (.05 if suited else 0)
        if equity * realization >= odds + .025:
            return Decision("call")
        return Decision("check" if legal["can_check"] else "fold")

    def decide(self, view):
        me = view["viewer"]
        if view["actor"] != me or not view["legal"]:
            raise ValueError("Bot 只能在自己的回合行动")
        legal = view["legal"]
        own, other = view["players"][me], view["players"][1 - me]
        if len(own["cards"]) != 2:
            raise ValueError("缺少自己的底牌")
        equity, trials = self.rollouts(view)
        if view["street"] == "preflop":
            return self.preflop(view, equity)
        hole = tuple(CARD_IDS[c] for c in own["cards"])
        board = tuple(CARD_IDS[c] for c in view["board"])
        quality, draw = features(hole, board)
        pot = view["pot"] - max(0, other["bet"] - own["bet"] - own["stack"])
        call = legal["call"]
        river = len(board) == 5
        realization = 1.0 if river or call == own["stack"] or other["stack"] == 0 else min(1.0, (.95 if own["button"] else .89) + draw * .22)
        adjusted = equity * realization
        base_ev = adjusted * (pot + call) - call if call else adjusted * pot
        candidates = [(base_ev, Decision("call" if call else "check"))]
        if call:
            candidates.append((0.0, Decision("fold")))
        targets = set()
        for fraction in (.33, .67, 1.0, 1.5):
            target = own["bet"] + call + (pot + call) * fraction
            raise_action = self.raise_to(view, target)
            if raise_action:
                targets.add(raise_action.amount)
        if min(own["stack"], other["stack"]) < 1.8 * (pot + call) or equity > .96:
            shove = self.raise_to(view, own["bet"] + own["stack"])
            if shove:
                targets.add(shove.amount)
        for target in sorted(targets):
            investment = target - own["bet"]
            extra = min(other["stack"], target - other["bet"])
            fraction = extra / max(1, pot + investment)
            calls, wins, raise_risk = 0.0, 0.0, 0.0
            for outcome, villain_quality, villain_draw, weight in trials:
                threshold = .34 + .36 * fraction + (.08 if call else 0)
                threshold += (self.profile.postflop_fold_rate - .35) * .24
                probability = .03 + .94 * sigmoid((villain_quality + villain_draw - threshold) / .09)
                probability = min(.995, max(.015, probability))
                calls += weight * probability
                wins += weight * probability * outcome
                raise_risk += weight * probability * max(0, villain_quality - .78) * 1.4
            called_equity = wins / max(.000001, calls)
            # Large bets need strong value or a credible bluff/semi-bluff.
            bluff = equity < .38 and (river or draw >= .12)
            if investment > .75 * (pot + call) and called_equity < .57 and not bluff:
                continue
            ev = (1 - calls) * pot + wins * (pot + investment + extra) - calls * investment
            if not river:
                ev -= calls * (1 - realization) * investment
            if equity < .80:
                ev -= raise_risk * investment
            # Avoid turning marginal showdown hands into bets for tiny modeled gains.
            ev -= .025 * pot + .025 * investment
            candidates.append((ev, Decision("raise", target)))
        best_ev = max(value for value, _ in candidates)
        close = [(value, decision) for value, decision in candidates if value >= best_ev - max(.15, pot * .008)]
        return self.rng.choice(close)[1]
