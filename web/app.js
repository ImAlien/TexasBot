"use strict";

const $ = (id) => document.getElementById(id);
const format = (number) => number.toLocaleString("zh-CN");
const suits = {s: "♠", h: "♥", d: "♦", c: "♣"};
let state = null;
let busy = false;
let connected = false;
let amountRevision = -1;

function card(code, hidden = false) {
  const element = document.createElement("div");
  element.className = "card";
  if (hidden) {
    element.classList.add("back");
    element.setAttribute("aria-label", "未公开的底牌");
  } else if (!code) {
    element.classList.add("empty");
    element.textContent = "♠";
    element.setAttribute("aria-label", "尚未发牌");
  } else {
    if (code[1] === "h" || code[1] === "d") element.classList.add("red");
    const rank = code[0] === "T" ? "10" : code[0];
    const suit = suits[code[1]];
    element.setAttribute("aria-label", `${suit}${rank}`);
    for (const [className, text] of [["card-rank", rank], ["card-small-suit", suit], ["card-large-suit", suit]]) {
      const span = document.createElement("span");
      span.className = className;
      span.textContent = text;
      element.append(span);
    }
  }
  return element;
}

function drawCards(id, cards, count, hidden = false) {
  const container = $(id);
  const key = JSON.stringify([cards, count, hidden]);
  if (container.dataset.cards === key) return;
  container.dataset.cards = key;
  container.replaceChildren(...Array.from({length: count}, (_, index) => card(cards[index], hidden)));
}

function connection(ok) {
  connected = ok;
  $("connection").textContent = ok ? "本机牌局已连接" : "正在重新连接";
  $("connection-dot").classList.toggle("connected", ok);
  if (state) controls();
}

function render(next) {
  if (state && next.revision < state.revision) return;
  state = next;
  const human = state.players[0];
  const opponent = state.players[1];
  const automatic = state.opponent_mode === "bot";
  $("opponent-name").textContent = opponent.name;
  $("opponent-mode").textContent = automatic ? "自动 Bot · 进阶" : "聊天对手";
  $("mode-button").textContent = automatic ? "切换为聊天对手" : "启用自动 Bot";
  $("wait-title").textContent = automatic ? "Bot 正在思考" : "Codex 的回合";
  $("wait-detail").textContent = automatic ? "正在评估牌面和下注，行动后自动更新。" : "回到聊天告诉我「轮到你了」，我就会读取牌局并行动。";
  $("copy-button").hidden = automatic;
  $("opponent-note-title").textContent = automatic ? "自动对手，随时开打" : "对手就是聊天中的我";
  $("opponent-note").textContent = automatic ? "根据公开下注估算你的范围，比较多种下注选择。只看自己的底牌，摊牌前看不到你的牌。" : "你在这里下注，我在聊天中行动。发牌器为双方保管底牌，摊牌前互不可见。";
  $("hand-counter").textContent = state.hand_number ? `第 ${String(state.hand_number).padStart(2, "0")} 手 · ${state.street_label}` : "准备就绪";
  $("human-stack").textContent = format(human.stack);
  $("opponent-stack").textContent = format(opponent.stack);
  $("pot").textContent = format(state.result ? state.result.pot : state.pot);
  $("your-wins").textContent = state.wins[0];
  $("codex-wins").textContent = state.wins[1];
  $("ties").textContent = `${state.ties} 手平局`;
  for (const [prefix, player] of [["human", human], ["opponent", opponent]]) {
    $(prefix + "-dealer").hidden = !state.hand_number || !player.button;
    $(prefix + "-seat").classList.toggle("active", state.actor === player.id);
    $(prefix + "-bet").hidden = !player.bet;
    $(prefix + "-bet").textContent = format(player.bet);
    $(prefix + "-status").textContent = state.actor === player.id ? "行动中" : state.street === "complete" ? (state.result.winners.includes(player.id) ? "本手获胜" : "本手结束") : state.street === "ready" ? "等待开局" : "等待中";
  }
  drawCards("human-cards", human.cards, 2, false);
  drawCards("opponent-cards", opponent.cards, 2, opponent.cards.length === 0 && opponent.card_count > 0);
  drawCards("board", state.board, 5);
  const streets = ["preflop", "flop", "turn", "river"];
  const streetIndex = state.street === "complete" ? ({0: 0, 3: 1, 4: 2, 5: 3}[state.board.length]) : streets.indexOf(state.street);
  document.querySelectorAll("[data-street]").forEach((node, index) => {
    node.classList.toggle("current", index === streetIndex);
    node.classList.toggle("passed", index < streetIndex);
  });
  const historyKey = JSON.stringify(state.history);
  if (state.history.length && $("history").dataset.history !== historyKey) {
    $("history").dataset.history = historyKey;
    $("history").replaceChildren(...state.history.slice(-35).map((event) => {
      const li = document.createElement("li");
      const hand = document.createElement("span");
      hand.className = "history-hand";
      hand.textContent = String(event.hand).padStart(2, "0");
      li.append(hand, document.createTextNode(event.text));
      return li;
    }));
    $("history").scrollTop = $("history").scrollHeight;
  } else if (!state.history.length) {
    $("history").dataset.history = "";
    const empty = document.createElement("li");
    empty.className = "empty-history";
    empty.textContent = "牌桌已经为你准备好。发出第一张牌，故事就开始了。";
    $("history").replaceChildren(empty);
  }
  controls();
}

