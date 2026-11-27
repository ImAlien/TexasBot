"""Codex's private live seat and explicit omniscient review of completed hands."""

import argparse
import json
from pathlib import Path
import sys
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent


def main():
    # Keep Chinese state and action logs readable through Windows tool pipes.
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Codex 德州扑克席位")
    parser.add_argument("command", choices=["state", "wait", "stats", "hands", "hand", "review", "check", "call", "fold", "raise", "allin"])
    parser.add_argument("amount", type=int, nargs="?")
    parser.add_argument("--revision", type=int, help="行动必须指定看到的状态版本")
    parser.add_argument("--after", type=int, default=-1)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--runtime", type=Path, default=ROOT / ".runtime")
    parser.add_argument("--session", type=int, help="review 指定比赛场次；不指定时复盘本场")
    args = parser.parse_args()
    try:
        token = (args.runtime / "agent.token").read_text(encoding="utf-8").strip()
        headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
        base = f"http://127.0.0.1:{args.port}/api/agent/"
        if args.command == "review":
            if (args.amount is not None and args.amount < 1) or (args.session is not None and args.session < 1):
                parser.error("存档编号和场次必须为正整数")
            query = "?view=omniscient&export=1"
            if args.amount is not None:
                query += f"&hand={args.amount}"
            else:
                query += "&scope=session"
            if args.session is not None:
                query += f"&scope=session&session={args.session}" if args.amount is not None else f"&session={args.session}"
            request = Request(base + "stats" + query, headers=headers)
        elif args.command in ("stats", "hands", "hand"):
            if args.command == "hand" and (args.amount is None or args.amount < 1):
                parser.error("复盘请指定存档编号，例如 agent.py hand 1")
            if args.command == "hands" and args.amount is not None and args.amount < 1:
                parser.error("页码必须为正整数")
            query = f"?hand={args.amount}" if args.command == "hand" else f"?offset={((args.amount or 1) - 1) * 20}"
            request = Request(base + "stats" + query, headers=headers)
        elif args.command in ("state", "wait"):
            query = f"?after={args.after}&wait=25" if args.command == "wait" else ""
            request = Request(base + "state" + query, headers=headers)
        else:
            if args.revision is None:
                parser.error("行动必须提供 --revision，避免对过期牌局操作")
            payload = {"action": args.command, "amount": args.amount, "revision": args.revision}
            request = Request(base + "action", data=json.dumps(payload).encode(), headers=headers, method="POST")
        with urlopen(request, timeout=30) as response:
            print(json.dumps(json.load(response), ensure_ascii=False, indent=2))
    except HTTPError as error:
        print(error.read().decode("utf-8"))
        raise SystemExit(1)
    except (URLError, OSError) as error:
        print(f"连接发牌器失败，请先启动 server.py。{error}")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
