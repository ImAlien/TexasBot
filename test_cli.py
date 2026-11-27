from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.request import Request, urlopen

from play import DealerError, PlayerClient, connect, parse_command, render_state, run_interactive
from poker import PokerGame
from server import make_server

ROOT = Path(__file__).resolve().parent


class CommandTests(unittest.TestCase):
    def test_chinese_english_and_empty_commands(self):
        for text, expected in [
            ("", ("state", None)), ("加注 60", ("raise", 60)),
            ("RAISE 60", ("raise", 60)), ("跟注", ("call", None)),
            ("全押", ("allin", None)), ("下一手", ("start", None)),
            ("退出", ("quit", None)), ("check", ("check", None)),
        ]:
            with self.subTest(text=text):
                self.assertEqual(parse_command(text), expected)

    def test_bad_commands_rejected(self):
        for text in ("raise", "raise 1.5", "raise -10", "raise 0", "raise ten", "call 5", "raise 20 30", "unknown"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_command(text)

    def test_renderer_hides_opponent_before_showdown(self):
        game = PokerGame()
        game.start()
        game.holes = [["2d", "3d"], ["As", "Ks"]]
        state = game.view(0)
        state["players"][1]["cards"] = ["As", "Ks"]
        rendered = render_state(state)
        self.assertIn("[♦2] [♦3]", rendered)
        self.assertIn("[??] [??]", rendered)
        self.assertNotIn("[♠A]", rendered)
        game.act(0, "fold")
        state = game.view(0)
        state["players"][1]["cards"] = ["As", "Ks"]
        self.assertNotIn("[♠A]", render_state(state))

    def test_renderer_reveals_showdown_and_best_five(self):
        game = PokerGame()
        game.start()
        game.holes = [["2d", "3d"], ["As", "Ks"]]
        game.act(0, "call")
        game.board = ["Qs", "Js", "Ts", "5h", "6h"]
        game._showdown()
        rendered = render_state(game.view(0))
        self.assertIn("[♠A] [♠K]", rendered)
        self.assertIn("Codex的最佳五张", rendered)
        self.assertIn("同花顺", rendered)


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.server = make_server(0, self.temp.name)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.client = PlayerClient(self.server.server_port)
        self.token = (Path(self.temp.name) / "agent.token").read_text()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.temp.cleanup()

    def agent_request(self, path, payload=None):
        request = Request(
            self.client.base + "/api/agent/" + path,
            data=None if payload is None else json.dumps(payload).encode(),
            headers={"Content-Type": "application/json", "Authorization": "Bearer " + self.token},
        )
        with urlopen(request, timeout=5) as response:
            return json.load(response)

    def cli(self, *args, input_text=None):
        return subprocess.run(
            [sys.executable, str(ROOT / "play.py"), "--no-start", "--port", str(self.client.port), *args],
            input=input_text, capture_output=True, text=True, encoding="utf-8", timeout=12,
        )

    def test_single_commands_and_invalid_raise(self):
        started = self.cli("start")
        self.assertEqual(started.returncode, 0, started.stderr)
        self.assertIn("[??] [??]", started.stdout)
        self.assertIn("轮到你", started.stdout)
        invalid = self.cli("raise", "19")
        self.assertEqual(invalid.returncode, 1)
        self.assertEqual(self.client.state()["revision"], 1)
        raised = self.cli("raise", "30", "--revision", "1")
        self.assertEqual(raised.returncode, 0, raised.stderr)
        self.assertEqual(self.client.state()["players"][0]["bet"], 30)
        stale = self.cli("fold", "--revision", "1")
        self.assertEqual(stale.returncode, 1)
        self.assertEqual(self.client.state()["revision"], 2)

    def test_wait_wakes_when_agent_acts(self):
        state = self.client.act("start", 0)
        state = self.client.act("call", state["revision"])
        results = []
        waiter = threading.Thread(target=lambda: results.append(self.client.wait(state["revision"])), daemon=True)
        waiter.start()
        self.agent_request("action", {"revision": state["revision"], "action": "check"})
        waiter.join(timeout=3)
        self.assertFalse(waiter.is_alive())
        self.assertEqual(results[0]["street"], "flop")
        self.assertEqual(results[0]["players"][1]["cards"], [])

    def test_interactive_full_hand_with_live_opponent(self):
        errors = []

        def opponent():
            try:
                state = self.agent_request("state")
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline and state["street"] != "complete":
                    if state["actor"] == 1:
                        action = "check" if state["legal"]["can_check"] else "call"
                        state = self.agent_request("action", {"revision": state["revision"], "action": action})
                    else:
                        state = self.agent_request(f"state?after={state['revision']}&wait=0.2")
            except Exception as error:
                errors.append(error)

        worker = threading.Thread(target=opponent, daemon=True)
        worker.start()
        try:
            result = self.cli(input_text="发牌\n跟注\n过牌\n过牌\n过牌\n退出\n")
        finally:
            worker.join(timeout=11)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("轮到 Codex", result.stdout)
        self.assertIn("最佳五张", result.stdout)
        self.assertIn("牌局保留", result.stdout)
        state = self.client.state()
        self.assertEqual(state["street"], "complete")
        self.assertEqual(sum(player["stack"] for player in state["players"]), 2000)

    def test_interactive_stale_action_is_not_retried(self):
        state = self.client.state()
        answers = iter(["start", "quit"])

        def read_input(_prompt):
            answer = next(answers)
            if answer == "start":
                self.client.act("start", state["revision"])
            return answer

        output = io.StringIO()
        with redirect_stdout(output):
            run_interactive(self.client, state, read_input)
        self.assertIn("操作未执行", output.getvalue())
        self.assertEqual(self.client.state()["revision"], 1)

    def test_reset_requires_confirmation_and_quit_keeps_state(self):
        self.client.act("start", 0)
        self.client.act("fold", 1)
        before = self.client.state()
        refused = self.cli("reset")
        self.assertEqual(refused.returncode, 1)
        self.assertEqual(self.client.state(), before)
        answers = iter(["reset", "no", "quit"])
        with redirect_stdout(io.StringIO()):
            run_interactive(self.client, before, lambda _prompt: next(answers))
        self.assertEqual(self.client.state(), before)
        self.assertEqual(self.cli("reset", "--yes").returncode, 0)
        self.assertEqual(self.client.state()["street"], "ready")

    def test_failed_duplicate_server_does_not_rotate_token(self):
        with self.assertRaises(OSError):
            duplicate = make_server(self.client.port, self.temp.name)
            duplicate.server_close()
        self.assertEqual((Path(self.temp.name) / "agent.token").read_text(), self.token)
        self.assertEqual(self.agent_request("state")["viewer"], 1)

    def test_connect_reuses_existing_service(self):
        with patch("play.subprocess.Popen") as spawn:
            self.assertEqual(connect(self.client, self.temp.name)["revision"], 0)
            spawn.assert_not_called()


class LaunchTests(unittest.TestCase):
    def test_autostart_uses_requested_runtime_and_reuses_service(self):
        with tempfile.TemporaryDirectory() as runtime:
            with socket.socket() as reservation:
                reservation.bind(("127.0.0.1", 0))
                port = reservation.getsockname()[1]
            processes = []
            real_popen = subprocess.Popen

            def track(*args, **kwargs):
                process = real_popen(*args, **kwargs)
                processes.append(process)
                return process

            try:
                with patch("play.subprocess.Popen", side_effect=track):
                    client = PlayerClient(port)
                    self.assertEqual(connect(client, runtime)["viewer"], 0)
                    self.assertTrue((Path(runtime) / "agent.token").exists())
                    state = client.act("start", 0)
                    self.assertEqual(connect(client, runtime)["revision"], state["revision"])
                    self.assertEqual(len(processes), 1)
            finally:
                for process in processes:
                    if process.poll() is None:
                        process.terminate()
                    process.wait(timeout=5)


if __name__ == "__main__":
    unittest.main(verbosity=2)