function controls() {
  if (!state) return;
  const legal = state.legal;
  const idle = state.street === "ready" || state.street === "complete";
  const disabled = busy || !connected;
  $("idle-actions").hidden = !idle;
  $("playing-actions").hidden = !legal;
  $("wait-actions").hidden = idle || state.actor !== 1;
  $("reset-button").disabled = disabled || !idle || state.street === "ready";
  $("start-button").disabled = disabled;
  $("copy-button").disabled = disabled;
  $("mode-button").disabled = disabled;
  if (idle) {
    $("turn-title").textContent = state.result ? state.result.summary : "好牌局，从这一手开始。";
    $("turn-hint").textContent = state.match_over ? "筹码已见分晓，重新开一场吧。" : state.result ? "庄家轮换，下一手又是新的机会。" : "每人 1,000 筹码，准备好就发牌。";
    $("start-button").textContent = state.match_over ? "重新开始比赛" : state.hand_number ? "洗牌，开始下一手  ♠" : "洗牌，开始第一手  ♠";
  } else if (legal) {
    $("turn-title").textContent = "轮到你了。";
    $("turn-hint").textContent = legal.to_call ? `跟注需 ${format(legal.call)} 筹码${legal.call < legal.to_call ? "（全押）" : ""}，也可以加注或弃牌。` : "你可以过牌，也可以主动下注。";
    $("fold-button").disabled = disabled;
    $("call-button").disabled = disabled;
    $("call-button").textContent = legal.can_check ? "过牌" : `${legal.call === state.players[0].stack ? "全押跟注" : "跟注"} ${format(legal.call)}`;
    $("raise-button").disabled = disabled || !legal.can_raise;
    $("raise-button").textContent = state.players.every((player) => !player.bet) ? "下注" : "加注";
    $("raise-amount").disabled = disabled || !legal.can_raise;
    $("raise-amount").min = Math.min(legal.min_raise_to, legal.max_raise_to);
    $("raise-amount").max = legal.max_raise_to;
    if (amountRevision !== state.revision) {
      $("raise-amount").value = Math.min(legal.min_raise_to, legal.max_raise_to);
      amountRevision = state.revision;
    }
    document.querySelectorAll("[data-sizing]").forEach((button) => { button.disabled = disabled || !legal.can_raise; });
    $("allin-button").disabled = disabled || (!legal.can_raise && legal.to_call < state.players[0].stack);
  } else {
    $("turn-title").textContent = state.opponent_mode === "bot" ? "Bot 正在思考，稍等片刻。" : "轮到 Codex，看看我的选择。";
    $("turn-hint").textContent = "你的底牌只有你自己能看到。";
    if (state.bot_status === "error") {
      $("turn-title").textContent = "Bot 暂停，请切换对手模式后重试。";
      $("wait-detail").textContent = "本次自动行动未完成，牌局已保留。";
    }
  }
}

async function mutate(path, payload = {}) {
  if (busy || !state || !connected) return;
  busy = true;
  $("error").hidden = true;
  controls();
  try {
    const response = await fetch(path, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({...payload, revision: state.revision}), signal: AbortSignal.timeout(8000)});
    const next = await response.json();
    if (!response.ok) throw new Error(next.error || "操作失败");
    render(next);
  } catch (error) {
    $("error").textContent = error.message === "Failed to fetch" ? "暂时无法连接发牌器，请确认服务正在运行。" : error.message;
    $("error").hidden = false;
  } finally {
    busy = false;
    controls();
  }
}

