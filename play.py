"""Human terminal seat for the local dealer; never reads private dealer files."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent
SUITS = {"s": "♠", "h": "♥", "d": "♦", "c": "♣"}
ALIASES = {
    "发牌": "start", "开局": "start", "下一手": "start", "deal": "start", "next": "start",
    "过牌": "check", "跟注": "call", "加注": "raise", "下注": "raise",
    "弃牌": "fold", "全押": "allin", "all-in": "allin",
    "状态": "state", "刷新": "state", "s": "state",
    "记录": "log", "帮助": "help", "?": "help",
    "重开": "reset", "退出": "quit", "q": "quit", "exit": "quit",
    "自动": "bot", "聊天": "chat",
    "统计": "stats", "牌谱": "hands", "复盘": "hand", "全知": "review",
}
COMMANDS = {"start", "check", "call", "raise", "fold", "allin", "state", "log", "help", "reset", "quit", "bot", "chat", "stats", "hands", "hand", "review"}
HELP = """命令（中文、英文均可）：
  发牌 / start       开始第一手或下一手
  过牌 / check       无需跟注时过牌
  跟注 / call        跟上当前下注，不足时全押跟注
  加注 60 / raise 60 本轮累计下注到 60，包含本轮已投入筹码
  全押 / allin       投入所有剩余筹码
  弃牌 / fold        放弃本手
  状态 / state       刷新牌桌（直接回车也可以）
  记录 / log         查看操作记录
  统计 / stats       查看历次比赛的累计统计
  牌谱 / hands [页码] 查看已结束手牌，每页 20 手
  复盘 1 / hand 1    查看存档编号 1 的完整行动
  全知 / review [编号] 查看本场或指定存档的双方底牌及行动（仅已结束手牌）
  重开 / reset       本手结束后重置比赛，需要确认
  帮助 / help        显示命令
  退出 / quit        只退出终端，不弃牌、不重置比赛
  自动 / bot         切换为自动 Bot 对手
  聊天 / chat        切换为聊天中的 Codex 对手

