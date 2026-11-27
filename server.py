"""Local dealer. Browser sees player 0; the authenticated CLI sees player 1."""

import argparse
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import socket
import threading
import time
from urllib.parse import parse_qs, urlparse

from poker import PokerGame
from bot import OpponentProfile, StrongBot
from hand_history import seat_record, summarize

ROOT = Path(__file__).resolve().parent


class Dealer:
    def __init__(self, runtime, opponent="chat", simulations=2400):
        self.runtime = Path(runtime)
        self.runtime.mkdir(parents=True, exist_ok=True)
        self.file = self.runtime / "game.json"
        self.game = PokerGame.restore(json.loads(self.file.read_text(encoding="utf-8"))) if self.file.exists() else PokerGame()
        self.token = secrets.token_urlsafe(32)
        (self.runtime / "agent.token").write_text(self.token, encoding="utf-8")
        self.condition = threading.Condition()
        if opponent not in ("chat", "bot"):
            raise ValueError("对手模式必须是 chat 或 bot")
        self.opponent = opponent
        self.bot_status = "ready" if opponent == "bot" else "off"
        self.stopping = False
        self.worker = None
        self.profile_file = self.runtime / "bot-profile.json"
        try:
            profile = OpponentProfile(**json.loads(self.profile_file.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            profile = OpponentProfile()
        self.bot = StrongBot(simulations=simulations, profile=profile)

    def view(self, player):
        state = self.game.view(player)
        state["opponent_mode"] = self.opponent
        state["bot_status"] = self.bot_status
        state["bot_samples"] = self.bot.simulations
        state["bot_observed_hands"] = self.bot.profile.hands
        state["players"][1]["name"] = "Codex Bot" if self.opponent == "bot" else "Codex"
        return state

    def start_worker(self):
        self.worker = threading.Thread(target=self.bot_loop, daemon=True, name="poker-bot")
        self.worker.start()

    def statistics(self, player, scope="all", offset=0, limit=20, hand=None, export=False, view="seat", session=None):
        if view not in ("seat", "omniscient"):
            raise ValueError("无效复盘视角")
        records = self.game.archive
        legacy = self.game.legacy_totals
        session = self.game.session_number if session is None else session
        if scope == "session":
            records = [r for r in records if r["session"] == session]
            legacy = [r for r in legacy if r["session"] == session]
        summary = summarize(records, legacy)
        selected = list(reversed(records))
        if hand is not None:
            selected = [r for r in selected if r["id"] == hand]
        elif not export:
            selected = selected[offset:offset + limit]
        return {"revision": self.game.revision, "viewer": player, "scope": scope,
                "session": session, "summary": summary, "view": view,
                "offset": offset, "limit": limit,
                # The archive contains completed hands only. Never add live
                # holes, future board cards or the saved deck to review views.
                "hands": [seat_record(r, player, view == "omniscient") for r in selected]}

    def close(self):
        with self.condition:
            self.stopping = True
            self.condition.notify_all()
        if self.worker is not None:
            self.worker.join(timeout=10)

    def save_profile(self):
        try:
            temporary = self.profile_file.with_suffix(".tmp")
            temporary.write_text(json.dumps(self.bot.profile.dump()), encoding="utf-8")
            os.replace(temporary, self.profile_file)
        except OSError:
            pass  # Optional learning statistics must never invalidate chip accounting.

    def bot_loop(self):
        failed_revision = None
        while True:
            with self.condition:
                if self.stopping:
                    return
                # Learning uses only public actions, never the saved deck or holes.
                if self.bot.profile.observe(self.game.view(1)):
                    self.save_profile()
                if self.opponent != "bot" or self.game.actor != 1 or self.game.revision == failed_revision:
                    self.condition.wait(timeout=.5)
                    continue
                # JSON-copy the redacted seat: the strategy owns no live game reference.
                snapshot = json.loads(json.dumps(self.game.view(1)))
                self.bot_status = "thinking"
            try:
                decision = self.bot.decide(snapshot)
            except Exception:
                with self.condition:
                    failed_revision = snapshot["revision"]
                    self.bot_status = "error" if self.opponent == "bot" else "off"
                    self.condition.notify_all()
                continue
            with self.condition:
                if self.stopping:
                    return
                if self.opponent != "bot" or self.game.revision != snapshot["revision"] or self.game.actor != 1:
                    self.bot_status = "ready" if self.opponent == "bot" else "off"
                    continue
                previous = json.loads(json.dumps(self.game.dump()))
                try:
                    self.game.act(1, decision.action, decision.amount)
                    self.save()
                    self.bot_status = "ready"
                except (ValueError, OSError):
                    self.game = PokerGame.restore(previous)
                    failed_revision = snapshot["revision"]
                    self.bot_status = "error"
                self.condition.notify_all()

    def save(self):
        temporary = self.file.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.game.dump(), ensure_ascii=False), encoding="utf-8")
        os.replace(temporary, self.file)


