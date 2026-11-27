"""Heads-up no-limit Texas Hold'em. No network or UI dependencies."""

from collections import Counter
from itertools import combinations
import random
from hand_history import make_record, recover_contributions, timestamp

RANKS = "23456789TJQKA"
SUITS = "shdc"
HAND_NAMES = ("高牌", "一对", "两对", "三条", "顺子", "同花", "葫芦", "四条", "同花顺")
STREETS = {"ready": "等待开局", "preflop": "翻牌前", "flop": "翻牌", "turn": "转牌", "river": "河牌", "complete": "本手结束"}
NAMES = ("你", "Codex")


def evaluate_five(cards):
    ranks = sorted((RANKS.index(c[0]) + 2 for c in cards), reverse=True)
    groups = sorted(((count, rank) for rank, count in Counter(ranks).items()), reverse=True)
    unique = sorted(set(ranks), reverse=True)
    straight = 5 if unique == [14, 5, 4, 3, 2] else (unique[0] if len(unique) == 5 and unique[0] - unique[-1] == 4 else 0)
    flush = len({c[1] for c in cards}) == 1
    if flush and straight:
        return (8, straight)
    if groups[0][0] == 4:
        return (7, groups[0][1], groups[1][1])
    if [g[0] for g in groups] == [3, 2]:
        return (6, groups[0][1], groups[1][1])
    if flush:
        return (5, *ranks)
    if straight:
        return (4, straight)
    if groups[0][0] == 3:
        return (3, groups[0][1], *sorted((r for r in ranks if r != groups[0][1]), reverse=True))
    pairs = sorted((rank for count, rank in groups if count == 2), reverse=True)
    if len(pairs) == 2:
        return (2, *pairs, next(rank for count, rank in groups if count == 1))
    if pairs:
        return (1, pairs[0], *sorted((r for r in ranks if r != pairs[0]), reverse=True))
    return (0, *ranks)


def evaluate(cards):
    if not 5 <= len(cards) <= 7 or len(set(cards)) != len(cards):
        raise ValueError("评估牌型需要 5–7 张不重复的牌")
    best = max(combinations(cards, 5), key=evaluate_five)
    score = evaluate_five(best)
    return {"score": score, "name": HAND_NAMES[score[0]], "cards": list(best)}