$("start-button").addEventListener("click", async () => {
  if (state.match_over) await mutate("/api/reset");
  else await mutate("/api/start");
});
$("reset-button").addEventListener("click", () => {
  if (confirm("重新开始比赛？双方将恢复 1,000 筹码，累计统计和牌谱会保留。")) mutate("/api/reset");
});
$("fold-button").addEventListener("click", () => mutate("/api/action", {action: "fold"}));
$("mode-button").addEventListener("click", () => mutate("/api/opponent", {mode: state.opponent_mode === "bot" ? "chat" : "bot"}));
$("call-button").addEventListener("click", () => mutate("/api/action", {action: state.legal.can_check ? "check" : "call"}));
$("raise-button").addEventListener("click", () => {
  if (!$("raise-amount").reportValidity()) return;
  mutate("/api/action", {action: "raise", amount: Number($("raise-amount").value)});
});
$("allin-button").addEventListener("click", () => mutate("/api/action", {action: "allin"}));
document.querySelectorAll("[data-sizing]").forEach((button) => button.addEventListener("click", () => {
  const legal = state.legal;
  const amount = button.dataset.sizing === "min" ? legal.min_raise_to : state.players[0].bet + legal.to_call + Math.floor((state.pot + legal.to_call) * (button.dataset.sizing === "half" ? 0.5 : 1));
  $("raise-amount").value = Math.min(legal.max_raise_to, Math.max(legal.min_raise_to, amount));
}));
$("copy-button").addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText("德州牌局轮到你了，请用这个项目的 agent.py 查看你的底牌和牌面，继续跟我对战，不要查看我的底牌。");
    $("copy-button").textContent = "已复制";
    setTimeout(() => { $("copy-button").textContent = "复制对战提示"; }, 2000);
  } catch {
    $("turn-hint").textContent = "回到聊天发送：德州牌局轮到你了，请继续对战。";
  }
});
$("rules-button").addEventListener("click", () => $("rules-dialog").showModal());
$("close-rules").addEventListener("click", () => $("rules-dialog").close());
$("rules-dialog").addEventListener("click", (event) => { if (event.target === $("rules-dialog")) $("rules-dialog").close(); });

async function poll() {
  try {
    const response = await fetch("/api/state", {cache: "no-store", signal: AbortSignal.timeout(5000)});
    if (!response.ok) throw new Error("connection");
    const next = await response.json();
    connection(true);
    if (!state || next.revision !== state.revision || next.bot_status !== state.bot_status || next.opponent_mode !== state.opponent_mode) render(next);
  } catch {
    connection(false);
  } finally {
    setTimeout(poll, document.hidden ? 2500 : 900);
  }
}
document.querySelectorAll(".action-panel button, #reset-button").forEach((button) => { button.disabled = true; });

let statsOffset = 0;
let statsRequest = 0;
const signed = (number) => number === null ? "未知" : `${number > 0 ? "+" : ""}${format(number)}`;
const percentage = (number) => number === null ? "—" : `${number.toFixed(1)}%`;
const cardText = (cards) => cards.length ? cards.map((c) => `${c[0] === "T" ? "10" : c[0]}${suits[c[1]]}`).join(" ") : "未公开";
function textNode(tag, text, className = "") {
  const node = document.createElement(tag);
  node.textContent = text;
  node.className = className;
  return node;
}