自动 Bot 会自行行动，终端自动更新。聊天模式下才需要发送“轮到你了”。
随时可用 Ctrl+C 退出终端；发牌服务继续运行，重新进入可接着玩。"""


class DealerError(Exception):
    """A rejected action or an incompatible local service."""


class ConnectionLost(Exception):
    """The local dealer could not be reached."""


class PlayerClient:
    def __init__(self, port=8765):
        self.port = port
        self.base = f"http://127.0.0.1:{port}"

    def request(self, path, payload=None):
        request = Request(
            self.base + path,
            data=None if payload is None else json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urlopen(request, timeout=30) as response:
                state = json.load(response)
        except HTTPError as error:
            try:
                message = json.loads(error.read().decode("utf-8")).get("error", f"HTTP {error.code}")
            except (ValueError, UnicodeError, AttributeError):
                message = f"HTTP {error.code}"
            raise DealerError(message) from error
        except (URLError, OSError) as error:
            raise ConnectionLost(f"无法连接 {self.base}，请确认发牌服务正在运行。") from error
        except (ValueError, UnicodeError) as error:
            raise DealerError("此端口没有返回有效牌局，请检查 --port。") from error
        required = ("summary", "hands") if path.startswith("/api/stats") else ("players",)
        if not isinstance(state, dict) or state.get("viewer") != 0 or "revision" not in state or any(key not in state for key in required):
            raise DealerError("此端口没有返回玩家席位，请检查 --port。")
        return state

    def state(self):
        return self.request("/api/state")

    def wait(self, revision):
        return self.request(f"/api/state?after={revision}&wait=25")

    def statistics(self, command="stats", amount=None):
        if command == "review":
            query = f"hand={amount}" if amount is not None else "scope=session&export=1"
            return self.request("/api/stats?view=omniscient&" + query)
        query = f"hand={amount}" if command == "hand" else f"offset={((amount or 1) - 1) * 20}"
        return self.request("/api/stats?" + query)

    def act(self, command, revision, amount=None):
        if command in ("bot", "chat"):
            return self.request("/api/opponent", {"revision": revision, "mode": command})
        if command in ("start", "reset"):
            return self.request(f"/api/{command}", {"revision": revision})
        return self.request("/api/action", {"revision": revision, "action": command, "amount": amount})


def connect(client, runtime, auto_start=True):
    try:
        return client.state()
    except ConnectionLost:
        if not auto_start:
            raise
    runtime = Path(runtime).resolve()
    runtime.mkdir(parents=True, exist_ok=True)
    log_path = runtime / "server.log"
    options = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {"start_new_session": True}
    with log_path.open("ab") as log:
        process = subprocess.Popen(
            [sys.executable, str(ROOT / "server.py"), "--port", str(client.port), "--runtime", str(runtime)],
            cwd=ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=log, **options,
        )
    deadline = time.monotonic() + 6
    try:
        while time.monotonic() < deadline:
            try:
                return client.state()
            except ConnectionLost:
                if process.poll() is not None:
                    break
                time.sleep(0.1)
    except BaseException:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=5)
        raise
    if process.poll() is None:
        process.terminate()
        process.wait(timeout=5)
    raise ConnectionLost(f"发牌服务未能启动，请查看日志：{log_path}")


def parse_command(line):
    parts = line.strip().lower().split()
    if not parts:
        return "state", None
    command = ALIASES.get(parts[0], parts[0])
    if command not in COMMANDS:
        raise ValueError("不认识这个命令，输入 help 查看用法。")
    if command in ("hand", "hands", "review"):
        if command == "review" and len(parts) == 1:
            return command, None
        if command == "hands" and len(parts) == 1:
            return command, 1
        if len(parts) != 2 or not parts[1].isdigit() or int(parts[1]) < 1:
            raise ValueError("请指定正整数：牌谱 2（页码）或复盘 1（存档编号）。")
        return command, int(parts[1])
    if command == "raise":
        if len(parts) != 2:
            raise ValueError("请指定本轮总下注额，例如：raise 60 或 加注 60。")
        try:
            amount = int(parts[1])
        except ValueError as error:
            raise ValueError("加注金额必须是正整数。") from error
        if amount <= 0:
            raise ValueError("加注金额必须是正整数。")
        return command, amount
    if len(parts) != 1:
        raise ValueError(f"{command} 不需要额外参数。")
    return command, None


def cards_text(cards, count=0):
    if not cards:
        return " ".join("[??]" for _ in range(count)) if count else "（未发牌）"
    return " ".join(f"[{SUITS[card[1]]}{'10' if card[0] == 'T' else card[0]}]" for card in cards)


def render_state(state):
    you, opponent = state["players"]
    opponent_name = opponent.get("name", "Codex")
    # Defense in depth: do not render opponent cards before a showdown,
    # even if a caller accidentally passes a less restricted state object.
    result = state["result"]
    revealed = result is not None and result["reason"] == "showdown"
    opponent_cards = opponent["cards"] if revealed else []
    pot = result["pot"] if result else state["pot"]
    lines = [
        "", "=" * 58,
        f"对坐 | 第 {state['hand_number']} 手 | {state['street_label']} | 盲注 {state['small_blind']}/{state['big_blind']} | 版本 {state['revision']}",
        f"{opponent_name}{' [庄家]' if opponent['button'] and state['hand_number'] else ''}  筹码 {opponent['stack']:,}  本轮已下注 {opponent['bet']:,}",
        f"对手底牌：{cards_text(opponent_cards, opponent['card_count'])}",
        f"公共牌：  {cards_text(state['board'])}",
        f"{'已结算底池' if result else '底池'}：{pot:,}",
        f"你{' [庄家]' if you['button'] and state['hand_number'] else ''}     筹码 {you['stack']:,}  本轮已下注 {you['bet']:,}",
        f"你的底牌：{cards_text(you['cards'])}",
        f"战绩：你 {state['wins'][0]} 胜 / Codex {state['wins'][1]} 胜 / {state['ties']} 平",
    ]
    if result:
        lines.append(result["summary"])
        if revealed:
            for name, hand in zip(("你", "Codex"), result["hands"]):
                lines.append(f"{name}的最佳五张：{cards_text(hand['cards'])} · {hand['name']}")
    lines.append("-" * 58)
    if state["match_over"]:
        lines.append("比赛结束。输入 reset 重新开始，或 quit 退出。")
    elif state["street"] in ("ready", "complete"):
        lines.append("输入 start 发牌，help 查看命令，quit 退出。")
    elif state["actor"] == 1:
        if state.get("bot_status") == "error":
            lines.append("Bot 暂停：输入 bot 重试，或 chat 切换聊天对手。")
        elif state.get("opponent_mode") == "bot":
            lines.append("轮到 Codex Bot，正在自动思考。无需回到聊天，Ctrl+C 可退出。")
        else:
            lines.append("轮到 Codex。回到聊天说“轮到你了”；终端自动等待更新，Ctrl+C 可退出。")
    else:
        legal = state["legal"]
        choices = ["check 过牌" if legal["can_check"] else f"call 跟注 {legal['call']:,}", "fold 弃牌"]
        if legal["can_raise"]:
            if legal["all_in_only"]:
                choices.append(f"allin 全押到 {legal['max_raise_to']:,}")
            else:
                choices.append(f"raise 金额（{legal['min_raise_to']:,}–{legal['max_raise_to']:,}）")
                choices.append("allin 全押")
        lines.append("轮到你：" + " | ".join(choices))
    return "\n".join(lines)


def show_history(state):
    if not state["history"]:
        print("还没有牌局记录。")
    for event in state["history"]:
        print(f"第 {event['hand']} 手 · {event['text']}")


def render_statistics(data, command="stats"):
    summary = data["summary"]
    lines = [f"累计 {summary['hands']} 手 · 有牌谱 {summary['recorded_hands']} 手 · 完整行动 {summary['complete_hands']} 手"]
    if data.get("view") == "omniscient":
        lines.append("上帝视角：已结束手牌展示双方底牌，包括弃牌。")
    if summary["missing_hands"]:
        lines.append(f"旧版有 {summary['missing_hands']} 手仅保留汇总，已覆盖的牌谱无法恢复。")
    percent = lambda value: "—" if value is None else f"{value:.1f}%"
    if command == "stats":
        for name, player in zip(("你", "对手"), summary["players"]):
            rate = "—" if player["bb_per_100"] is None else f"{player['bb_per_100']:+.1f}"
            lines.append(f"{name}：{player['wins']} 胜 / {player['losses']} 负 / {player['ties']} 平 · 净收益 {player['net']:+,}（{player['net_hands']} 手）· {rate} bb/100")
            lines.append(f"  入池率 VPIP {percent(player['vpip'])} · 翻前加注率 PFR {percent(player['pfr'])}（样本 {player['action_hands']} 手）· 摊牌 {player['showdowns']} 次 / 独赢 {player['showdown_wins']} 次")
        lines.append("仅统计已结束手牌；盲注不算主动入池；平局不计胜率。重开比赛保留累计记录。")
    else:
        if not data["hands"]:
            lines.append("没有对应的已结束手牌。")
        for record in data["hands"]:
            net = "未知" if record["net"] is None else f"{record['net'][0]:+,}"
            lines.append(f"存档 #{record['id']} · 第 {record['session']} 场 / 第 {record['hand_number']} 手 · 你的净收益 {net} · {record['result']['summary']}")
            lines.append(f"  你 {cards_text(record['cards'][0], 2)} / 对手 {cards_text(record['cards'][1], 2)} · 公共牌 {cards_text(record['board'])}")
            if not record["complete"]:
                lines.append("  旧版恢复记录，行动可能不完整。")
            if command in ("hand", "review"):
                lines.extend("  " + event["text"] for event in record["history"])
        if command == "hands":
            lines.append("使用 hands 2 查看下一页，hand <存档编号> 查看完整行动。")
    return "\n".join(lines)


def run_interactive(client, state, read_input=input):
    print("对坐 · 命令行玩家席位\n自动 Bot / 聊天对手均可使用。输入 help 查看命令。")
    displayed = None
    while True:
        version = (state["revision"], state.get("bot_status"))
        if displayed != version:
            print(render_state(state), flush=True)
            displayed = version
        if state["actor"] == 1 and state.get("bot_status") != "error":
            state = client.wait(state["revision"])
            continue
        try:
            command, amount = parse_command(read_input("你 > "))
            if command == "quit":
                return
            if command == "help":
                print(HELP)
            elif command == "log":
                show_history(state)
            elif command in ("stats", "hands", "hand", "review"):
                print(render_statistics(client.statistics(command, amount), command))
            elif command == "state":
                state = client.state()
                displayed = None
            else:
                if command == "reset":
                    if state["street"] not in ("ready", "complete"):
                        print("请完成当前手牌后再重开。")
                        continue
                    answer = read_input("双方恢复 1,000 筹码？累计统计和牌谱会保留。输入 yes 确认：").strip().lower()
                    if answer not in ("yes", "是", "确认"):
                        print("已取消重开。")
                        continue
                state = client.act(command, state["revision"], amount)
        except ValueError as error:
            print(f"提示：{error}")
        except DealerError as error:
            print(f"操作未执行：{error}")
            # Never retry a rejected bet against a newer version automatically.
            state = client.state()
            displayed = None


def main(argv=None):
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="对坐：命令行与 Codex 对战。无子命令时进入交互模式。", epilog="示例：python play.py；python play.py raise 60；python play.py --port 8766 --runtime .test-runtime")
    parser.add_argument("command", nargs="?", help="可选的一次性操作，如 state、start、call、raise 60")
    parser.add_argument("amount", nargs="?")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--runtime", type=Path, default=ROOT / ".runtime", help="自动启动服务时使用的存档目录")
    parser.add_argument("--no-start", action="store_true", help="只连接已有服务，不自动启动")
    parser.add_argument("--revision", type=int, help="一次性操作使用的预期版本，不匹配时拒绝操作")
    parser.add_argument("--yes", action="store_true", help="确认一次性 reset 命令")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--bot", action="store_true", help="连接后启用自动 Bot")
    modes.add_argument("--chat", action="store_true", help="连接后切换聊天对手")
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error("端口必须在 1–65535 之间")
    try:
        parsed = parse_command(" ".join(value for value in (args.command, args.amount) if value)) if args.command else None
        if parsed and parsed[0] in ("help", "quit"):
            if parsed[0] == "help":
                print(HELP)
            return 0
        if parsed and parsed[0] == "reset" and not args.yes:
            raise ValueError("一次性重开需要显式确认：python play.py reset --yes")
        client = PlayerClient(args.port)
        state = connect(client, args.runtime, not args.no_start)
        desired_mode = "bot" if args.bot else "chat" if args.chat else None
        if desired_mode and state.get("opponent_mode") != desired_mode:
            state = client.act(desired_mode, state["revision"])
        if parsed is None:
            run_interactive(client, state)
            print("已退出玩家终端，牌局保留，发牌服务继续运行。")
        else:
            command, amount = parsed
            if command == "log":
                show_history(state)
            elif command in ("stats", "hands", "hand", "review"):
                print(render_statistics(client.statistics(command, amount), command))
            else:
                if command != "state":
                    revision = state["revision"] if args.revision is None else args.revision
                    state = client.act(command, revision, amount)
                print(render_state(state))
        return 0
    except (EOFError, KeyboardInterrupt):
        print("\n已退出玩家终端，牌局保留。")
        return 0
    except (ValueError, DealerError, ConnectionLost, OSError) as error:
        print(f"错误：{error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
