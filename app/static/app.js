/* 期权锁利试算演练台前端（原生 JS，无构建步骤）。 */
(function () {
  "use strict";

  let currentTrial = null; // 最近一次试算结果（含 trial_id / 状态）

  const $ = (sel) => document.querySelector(sel);
  const tbody = $("#book-table tbody");
  const trialResult = $("#trial-result");
  const tradeList = $("#trade-list");
  const eventLog = $("#event-log");

  function log(message, level) {
    const li = document.createElement("li");
    if (level) li.className = level;
    const time = new Date().toLocaleTimeString("zh-CN", { hour12: false });
    li.innerHTML = '<span class="time">' + time + "</span>" + escapeHtml(message);
    eventLog.prepend(li);
  }

  function escapeHtml(value) {
    return String(value).replace(/[&<>"']/g, (ch) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[ch]));
  }

  async function api(path, options) {
    const resp = await fetch(path, {
      headers: { "Content-Type": "application/json" },
      ...options,
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      const err = new Error((data.error && data.error.message) || "请求失败");
      err.code = data.error && data.error.code;
      throw err;
    }
    return data;
  }

  // ---------- 盘口 ----------
  function renderBook(book) {
    tbody.innerHTML = "";
    book.levels.forEach((lv) => {
      const tr = document.createElement("tr");
      tr.dataset.levelId = lv.level_id;
      tr.innerHTML =
        '<td>#' + lv.level_id + "</td>" +
        cell(lv.strike, "strike") +
        cell(lv.bid, "bid") + cell(lv.bid_size, "bid_size") +
        cell(lv.ask, "ask") + cell(lv.ask_size, "ask_size") +
        '<td><button type="button" class="btn-update">更新此档</button></td>';
      tbody.appendChild(tr);
    });
    tbody.querySelectorAll(".btn-update").forEach((btn) => {
      btn.addEventListener("click", onUpdateLevel);
    });
  }

  function cell(value, field) {
    return (
      '<td><input type="number" min="0" step="1" data-field="' + field +
      '" value="' + value + '" /></td>'
    );
  }

  async function loadBook() {
    const book = await api("/api/book");
    renderBook(book);
    renderTrades(book.trades);
  }

  async function onUpdateLevel(event) {
    const tr = event.target.closest("tr");
    const levelId = Number(tr.dataset.levelId);
    const payload = {};
    tr.querySelectorAll("input").forEach((input) => {
      payload[input.dataset.field] = Number(input.value);
    });
    try {
      const book = await api("/api/book/levels/" + levelId, {
        method: "PATCH",
        body: JSON.stringify(payload),
      });
      renderBook(book);
      renderTrades(book.trades);
      markTrialInvalidated();
      log("档位 #" + levelId + " 报价/余量已更新，此前未成交的试算快照已失效。");
    } catch (err) {
      log("更新失败：" + err.message, "error");
      alert("更新失败：" + err.message);
    }
  }

  // ---------- 试算 ----------
  function markTrialInvalidated() {
    if (currentTrial) {
      currentTrial.invalid = true;
      renderTrial(currentTrial);
    }
  }

  function renderTrial(trial) {
    currentTrial = trial;
    if (!trial.found) {
      trialResult.innerHTML =
        '<div class="combo-box none"><div class="combo-title bad">' +
        "未找到可锁利组合：全部可行组合在到期标的价取任意非负值时，最低净收益均不大于 0。" +
        "</div><p class='muted'>试算编号 " + escapeHtml(trial.trial_id) +
        "。可更新盘口后重新试算。</p></div>";
      return;
    }
    const combo = trial.combo;
    const statusPill = trial.invalid
      ? '<span class="pill invalidated">快照已失效（盘口已更新）</span>'
      : '<span class="pill open">可确认</span>';

    const legsRows = combo.legs.map((leg) =>
      "<tr><td>#" + leg.level_id + "</td><td>" + leg.strike +
      "</td><td><span class='pill " + leg.side + "'>" +
      (leg.side === "buy" ? "买入" : "卖出") + "</span></td><td>" +
      leg.qty + "</td><td>" + leg.price + "</td></tr>"
    ).join("");

    const curve = combo.payoff_curve.map((p) =>
      "S=" + p.s + " 分 → " + p.profit + " 分"
    ).join("；");

    trialResult.innerHTML =
      '<div class="combo-box">' +
      '<div class="combo-title good">找到保证正收益组合 ' + statusPill + "</div>" +
      '<table><thead><tr><th>档位</th><th>行权价(分)</th><th>方向</th><th>手数</th>' +
      "<th>对手价(分)</th></tr></thead><tbody>" + legsRows + "</tbody></table>" +
      '<div class="kv">' +
      "<span>开仓净权利金：<b>" + combo.premium + "</b> 分（正=净收入）</span>" +
      "<span>保证净收益（全 S≥0 最低）：<b>" + combo.min_profit + "</b> 分</span>" +
      "<span>腿数：<b>" + combo.total_legs + "</b> / 总手数：<b>" +
      combo.total_lots + "</b></span>" +
      "<span>最差情形 S：<b>" + combo.worst_points.join(", ") + "</b> 分</span>" +
      "</div>" +
      '<p class="hint">断点净收益：' + escapeHtml(curve) + "</p>" +
      '<p class="hint">试算编号 ' + escapeHtml(trial.trial_id) +
      "（同一试算只允许成交一次；确认时再次核对对手价与余量，任一不符则整单拒绝、盘口不变）</p>" +
      '<button id="btn-execute" type="button" class="primary"' +
      (trial.invalid ? " disabled" : "") + ">按此试算确认成交</button>" +
      "</div>";

    $("#btn-execute").addEventListener("click", onExecute);
  }

  async function onTrial() {
    try {
      const trial = await api("/api/trials", { method: "POST" });
      trial.invalid = false;
      renderTrial(trial);
      log(trial.found
        ? "试算完成：保证净收益 " + trial.combo.min_profit + " 分，试算编号 " + trial.trial_id
        : "试算完成：未找到可锁利组合，试算编号 " + trial.trial_id);
    } catch (err) {
      log("试算失败：" + err.message, "error");
    }
  }

  async function onExecute() {
    if (!currentTrial || !currentTrial.found) return;
    const trialId = currentTrial.trial_id;
    if (!confirm("确认按试算 " + trialId + " 成交？将再次核对对手价与余量，全部满足才一并扣减。")) {
      return;
    }
    try {
      const result = await api("/api/trials/" + encodeURIComponent(trialId) + "/execute", {
        method: "POST",
      });
      currentTrial = null;
      trialResult.innerHTML =
        '<div class="combo-box"><div class="combo-title good">成交成功（成交号 #' +
        result.trade.trade_id + "），保证净收益 " +
        result.trade.guaranteed_min_profit + " 分。可用剩余盘口继续试算。</div></div>";
      renderBook(result.book);
      renderTrades(result.book.trades);
      log("成交成功：成交号 #" + result.trade.trade_id + "，试算 " + trialId +
          "，保证净收益 " + result.trade.guaranteed_min_profit + " 分。", "success");
    } catch (err) {
      log("成交被拒绝（盘口保持不变）：" + err.message + " [code=" + err.code + "]", "error");
      if (err.code === "stale" || err.code === "used" || err.code === "changed" ||
          err.code === "insufficient") {
        await loadBook();
      }
      alert("成交被拒绝，盘口保持不变：\n" + err.message);
    }
  }

  // ---------- 成交记录 ----------
  function renderTrades(trades) {
    if (!trades || trades.length === 0) {
      tradeList.innerHTML = '<p class="muted">暂无成交。</p>';
      return;
    }
    tradeList.innerHTML = trades.map((t) => {
      const legs = t.legs.map((leg) =>
        "#" + leg.level_id + " " + (leg.side === "buy" ? "买" : "卖") +
        " " + leg.qty + " 手 @ " + leg.price + " 分"
      ).join("；");
      return '<div class="trade-item"><div class="meta">成交号 #' + t.trade_id +
        " ｜ 试算 " + escapeHtml(t.trial_id) + " ｜ 保证净收益 <b>" +
        t.guaranteed_min_profit + "</b> 分</div><div>" + escapeHtml(legs) + "</div></div>";
    }).join("");
  }

  // ---------- 绑定 ----------
  $("#btn-trial").addEventListener("click", onTrial);
  $("#btn-reload").addEventListener("click", () => loadBook().catch((err) => log(err.message, "error")));
  $("#btn-reset").addEventListener("click", async () => {
    try {
      const book = await api("/api/book/reset", { method: "POST" });
      renderBook(book);
      renderTrades(book.trades);
      currentTrial = null;
      trialResult.innerHTML = '<p class="muted">盘口已恢复为内置样例，请重新试算。</p>';
      log("盘口已恢复内置样例。");
    } catch (err) {
      log("恢复样例失败：" + err.message, "error");
    }
  });

  loadBook().catch((err) => log("初始化失败：" + err.message, "error"));
})();