function renderStatistics(data) {
  const summary = data.summary;
  const players = summary.players;
  $("stats-status").textContent = `共 ${summary.hands} 手 · 已存档 ${summary.recorded_hands} 手 · 完整行动 ${summary.complete_hands} 手。${summary.missing_hands ? `旧版 ${summary.missing_hands} 手仅剩汇总，牌谱无法恢复。` : "重开比赛和重启服务后仍会保留。"}`;
  $("stats-overview").replaceChildren(...[
    ["已结束手数", format(summary.hands)], ["你的净收益", signed(players[0].net)],
    ["你的胜率", percentage(players[0].win_rate)],
    ["你的 bb / 100", players[0].bb_per_100 === null ? "—" : signed(Number(players[0].bb_per_100.toFixed(1)))],
  ].map(([label, value]) => {
    const node = textNode("div", "", "stat-tile");
    node.append(textNode("span", label), textNode("strong", value));
    return node;
  }));
  const metrics = [
    ["胜 / 负 / 平", (p) => `${p.wins} / ${p.losses} / ${p.ties}`],
    ["净收益覆盖手数", (p) => `${p.net_hands} 手`],
    ["主动入池率 VPIP", (p) => percentage(p.vpip)],
    ["翻前加注率 PFR", (p) => percentage(p.pfr)],
    ["行动指标样本", (p) => `${p.action_hands} 手`],
    ["弃牌次数", (p) => format(p.folds)],
    ["摊牌次数 / 独赢", (p) => `${p.showdowns} / ${p.showdown_wins}`],
    ["翻后下注与加注 / 跟注", (p) => `${p.postflop_bets_raises} / ${p.postflop_calls}`],
    ["最大单手盈利（已存档）", (p) => signed(p.biggest_win)],
    ["最大单手亏损（已存档）", (p) => signed(p.biggest_loss)],
  ];
  $("stats-metrics").replaceChildren(...metrics.map(([label, value]) => {
    const row = document.createElement("tr");
    const heading = textNode("th", label);
    heading.scope = "row";
    row.append(heading, ...players.map((player) => textNode("td", value(player))));
    return row;
  }));
  $("stats-hands").replaceChildren(...data.hands.map((record) => {
    const entry = document.createElement("details");
    entry.className = "archive-hand";
    const net = record.net === null ? null : record.net[0];
    const heading = document.createElement("summary");
    heading.append(textNode("span", `#${record.id} · 第 ${record.session} 场 / 第 ${record.hand_number} 手`),
      textNode("strong", signed(net), net > 0 ? "net-positive" : net < 0 ? "net-negative" : ""));
    entry.append(heading,
      textNode("p", `你的底牌 ${cardText(record.cards[0])} · 对手 ${cardText(record.cards[1])}`),
      textNode("p", `公共牌：${record.board.length ? cardText(record.board) : "未发出"} · ${record.result.summary}`),
      textNode("p", `你在${record.button === 0 ? "庄家 / 小盲" : "大盲"} · 盲注 ${record.small_blind}/${record.big_blind} · ${record.ended_at ? new Date(record.ended_at).toLocaleString("zh-CN") : "旧版恢复，时间未知"}`, "dialog-note"));
    if (record.starting_stacks) entry.append(textNode("p", `你的筹码 ${format(record.starting_stacks[0])} → ${format(record.ending_stacks[0])} · 对手 ${format(record.starting_stacks[1])} → ${format(record.ending_stacks[1])}`, "dialog-note"));
    if (!record.complete) entry.append(textNode("p", "旧版恢复记录，行动不完整，不计入打法指标。", "dialog-note"));
    const actions = document.createElement("ol");
    actions.append(...record.history.map((event) => {
      const board = event.public?.board;
      return textNode("li", event.text + (board?.length ? `（${cardText(board)}）` : ""));
    }));
    entry.append(actions);
    return entry;
  }));
  if (!data.hands.length) $("stats-hands").append(textNode("p", "暂无已结束手牌。"));
  $("stats-page").textContent = `第 ${Math.floor(statsOffset / 20) + 1} / ${Math.max(1, Math.ceil(summary.recorded_hands / 20))} 页`;
  $("stats-prev").disabled = statsOffset === 0;
  $("stats-next").disabled = statsOffset + 20 >= summary.recorded_hands;
}

async function loadStatistics() {
  const request = ++statsRequest;
  $("stats-status").textContent = "正在读取统计…";
  $("stats-prev").disabled = $("stats-next").disabled = true;
  try {
    const query = new URLSearchParams({scope: $("stats-scope").value, view: $("stats-view").value, offset: statsOffset, limit: 20});
    const response = await fetch(`/api/stats?${query}`, {cache: "no-store", signal: AbortSignal.timeout(10000)});
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "读取失败");
    if (request === statsRequest) renderStatistics(data);
  } catch (error) {
    if (request === statsRequest) $("stats-status").textContent = `统计读取失败：${error.message}。请点击刷新统计重试。`;
  }
}

$("stats-button").addEventListener("click", () => { statsOffset = 0; $("stats-dialog").showModal(); loadStatistics(); });
$("close-stats").addEventListener("click", () => $("stats-dialog").close());
$("stats-dialog").addEventListener("click", (event) => { if (event.target === $("stats-dialog")) $("stats-dialog").close(); });
$("stats-scope").addEventListener("change", () => { statsOffset = 0; loadStatistics(); });
$("stats-view").addEventListener("change", () => loadStatistics());
$("refresh-stats").addEventListener("click", () => loadStatistics());
$("stats-prev").addEventListener("click", () => { statsOffset = Math.max(0, statsOffset - 20); loadStatistics(); });
$("stats-next").addEventListener("click", () => { statsOffset += 20; loadStatistics(); });
$("export-stats").addEventListener("click", async () => {
  $("export-stats").disabled = true;
  try {
    const scope = $("stats-scope").value;
    const view = $("stats-view").value;
    const response = await fetch(`/api/stats?scope=${scope}&view=${view}&export=1`, {signal: AbortSignal.timeout(30000)});
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "导出失败");
    const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], {type: "application/json"}));
    const link = document.createElement("a");
    link.href = url;
    link.download = `poker-hands-${scope}-${view}-${Date.now()}.json`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    $("stats-status").textContent = `已导出 ${data.hands.length} 手牌谱及汇总。`;
  } catch (error) {
    $("stats-status").textContent = `导出失败：${error.message}`;
  } finally {
    $("export-stats").disabled = false;
  }
});
// Controls remain disabled until the first successful state fetch.
poll();
