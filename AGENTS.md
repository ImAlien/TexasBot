# Live poker play

The dealer now defaults to an automatic Bot. Inspect `opponent_mode` through `agent.py state`. If it is `bot`, do not submit manual actions or compete for the seat; the server automatically plays. Switch to chat mode only if the user asks to play against the chat assistant. The human can use `python play.py --bot` or `play-bot.cmd` for automatic play.

When the user asks to play or says “轮到你了”, use the existing dealer and the Codex seat:

```powershell
python agent.py state
python agent.py call --revision <observed-revision>
python agent.py check --revision <observed-revision>
python agent.py raise <round-total> --revision <observed-revision>
python agent.py fold --revision <observed-revision>
python agent.py allin --revision <observed-revision>
```

- During a real game, only inspect the `agent.py` view. Do not read `.runtime/game.json`, call the human `/api/state` endpoint, inspect the user's browser, or otherwise view their unrevealed cards. Do not print the agent token.
- Take your legal action, then read the returned state. If you still act first on the next street, continue until it is the user's turn or the hand ends.
- Keep your unrevealed cards out of user-facing commentary. Briefly tell the user what you did and that the table has updated.
- The page is at `http://127.0.0.1:8765`. Start `python server.py` if the dealer is not running. Existing state is restored automatically. Never reset an active user match without their request.
- `python agent.py wait --after <revision>` waits up to 25 seconds for updates. The browser does not invoke the chat automatically; users can send “轮到你了” after acting.
- When developing or doing browser QA, use a separate `--runtime .test-runtime --port 8766` so tests cannot reveal or change real-game cards.
- The human can also use `python play.py` (or `play.cmd`) for a terminal interface. It shares the existing dealer and automatically waits for your actions. During real play, do not run `play.py` yourself: it shows the human's private seat. Continue using `agent.py` only.

# Development

The user wants Codex to act as an omniscient coach when reviewing finished hands. For reviews, use `python agent.py review` (all finished hands in this match), `python agent.py review --session <match-number>`, or `python agent.py review <archive-id>`. These explicitly reveal both players' archived hole cards, including folded hands. Do not claim folded human cards are unavailable when this review view can supply them. Match resets preserve lifetime hand records; legacy hands with lost details are explicitly marked.

`python agent.py stats`, `hands <page>` and `hand <archive-id>` retain seat-filtered views. Live play still uses `agent.py state` and must not inspect an active hand's opponent cards or future deck. The Bot's strategy receives only its normal private seat view; omniscient archives are for coaching after hands finish. Prefer the review API over reading raw saves.

Python standard library only. Run `python -m unittest -v` for meaningful rule or API changes and `node --check web/app.js` for JavaScript changes. Tests use temporary saved games. Apply project text edits with `apply_patch`.

`bot.py` must remain independent of the dealer: consume only redacted seat views, own cards and public actions. Never use the real player's hidden cards, saved deck, burns, or future board cards to strengthen the bot. Keep decision diagnostics private until a hand ends. Benchmark with `benchmark_bot.py`; distinguish scripted-baseline results from human/professional/GTO claims.