class PokerGame:
    def __init__(self):
        self.revision = 0
        self.hand_number = 0
        self.stacks = [1000, 1000]
        self.small_blind = 5
        self.big_blind = 10
        self.button = 0
        self.street = "ready"
        self.actor = None
        self.holes = [[], []]
        self.board = []
        self.deck = []
        self.burned = []
        self.bets = [0, 0]
        self.contributions = [0, 0]
        self.current_bet = 0
        self.last_full_raise = 10
        self.pending = []
        self.acted = []
        self.result = None
        self.history = []
        self.wins = [0, 0]
        self.ties = 0
        self.session_number = 1
        self.archive = []
        self.legacy_totals = []
        self.hand_start_stacks = None
        self.hand_started_at = None
        self.hand_events = []
        self.hand_history_complete = True

    @property
    def pot(self):
        return sum(self.contributions)

    def log(self, message, public=None):
        entry = {"hand": self.hand_number, "text": message}
        if public is not None:
            entry["public"] = public
        self.history.append(entry)
        self.hand_events.append(entry)
        self.history = self.history[-80:]

    def _pay(self, player, amount):
        amount = min(self.stacks[player], amount)
        self.stacks[player] -= amount
        self.bets[player] += amount
        self.contributions[player] += amount
        return amount

    def start(self, deck=None):
        if self.street not in ("ready", "complete"):
            raise ValueError("请先完成当前这手牌")
        if min(self.stacks) <= 0:
            raise ValueError("有玩家已用完筹码，请重新开始比赛")
        if deck is not None and (len(deck) != 52 or set(deck) != {r + s for r in RANKS for s in SUITS}):
            raise ValueError("牌堆必须是完整且无重复的 52 张牌")
        self.hand_start_stacks = list(self.stacks)
        self.hand_started_at = timestamp()
        self.hand_events = []
        self.hand_history_complete = True
        self.hand_number += 1
        self.button = (self.hand_number - 1) % 2
        self.street = "preflop"
        self.board, self.burned = [], []
        self.bets, self.contributions = [0, 0], [0, 0]
        self.result = None
        self.holes = [[], []]
        self.deck = list(deck) if deck is not None else [r + s for r in RANKS for s in SUITS]
        if deck is None:
            random.SystemRandom().shuffle(self.deck)
        for _ in range(2):
            for player in (1 - self.button, self.button):
                self.holes[player].append(self.deck.pop())
        self.log(f"第 {self.hand_number} 手开始 · {NAMES[self.button]}是庄家")
        for player, amount in ((self.button, self.small_blind), (1 - self.button, self.big_blind)):
            paid = self._pay(player, amount)
            self.log(f"{NAMES[player]}支付{'小' if player == self.button else '大'}盲 {paid}")
        self.current_bet = max(self.bets)
        self.last_full_raise = self.big_blind
        self.pending, self.acted = [0, 1], []
        self.actor = self.button
        self._progress(self.button)
        self.revision += 1

    def legal(self, player):
        if self.actor != player or self.street in ("ready", "complete"):
            return None
        owed = max(0, self.current_bet - self.bets[player])
        max_to = self.bets[player] + self.stacks[player]
        can_raise = self.stacks[1 - player] > 0 and max_to > self.current_bet and player not in self.acted
        return {
            "can_check": owed == 0,
            "can_fold": True,
            "call": min(owed, self.stacks[player]),
            "to_call": owed,
            "can_raise": can_raise,
            "min_raise_to": self.current_bet + self.last_full_raise,
            "max_raise_to": max_to,
            "all_in_only": can_raise and max_to < self.current_bet + self.last_full_raise,
        }

    def act(self, player, action, amount=None):
        legal = self.legal(player)
        if legal is None:
            raise ValueError("现在还没轮到你")
        other = 1 - player
        public = {"player": player, "street": self.street, "board": list(self.board), "pot": self.pot, "to_call": legal["to_call"]}
        if action == "fold":
            self.log(f"{NAMES[player]}弃牌", {**public, "action": "fold", "amount": 0})
            self._award([other], "fold")
            self.revision += 1
            return
        if action == "allin":
            if legal["max_raise_to"] <= self.current_bet:
                action = "call"
            else:
                action, amount = "raise", legal["max_raise_to"]
        if action == "check":
            if not legal["can_check"]:
                raise ValueError("需要先跟注，不能过牌")
            self.log(f"{NAMES[player]}过牌", {**public, "action": "check", "amount": 0})
        elif action == "call":
            if legal["to_call"] <= 0:
                raise ValueError("当前无需跟注，请过牌")
            paid = self._pay(player, legal["call"])
            self.log(f"{NAMES[player]}{'全押跟注' if self.stacks[player] == 0 else '跟注'} {paid}", {**public, "action": "call", "amount": paid})
        elif action == "raise":
            if not legal["can_raise"]:
                raise ValueError("当前不能加注")
            if type(amount) is not int:
                raise ValueError("加注金额必须是整数")
            if amount <= self.current_bet or amount > legal["max_raise_to"]:
                raise ValueError("加注金额超出可用筹码或未超过当前下注")
            increase = amount - self.current_bet
            if increase < self.last_full_raise and amount != legal["max_raise_to"]:
                raise ValueError(f"至少加注到 {legal['min_raise_to']}，不足时只能全押")
            opening = self.current_bet == 0
            self._pay(player, amount - self.bets[player])
            self.current_bet = amount
            if increase >= self.last_full_raise:
                self.last_full_raise = increase
                self.acted = []
            self.pending = [other]
            self.log(f"{NAMES[player]}{'全押' if self.stacks[player] == 0 else ('下注' if opening else '加注')}到 {amount}", {**public, "action": "raise", "amount": amount})
        else:
            raise ValueError("未知操作")
        if player in self.pending:
            self.pending.remove(player)
        if player not in self.acted:
            self.acted.append(player)
        self._progress(other)
        self.revision += 1

    def _refund(self):
        if self.bets[0] == self.bets[1]:
            return
        player = 0 if self.bets[0] > self.bets[1] else 1
        amount = abs(self.bets[0] - self.bets[1])
        self.bets[player] -= amount
        self.contributions[player] -= amount
        self.stacks[player] += amount
        self.log(f"退回{NAMES[player]}未被跟注的 {amount}")

    def _deal_street(self):
        self.burned.append(self.deck.pop())
        count = 3 if not self.board else 1
        self.board.extend(self.deck.pop() for _ in range(count))
        self.street = {3: "flop", 4: "turn", 5: "river"}[len(self.board)]
        self.log(f"发出{STREETS[self.street]}")

    def _progress(self, preferred):
        if min(self.stacks) == 0:
            responders = [p for p in self.pending if self.stacks[p] > 0 and self.bets[p] < self.current_bet]
            if responders:
                self.actor = responders[0]
                return
            self._refund()
            while len(self.board) < 5:
                self._deal_street()
            self._showdown()
            return
        if self.pending:
            self.actor = preferred if preferred in self.pending else self.pending[0]
            return
        self._refund()
        if self.street == "river":
            self._showdown()
            return
        self._deal_street()
        self.bets = [0, 0]
        self.current_bet = 0
        self.last_full_raise = self.big_blind
        self.pending, self.acted = [0, 1], []
        self.actor = 1 - self.button

    def _showdown(self):
        hands = [evaluate(self.holes[p] + self.board) for p in (0, 1)]
        high = max(h["score"] for h in hands)
        winners = [p for p in (0, 1) if hands[p]["score"] == high]
        self._award(winners, "showdown", hands)

    def _award(self, winners, reason, hands=None):
        pot = self.pot
        share, remainder = divmod(pot, len(winners))
        payouts = [share if p in winners else 0 for p in (0, 1)]
        # Odd chips go clockwise from the button.
        for p in (1 - self.button, self.button):
            if remainder and p in winners:
                payouts[p] += 1
                remainder -= 1
        for p in (0, 1):
            self.stacks[p] += payouts[p]
        if len(winners) == 2:
            self.ties += 1
            summary = f"平分底池 {pot}"
        else:
            self.wins[winners[0]] += 1
            summary = f"{NAMES[winners[0]]}赢得底池 {pot}"
        if hands:
            summary += f" · 你：{hands[0]['name']} / Codex：{hands[1]['name']}"
        self.result = {"reason": reason, "winners": winners, "pot": pot, "payouts": payouts, "summary": summary, "hands": hands}
        self.log(summary)
        self.archive.append(make_record(self))
        self.street, self.actor = "complete", None
        self.pending = []
        self.bets, self.contributions = [0, 0], [0, 0]

    def view(self, player):
        revealed = self.result is not None and self.result["reason"] == "showdown"
        players = []
        for p in (0, 1):
            players.append({
                "id": p, "name": NAMES[p], "stack": self.stacks[p], "bet": self.bets[p],
                "cards": self.holes[p] if p == player or revealed else [],
                "card_count": len(self.holes[p]), "button": p == self.button,
            })
        return {
            "revision": self.revision, "hand_number": self.hand_number, "street": self.street,
            "street_label": STREETS[self.street], "actor": self.actor, "viewer": player,
            "players": players, "board": self.board, "pot": self.pot,
            "small_blind": self.small_blind, "big_blind": self.big_blind,
            "legal": self.legal(player), "result": self.result,
            "history": self.history, "wins": self.wins, "ties": self.ties,
            "match_over": min(self.stacks) == 0 and self.street == "complete",
        }

    def dump(self):
        return dict(self.__dict__)

    def new_match(self):
        game = PokerGame()
        game.revision = self.revision + 1
        game.session_number = self.session_number + 1
        game.archive = self.archive
        game.legacy_totals = self.legacy_totals
        return game

    @classmethod
    def restore(cls, data):
        game = cls()
        additions = {"session_number", "archive", "legacy_totals", "hand_start_stacks",
                     "hand_started_at", "hand_events", "hand_history_complete"}
        legacy = set(data) == set(game.__dict__) - additions
        if not legacy and set(data) != set(game.__dict__):
            raise ValueError("存档版本不兼容")
        game.__dict__.update(data)
        if sum(game.stacks) + game.pot != 2000 or min(game.stacks) < 0:
            raise ValueError("存档筹码校验失败")
        if legacy:
            game.hand_events = [event for event in game.history if event["hand"] == game.hand_number]
            game.hand_history_complete = bool(game.hand_events and "手开始" in game.hand_events[0]["text"])
            wins, ties = list(game.wins), game.ties
            # Only the current hand's cards still exist in a legacy save.
            net = [game.stacks[p] + game.contributions[p] - 1000 for p in (0, 1)]
            if game.street == "complete":
                paid = recover_contributions(game.hand_events, game.button, game.result["pot"])
                game.hand_history_complete = game.hand_history_complete and paid is not None
                if paid is not None:
                    game.hand_start_stacks = [game.stacks[p] - game.result["payouts"][p] + paid[p] for p in (0, 1)]
                record = make_record(game, recovered=True)
                game.archive.append(record)
                if len(game.result["winners"]) == 2:
                    ties -= 1
                else:
                    wins[game.result["winners"][0]] -= 1
                net = [net[p] - record["net"][p] for p in (0, 1)] if record["net"] is not None else None
            elif game.street != "ready":
                game.hand_start_stacks = [game.stacks[p] + game.contributions[p] for p in (0, 1)]
                game.hand_history_complete = recover_contributions(game.hand_events, game.button, game.pot) is not None
            if sum(wins) + ties:
                game.legacy_totals.append({"session": 1, "hands": sum(wins) + ties,
                                           "wins": wins, "ties": ties, "net": net, "big_blind": game.big_blind})
        return game