class Handler(BaseHTTPRequestHandler):
    def __init__(self, *args, dealer, **kwargs):
        self.dealer = dealer
        super().__init__(*args, **kwargs)

    def log_message(self, *_args):
        pass

    def send_data(self, status, data, content_type="application/json; charset=utf-8"):
        if not isinstance(data, bytes):
            data = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'")
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def allowed(self):
        port = self.server.server_port
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if self.headers.get("Host") not in hosts:
            self.send_data(403, {"error": "只接受本机访问"})
            return False
        origin = self.headers.get("Origin")
        if origin and origin not in {"http://" + h for h in hosts}:
            self.send_data(403, {"error": "不允许跨站请求"})
            return False
        if self.path.startswith("/api/agent/"):
            value = self.headers.get("Authorization", "")
            if not secrets.compare_digest(value, "Bearer " + self.dealer.token):
                self.send_data(401, {"error": "需要对手接口凭据"})
                return False
        return True

    def do_GET(self):
        if not self.allowed():
            return
        parsed = urlparse(self.path)
        if parsed.path in ("/api/stats", "/api/agent/stats"):
            viewer = 1 if parsed.path.startswith("/api/agent/") else 0
            query = parse_qs(parsed.query)
            try:
                scope = query.get("scope", ["all"])[0]
                offset = int(query.get("offset", ["0"])[0])
                limit = int(query.get("limit", ["20"])[0])
                hand = int(query["hand"][0]) if "hand" in query else None
                view = query.get("view", ["seat"])[0]
                session = int(query["session"][0]) if "session" in query else None
                if scope not in ("all", "session") or offset < 0 or not 1 <= limit <= 100 or (hand is not None and hand < 1) or view not in ("seat", "omniscient") or (session is not None and session < 1):
                    raise ValueError()
            except ValueError:
                self.send_data(400, {"error": "无效统计查询参数"})
                return
            with self.dealer.condition:
                self.send_data(200, self.dealer.statistics(viewer, scope, offset, limit, hand, query.get("export") == ["1"], view, session))
            return
        if parsed.path in ("/api/state", "/api/agent/state"):
            viewer = 1 if parsed.path.startswith("/api/agent/") else 0
            query = parse_qs(parsed.query)
            try:
                after = int(query.get("after", ["-1"])[0])
                wait = max(0, min(25, float(query.get("wait", ["0"])[0])))
            except ValueError:
                self.send_data(400, {"error": "无效查询参数"})
                return
            with self.dealer.condition:
                deadline = time.monotonic() + wait
                while self.dealer.game.revision == after and self.dealer.bot_status != "error" and time.monotonic() < deadline:
                    self.dealer.condition.wait(max(0, deadline - time.monotonic()))
                state = self.dealer.view(viewer)
                self.send_data(200, state)
            return
        assets = {"/": ("index.html", "text/html; charset=utf-8"), "/app.js": ("app.js", "text/javascript; charset=utf-8"), "/style.css": ("style.css", "text/css; charset=utf-8"), "/favicon.svg": ("favicon.svg", "image/svg+xml")}
        asset = assets.get(parsed.path)
        if not asset:
            self.send_data(404, {"error": "页面不存在"})
            return
        self.send_data(200, (ROOT / "web" / asset[0]).read_bytes(), asset[1])

    def do_POST(self):
        if not self.allowed():
            return
        path = urlparse(self.path).path
        if path not in ("/api/start", "/api/reset", "/api/action", "/api/agent/action", "/api/opponent"):
            self.send_data(404, {"error": "接口不存在"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 4096:
                raise ValueError("请求大小无效")
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise ValueError("请求必须为 JSON 对象")
        except (ValueError, UnicodeError):
            self.send_data(400, {"error": "请求格式错误"})
            return
        viewer = 1 if path.startswith("/api/agent/") else 0
        with self.dealer.condition:
            game = self.dealer.game
            if type(body.get("revision")) is not int or body["revision"] != game.revision:
                self.send_data(409, {"error": "牌局已更新，请按最新状态操作"})
                return
            previous = json.loads(json.dumps(game.dump()))
            previous_mode = self.dealer.opponent
            previous_status = self.dealer.bot_status
            previous_profile = self.dealer.bot.profile
            try:
                if path == "/api/agent/action" and self.dealer.opponent == "bot":
                    raise ValueError("自动 Bot 正在控制对手席位，请先切换为 chat 模式")
                if path == "/api/opponent":
                    mode = body.get("mode")
                    if mode not in ("bot", "chat"):
                        raise ValueError("对手模式必须是 bot 或 chat")
                    self.dealer.opponent = mode
                    self.dealer.bot_status = "ready" if mode == "bot" else "off"
                    game.revision += 1
                elif path == "/api/start":
                    game.start()
                elif path == "/api/reset":
                    if game.street not in ("ready", "complete"):
                        raise ValueError("请完成当前手牌后再重新开始比赛")
                    self.dealer.game = game.new_match()
                    self.dealer.bot.profile = OpponentProfile()
                else:
                    game.act(viewer, body.get("action"), body.get("amount"))
                self.dealer.save()
                if path == "/api/reset":
                    self.dealer.save_profile()
            except ValueError as error:
                self.dealer.game = PokerGame.restore(previous)
                self.dealer.opponent = previous_mode
                self.dealer.bot_status = previous_status
                self.dealer.bot.profile = previous_profile
                self.send_data(400, {"error": str(error)})
                return
            except OSError:
                self.dealer.game = PokerGame.restore(previous)
                self.dealer.opponent = previous_mode
                self.dealer.bot_status = previous_status
                self.dealer.bot.profile = previous_profile
                self.send_data(500, {"error": "保存牌局失败，本次操作未生效"})
                return
            self.dealer.condition.notify_all()
            self.send_data(200, self.dealer.view(viewer))


class DealerHTTPServer(ThreadingHTTPServer):
    # Windows SO_REUSEADDR can allow two listeners to claim the same port.
    # Exclusive ownership prevents a second launch from stealing a live seat.
    allow_reuse_address = not hasattr(socket, "SO_EXCLUSIVEADDRUSE")

    def server_close(self):
        if hasattr(self, "dealer"):
            self.dealer.close()
        super().server_close()

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def make_server(port=8765, runtime=ROOT / ".runtime", opponent="chat", simulations=2400):
    # Bind before opening state or rotating credentials. A second launcher
    # must not change the token of a dealer already using this port.
    server = DealerHTTPServer(("127.0.0.1", port), Handler)
    try:
        server.dealer = Dealer(runtime, opponent, simulations)
        server.RequestHandlerClass = partial(Handler, dealer=server.dealer)
        server.dealer.start_worker()
    except BaseException:
        server.server_close()
        raise
    return server


def main():
    parser = argparse.ArgumentParser(description="启动德州扑克本地发牌器")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--runtime", type=Path, default=ROOT / ".runtime")
    parser.add_argument("--opponent", choices=("bot", "chat"), default="bot")
    parser.add_argument("--simulations", type=int, default=2400, help="每次决策的模拟次数（河牌完整枚举）")
    args = parser.parse_args()
    if not 40 <= args.simulations <= 20000:
        parser.error("模拟次数必须在 40–20000 之间")
    server = make_server(args.port, args.runtime, args.opponent, args.simulations)
    print(f"Dealer ready: http://127.0.0.1:{server.server_port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
