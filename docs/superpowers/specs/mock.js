/* 前端 mock 的演示脚本 —— 不是生产代码。
   职责：注入外壳、切深浅色、演示筛选/分页、画 ECharts。
   生产实现不存在这个文件：外壳与交互都在服务端模板 + 页面脚本里。 */
(function () {
  "use strict";

  var body = document.body;
  var page = body.dataset.page || "";
  var layout = body.dataset.layout || "app";
  var family = body.dataset.family || "neware";

  /* 水印（门户 5%，应用页 3%）：固定层，不参与点击 */
  var wm = document.createElement("div");
  wm.className = "wm";
  wm.setAttribute("aria-hidden", "true");
  body.insertBefore(wm, body.firstChild);

  /* ---------------- 图标 ---------------- */
  var ICONS = {
    pulse: '<path d="M2 9h3.2l1.8-5 3 10 1.8-5H14"/>',
    db: '<ellipse cx="8" cy="4" rx="5" ry="2"/><path d="M3 4v8c0 1.1 2.2 2 5 2s5-.9 5-2V4"/><path d="M3 8c0 1.1 2.2 2 5 2s5-.9 5-2"/>',
    chart: '<path d="M3 13V3"/><path d="M3 13h10"/><path d="M5.2 10.2l2.8-3.6 2 1.9 3-4.2"/>',
    doc: '<path d="M4 2h5l3 3v9H4z"/><path d="M9 2v3h3"/><path d="M6 8.5h4M6 11h4"/>',
    chat: '<path d="M3 3h10v7H7l-4 3z"/>'
  };
  function icon(name) {
    return '<svg viewBox="0 0 16 16" aria-hidden="true">' + (ICONS[name] || "") + "</svg>";
  }

  /* ---------------- 外壳 ---------------- */
  var NAV = [
    { page: "grid", href: "mock-02-grid.html", label: "运行台", icon: "pulse" },
    { page: "data", href: "mock-03-data.html", label: "数据集", icon: "db" },
    { page: "analysis", href: "mock-04-analysis.html", label: "分析", icon: "chart" },
    { page: "reports", href: "mock-05-reports.html", label: "报告库", icon: "doc" },
    { page: "qa", href: "mock-01-qa.html", label: "问答", icon: "chat" }
  ];

  function topbarHTML() {
    var backHref = body.dataset.back || "mock-00-portal.html";
    var backLabel = body.dataset.backLabel || "返回";
    var back = layout === "portal" ? "" :
      '<a class="tb-back" href="' + backHref + '">← ' + backLabel + "</a>";
    var fam = layout === "portal" ? "" :
      '<span class="famtabs" role="tablist" aria-label="家族切换">' +
      '<a class="famtab" href="#" data-mock="donghua" role="tab" aria-selected="false">东华</a>' +
      '<a class="famtab on" href="mock-03-data.html" role="tab" aria-selected="true">新威</a>' +
      "</span>";
    return '<header class="topbar"><div class="topbar-in">' + back +
      '<a class="brand" href="mock-00-portal.html" title="回到平台门户">' +
      '<span class="seal" role="img" aria-label="河海大学校徽（占位）">河</span>' +
      "<b>河海电池智能分析平台</b></a>" + fam +
      '<div class="tb-right"><span class="dot" aria-hidden="true"></span>' +
      '<span class="svc-text">服务正常（3 分钟前更新）</span>' +
      '<span class="sep" aria-hidden="true">·</span>' +
      '<span class="date-text">数据截至 11-04 14:20</span></div>' +
      "</div></header>";
  }

  function sideHTML() {
    var items = NAV.map(function (n) {
      var cur = n.page === page ? ' aria-current="page"' : "";
      return '<a class="nav-item" href="' + n.href + '"' + cur + ">" +
        icon(n.icon) + "<span>" + n.label + "</span></a>";
    }).join("");
    return '<div class="side-name">新威</div><nav aria-label="主导航">' + items + "</nav>";
  }

  function demoHTML() {
    return '<div class="demobar" role="group" aria-label="演示控制">' +
      "<b>演示</b><span>深浅色</span>" +
      '<button type="button" id="mockTheme">深色</button></div>';
  }

  var top = document.getElementById("shell-top");
  if (top) top.outerHTML = topbarHTML();
  var side = document.getElementById("shell-side");
  if (side && layout === "app") side.innerHTML = sideHTML();
  var demo = document.getElementById("shell-demo");
  if (demo) demo.outerHTML = demoHTML();

  /* ---------------- 深浅色（演示用；产品跟随系统） ---------------- */
  var KEY = "mock-theme";
  function readTheme() {
    try { return localStorage.getItem(KEY); } catch (e) { return null; }
  }
  function systemDark() {
    return window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
  }
  function appliedTheme() {
    return document.documentElement.dataset.theme || (systemDark() ? "dark" : "light");
  }
  function paintThemeButton() {
    var b = document.getElementById("mockTheme");
    if (b) b.textContent = appliedTheme() === "dark" ? "浅色" : "深色";
  }
  var themeBtn = document.getElementById("mockTheme");
  if (themeBtn) {
    paintThemeButton();
    themeBtn.addEventListener("click", function () {
      var next = appliedTheme() === "dark" ? "light" : "dark";
      document.documentElement.dataset.theme = next;
      try { localStorage.setItem(KEY, next); } catch (e) { /* file:// 下可能被禁 */ }
      paintThemeButton();
      reTheme();
    });
  }
  var saved = readTheme();
  if (saved) document.documentElement.dataset.theme = saved;
  /* 方便评审：mock-03-data.html?theme=dark 直接看深色（产品跟随系统，没有这个参数） */
  try {
    var qtheme = new URLSearchParams(location.search).get("theme");
    if (qtheme === "dark" || qtheme === "light") {
      document.documentElement.dataset.theme = qtheme;
    }
  } catch (e) { /* 老浏览器没有 URLSearchParams */ }
  paintThemeButton();

  /* ---------------- 小工具 ---------------- */
  function css(name) {
    return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  }
  var toastEl = null, toastTimer = null;
  function toast(msg) {
    if (!toastEl) {
      toastEl = document.createElement("div");
      toastEl.className = "toast";
      toastEl.setAttribute("role", "status");
      document.body.appendChild(toastEl);
    }
    toastEl.textContent = msg;
    toastEl.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { toastEl.hidden = true; }, 3000);
  }
  window.mockToast = toast;

  var themeHooks = [];
  function onTheme(fn) { themeHooks.push(fn); }
  function reTheme() { themeHooks.forEach(function (fn) { try { fn(); } catch (e) { console.warn(e); } }); }

  /* 东华页未包含在本 mock 里：拦截并说明，避免死链 */
  document.addEventListener("click", function (e) {
    var a = e.target.closest('[data-mock="donghua"]');
    if (a) {
      e.preventDefault();
      toast("东华页面沿用现有实现，本 mock 只覆盖新威 6 页");
    }
  });

  /* ---------------- 数据页 ---------------- */
  function initDataPage() {
    var tbody = document.getElementById("dataRows");
    if (!tbody) return;
    var rows = Array.prototype.slice.call(tbody.querySelectorAll("tr[data-row]"));
    var q = document.getElementById("dataQ");
    var ch = document.getElementById("dataCh");
    var st = document.getElementById("dataSt");
    var tm = document.getElementById("dataTime");
    var reset = document.getElementById("dataReset");
    var count = document.getElementById("dataCount");
    var pagerInfo = document.getElementById("pagerInfo");
    var prev = document.getElementById("pgPrev");
    var next = document.getElementById("pgNext");
    var wrap = document.getElementById("dataWrap");
    var empty = document.getElementById("dataEmpty");
    var emptyText = document.getElementById("dataEmptyText");
    var live = document.getElementById("dataLive");
    var pageNow = 1, size = 10;

    function match(r) {
      if (q && q.value.trim()) {
        var needle = q.value.trim().toLowerCase();
        var hay = (r.dataset.channel + " " + r.dataset.test + " " + (r.dataset.barcode || "")).toLowerCase();
        if (hay.indexOf(needle) < 0) return false;
      }
      if (ch && ch.value && r.dataset.channel !== ch.value) return false;
      if (st && st.value && r.dataset.status !== st.value) return false;
      if (tm && tm.value) {
        var days = Number(r.dataset.days || 0);
        if (days > Number(tm.value)) return false;
      }
      return true;
    }

    function apply() {
      var hit = rows.filter(match);
      var pages = Math.max(1, Math.ceil(hit.length / size));
      if (pageNow > pages) pageNow = pages;
      var start = (pageNow - 1) * size;
      rows.forEach(function (r) { r.hidden = true; });
      hit.slice(start, start + size).forEach(function (r) { r.hidden = false; });
      var shown = hit.length > 0;
      if (wrap) wrap.hidden = !shown;
      if (empty) empty.hidden = shown;
      if (emptyText) {
        emptyText.textContent = rows.length === 0
          ? "还没有采集到任何数据集。"
          : "没有符合当前筛选条件的数据。";
      }
      if (count) count.textContent = "筛选后 " + hit.length + " 条";
      if (pagerInfo) {
        pagerInfo.textContent = "第 " + pageNow + " / " + pages + " 页 · 共 " + hit.length +
          " 条" + (hit.length !== rows.length ? "（筛选后）" : "");
      }
      if (prev) prev.disabled = pageNow <= 1;
      if (next) next.disabled = pageNow >= pages;
    }

    [q, ch, st, tm].forEach(function (el) {
      if (!el) return;
      el.addEventListener(el.tagName === "INPUT" ? "input" : "change", function () {
        pageNow = 1; apply();
      });
    });
    if (reset) reset.addEventListener("click", function () {
      if (q) q.value = "";
      if (ch) ch.value = "";
      if (st) st.value = "";
      if (tm) tm.value = "";
      pageNow = 1; apply();
      if (q) q.focus();
    });
    document.querySelectorAll("[data-reset]").forEach(function (el) {
      el.addEventListener("click", function (e) {
        e.preventDefault();
        if (reset) reset.click();
      });
    });
    if (prev) prev.addEventListener("click", function () { pageNow--; apply(); });
    if (next) next.addEventListener("click", function () { pageNow++; apply(); });
    if (live && st && tm) live.addEventListener("click", function () {
      st.value = "running"; tm.value = ""; pageNow = 1; apply();
      toast("已筛到进行中的测试");
    });

    var toggle = document.getElementById("syncToggle");
    var panel = document.getElementById("syncPanel");
    if (toggle && panel) {
      toggle.addEventListener("click", function () {
        panel.hidden = !panel.hidden;
        toggle.setAttribute("aria-expanded", String(!panel.hidden));
      });
    }
    var run = document.getElementById("syncRun");
    var result = document.getElementById("syncResult");
    if (run) run.addEventListener("click", function () {
      if (result) result.textContent = "已生成摘要：42 份数据集 · 11-04 14:26（演示，未执行）";
      toast("演示：没有真的重新生成");
    });

    apply();

    /* ?empty=1：整页无数据的空态演示 */
    try {
      if (new URLSearchParams(location.search).get("empty") === "1") {
        [".strip", ".livestrip", ".toolbar", ".table-wrap", ".pager", ".notes"].forEach(function (sel) {
          document.querySelectorAll(sel).forEach(function (el) { el.hidden = true; });
        });
        var pe = document.getElementById("pageEmpty");
        if (pe) pe.hidden = false;
        var sub = document.querySelector(".page-sub");
        if (sub) sub.textContent = "0 份 · 还没有采集到数据 · 目录 runtime/data";
      }
    } catch (e) { /* 忽略 */ }
  }

  /* ---------------- 报告库 ---------------- */
  function initReports() {
    var list = document.getElementById("reportList");
    if (!list) return;
    var rows = Array.prototype.slice.call(list.querySelectorAll(".report-row"));
    var q = document.getElementById("repQ");
    var m = document.getElementById("repMonth");
    var info = document.getElementById("repInfo");
    function apply() {
      var n = 0;
      rows.forEach(function (r) {
        var ok = true;
        if (q && q.value.trim() && r.dataset.name.toLowerCase().indexOf(q.value.trim().toLowerCase()) < 0) ok = false;
        if (m && m.value && r.dataset.month !== m.value) ok = false;
        r.hidden = !ok;
        if (ok) n++;
      });
      if (info) info.textContent = "筛选后 " + n + " 份";
      var empty = document.getElementById("repEmpty");
      if (empty) empty.hidden = n !== 0;
    }
    [q, m].forEach(function (el) {
      if (el) el.addEventListener(el.tagName === "INPUT" ? "input" : "change", apply);
    });
    apply();
  }

  /* ---------------- 问答 ---------------- */
  function initQa() {
    var ta = document.getElementById("askText");
    if (!ta) return;
    document.querySelectorAll("[data-ask]").forEach(function (b) {
      b.addEventListener("click", function () {
        ta.value = b.getAttribute("data-ask");
        ta.focus();
      });
    });
    var send = document.getElementById("askSend");
    if (send) send.addEventListener("click", function () {
      toast("静态 mock：不发送请求");
    });
    var mic = document.getElementById("askMic");
    if (mic) mic.addEventListener("click", function () {
      toast("演示：语音入口在 8090 HTTPS 下可用");
    });
  }

  /* ---------------- 看板 ---------------- */
  function initGrid() {
    var btn = document.getElementById("gridRefresh");
    if (btn) btn.addEventListener("click", function () {
      toast("快照已刷新（演示）");
    });
    /* ?stale=1：演示“快照超过 30 秒未更新”的离线态 */
    try {
      if (new URLSearchParams(location.search).get("stale") === "1") {
        var banner = document.getElementById("staleBanner");
        var pill = document.getElementById("connPill");
        var live = document.getElementById("gridLive");
        var liveText = document.getElementById("gridLiveText");
        if (banner) banner.hidden = false;
        if (pill) { pill.className = "pill mute"; pill.textContent = "离线"; }
        if (live) { live.className = "livestrip bad"; }
        if (liveText) liveText.textContent = "11-04 14:21:10（4 分钟前）";
        document.body.classList.add("is-stale");
        var tb = document.querySelector(".tb-right");
        if (tb) {
          tb.innerHTML = '<span class="dot bad" aria-hidden="true"></span>' +
            "<span>采集程序可能已停（4 分钟前）</span>" +
            '<span class="sep" aria-hidden="true">·</span>' +
            '<span class="date-text">数据截至 11-04 14:21</span>';
        }
      }
    } catch (e) { /* 忽略 */ }
  }

  /* ---------------- 图表公共 ---------------- */
  function chartsAvailable() {
    return typeof window.echarts !== "undefined";
  }
  function fallback(el, msg) {
    el.classList.remove("chart");
    el.classList.add("chart-fallback");
    el.textContent = msg;
  }
  function axisBase() {
    return {
      axisLine: { lineStyle: { color: css("--line-2") } },
      axisTick: { show: false },
      axisLabel: { color: css("--mut"), fontSize: 10 },
      splitLine: { lineStyle: { color: css("--line") } }
    };
  }
  function tooltipBase() {
    return {
      trigger: "axis",
      backgroundColor: css("--surface"),
      borderColor: css("--line-2"),
      textStyle: { color: css("--fg"), fontSize: 11 },
      extraCssText: "box-shadow:0 8px 24px rgba(11,45,69,.12);border-radius:8px"
    };
  }
  function line(name, data, color, extra) {
    var o = {
      name: name, type: "line", data: data, symbol: "none", smooth: false,
      lineStyle: { width: 2, color: color }, itemStyle: { color: color },
      emphasis: { disabled: true }
    };
    if (extra) Object.keys(extra).forEach(function (k) { o[k] = extra[k]; });
    return o;
  }

  /* ---------------- 分析页 ---------------- */
  function initAnalysis() {
    var host0 = document.getElementById("ch0");
    if (!host0) return;
    if (!chartsAvailable()) {
      [host0, document.getElementById("ch1"), document.getElementById("ch2")]
        .forEach(function (el) { if (el) fallback(el, "ECharts 未加载：请从仓库内打开本文件"); });
      return;
    }

    var N = 38;
    var cycles = [];
    for (var i = 1; i <= N; i++) cycles.push(i);
    function wobble(i, amp, phase) {
      return Math.sin(i * 1.7 + phase) * amp + Math.cos(i * 0.43 + phase) * amp * 0.6;
    }
    var ret = cycles.map(function (c) {
      return +(100 - 2.9 * (c - 4) / (N - 4) + wobble(c, 0.13, 1)).toFixed(2);
    });
    var ce = cycles.map(function (c) {
      return +(99.55 + 0.18 * Math.sin(c / 5) + wobble(c, 0.03, 2)).toFixed(2);
    });
    var cap = cycles.map(function (c) {
      return +(1.948 - 0.0016 * (c - 1) + wobble(c, 0.0022, 3)).toFixed(4);
    });
    var dcir = cycles.map(function (c) {
      return +(c === 1 ? 36 : 11.8 + 0.034 * c + wobble(c, 0.12, 4)).toFixed(2);
    });
    var capCmp = cap.map(function (v, k) { return +(v * 0.985 - 0.001 * (k % 3)).toFixed(4); });
    var retCmp = ret.map(function (v) { return +(v - 1.4).toFixed(2); });

    var ch0 = echarts.init(host0);
    var ch1 = echarts.init(document.getElementById("ch1"));
    var ch2 = echarts.init(document.getElementById("ch2"));
    var charts = [ch0, ch1, ch2];

    var state = { from: 1, to: N, ret: true, ce: true, cap: true, dcir: true, cmp: false };

    function windowed() {
      var idx = [];
      for (var i = 0; i < cycles.length; i++) {
        if (cycles[i] >= state.from && cycles[i] <= state.to) idx.push(i);
      }
      function take(arr) { return idx.map(function (i) { return arr[i]; }); }
      return {
        x: take(cycles), ret: take(ret), ce: take(ce),
        cap: take(cap), dcir: take(dcir),
        capCmp: take(capCmp), retCmp: take(retCmp)
      };
    }

    function render0() {
      var w = windowed();
      if (!state.ret && !state.ce) {
        ch0.clear();
        ch0.setOption({
          title: {
            text: "两条曲线都已关闭", left: "center", top: "middle",
            textStyle: { color: css("--mut"), fontSize: 12, fontWeight: 400 }
          }
        });
        return;
      }
      var series = [];
      if (state.ret) {
        series.push(line("容量保持率 %", w.ret, css("--brand"), {
          yAxisIndex: 0,
          markLine: {
            silent: true, symbol: "none",
            data: [{ xAxis: "4" }],
            lineStyle: { color: css("--warn"), type: "dashed", width: 1 },
            label: { show: false }
          }
        }));
        if (state.cmp) {
          series.push(line("对比保持率 %", w.retCmp, css("--mut"), {
            yAxisIndex: 0, lineStyle: { width: 1.5, color: css("--mut"), type: "dashed" }
          }));
        }
      }
      if (state.ce) {
        series.push(line("库仑效率 %", w.ce, "#3aa8dd", {
          yAxisIndex: 1, lineStyle: { width: 1.5, color: "#3aa8dd", type: "dashed" }
        }));
      }
      var a = axisBase();
      ch0.setOption({
        animationDuration: 240,
        grid: { left: 4, right: 8, top: 34, bottom: 4, containLabel: true },
        legend: {
          top: 0, right: 0, itemWidth: 12, itemHeight: 2,
          textStyle: { color: css("--mut"), fontSize: 10 }
        },
        tooltip: tooltipBase(),
        xAxis: Object.assign({
          type: "category", data: w.x, boundaryGap: false
        }, a),
        yAxis: [
          Object.assign({
            type: "value", scale: true,
            splitLine: { lineStyle: { color: css("--line") } }
          }, a),
          Object.assign({
            type: "value", scale: true, splitLine: { show: false }
          }, a)
        ],
        series: series
      }, true);
    }

    function render1() {
      var w = windowed();
      var series = [];
      if (state.cap) {
        series.push(line("放电容量 mAh", w.cap, css("--brand")));
        if (state.cmp) {
          series.push(line("对比容量", w.capCmp, css("--mut"), {
            lineStyle: { width: 1.5, color: css("--mut"), type: "dashed" }
          }));
        }
      }
      if (!series.length) {
        ch1.clear();
        ch1.setOption({
          title: {
            text: "已关闭放电容量曲线", left: "center", top: "middle",
            textStyle: { color: css("--mut"), fontSize: 12, fontWeight: 400 }
          }
        });
        return;
      }
      var a = axisBase();
      ch1.setOption({
        animationDuration: 240,
        grid: { left: 4, right: 10, top: 24, bottom: 4, containLabel: true },
        legend: {
          top: 0, right: 0, itemWidth: 12, itemHeight: 2,
          textStyle: { color: css("--mut"), fontSize: 10 }
        },
        tooltip: tooltipBase(),
        xAxis: Object.assign({ type: "category", data: w.x, boundaryGap: false }, a),
        yAxis: Object.assign({
          type: "value", scale: true, axisLabel: { color: css("--mut"), fontSize: 10 }
        }, a),
        series: series
      }, true);
    }

    function render2() {
      var w = windowed();
      if (!state.dcir) {
        ch2.clear();
        ch2.setOption({
          title: {
            text: "已关闭内阻曲线", left: "center", top: "middle",
            textStyle: { color: css("--mut"), fontSize: 12, fontWeight: 400 }
          }
        });
        return;
      }
      var a = axisBase();
      ch2.setOption({
        animationDuration: 240,
        grid: { left: 4, right: 10, top: 24, bottom: 4, containLabel: true },
        tooltip: tooltipBase(),
        xAxis: Object.assign({ type: "category", data: w.x, boundaryGap: false }, a),
        yAxis: Object.assign({
          type: "log", logBase: 10, min: 10,
          axisLabel: { color: css("--mut"), fontSize: 10 }
        }, a),
        series: [line("DCIR mΩ", w.dcir, css("--warn"))]
      }, true);
    }

    function renderAll() { render0(); render1(); render2(); }
    onTheme(renderAll);
    renderAll();

    /* 显示范围 */
    var seg = document.getElementById("rangeSeg");
    var custom = document.getElementById("rangeCustom");
    function setRange(mode) {
      if (mode === "all") { state.from = 1; state.to = N; }
      if (mode === "recent") { state.from = Math.max(1, N - 19); state.to = N; }
      if (mode === "base") { state.from = 1; state.to = 12; }
      if (mode === "custom" && custom) {
        custom.hidden = false;
        return;
      }
      if (custom) custom.hidden = true;
      renderAll();
      var note = document.getElementById("rangeNote");
      if (note) note.textContent = "当前显示第 " + state.from + "–" + state.to + " 圈";
    }
    if (seg) {
      seg.addEventListener("click", function (e) {
        var b = e.target.closest("button[data-range]");
        if (!b) return;
        seg.querySelectorAll("button").forEach(function (x) {
          x.setAttribute("aria-pressed", String(x === b));
        });
        setRange(b.dataset.range);
      });
      seg.querySelectorAll("button").forEach(function (x) {
        x.setAttribute("aria-pressed", String(x.dataset.range === "all"));
      });
    }
    var applyRange = document.getElementById("rangeApply");
    if (applyRange) applyRange.addEventListener("click", function () {
      var f = Number(document.getElementById("rangeFrom").value || 1);
      var t = Number(document.getElementById("rangeTo").value || N);
      state.from = Math.max(1, Math.min(f, t));
      state.to = Math.min(N, Math.max(f, t));
      renderAll();
      var note = document.getElementById("rangeNote");
      if (note) note.textContent = "当前显示第 " + state.from + "–" + state.to + " 圈";
    });

    /* 曲线开关 */
    [["anRet", "ret"], ["anCe", "ce"], ["anCap", "cap"], ["anDcir", "dcir"]]
      .forEach(function (pair) {
        var el = document.getElementById(pair[0]);
        if (!el) return;
        el.addEventListener("change", function () { state[pair[1]] = el.checked; renderAll(); });
      });
    var cmp = document.getElementById("anCmp");
    if (cmp) cmp.addEventListener("change", function () { state.cmp = cmp.checked; renderAll(); });

    /* 选对比数据集 → 启用对比开关（真实实现会带 cmp= 重新读取） */
    var cmpSel = document.getElementById("anCmpSel");
    if (cmpSel && cmp) {
      var cmpLabel = cmp.closest("label");
      cmpSel.addEventListener("change", function () {
        var has = cmpSel.value !== "不对比";
        cmp.disabled = !has;
        cmp.checked = has;
        state.cmp = has;
        cmpLabel.classList.toggle("off", !has);
        var tail = cmpLabel.lastChild;
        if (tail && tail.nodeType === 3) {
          tail.nodeValue = has ? " 显示对比（" + cmpSel.value + "）" : " 显示对比（未选择对比数据集）";
        }
        renderAll();
      });
    }

    /* PNG */
    document.querySelectorAll("[data-png]").forEach(function (b) {
      b.addEventListener("click", function () {
        var i = Number(b.dataset.png);
        var url = charts[i].getDataURL({ pixelRatio: 2, backgroundColor: css("--surface") });
        var a = document.createElement("a");
        a.href = url;
        a.download = "chart-" + (i + 1) + ".png";
        a.click();
        toast("已导出 PNG（演示）");
      });
    });

    window.addEventListener("resize", function () {
      charts.forEach(function (c) { c.resize(); });
    });
  }

  /* ---------------- 详情页 ---------------- */
  function initDetail() {
    var host = document.getElementById("dtCap");
    if (!host) return;
    if (!chartsAvailable()) {
      [host, document.getElementById("dtCe")].forEach(function (el) {
        if (el) fallback(el, "ECharts 未加载：请从仓库内打开本文件");
      });
      return;
    }
    var N = 38, x = [], cap = [], ce = [];
    for (var i = 1; i <= N; i++) {
      x.push(i);
      cap.push(+(1.948 - 0.0016 * (i - 1) + Math.sin(i * 1.3) * 0.002).toFixed(4));
      ce.push(+(99.55 + 0.3 * Math.sin(i / 5) + Math.cos(i) * 0.05).toFixed(2));
    }
    var c1 = echarts.init(host), c2 = echarts.init(document.getElementById("dtCe"));
    function draw() {
      var a = axisBase();
      c1.setOption({
        grid: { left: 4, right: 10, top: 22, bottom: 4, containLabel: true },
        tooltip: tooltipBase(),
        xAxis: Object.assign({ type: "category", data: x, boundaryGap: false }, a),
        yAxis: Object.assign({ type: "value", scale: true }, a),
        series: [line("放电容量 mAh", cap, css("--brand"))]
      }, true);
      c2.setOption({
        grid: { left: 4, right: 10, top: 22, bottom: 4, containLabel: true },
        tooltip: tooltipBase(),
        xAxis: Object.assign({ type: "category", data: x, boundaryGap: false }, a),
        yAxis: Object.assign({ type: "value", scale: true }, a),
        series: [line("库仑效率 %", ce, "#3aa8dd", {
          lineStyle: { width: 1.6, color: "#3aa8dd" }
        })]
      }, true);
    }
    draw();
    onTheme(draw);
    window.addEventListener("resize", function () { c1.resize(); c2.resize(); });
  }

  /* ---------------- 控制通道：右键 / ⋯ 菜单 ---------------- */
  function initControlMenu() {
    var cards = Array.prototype.slice.call(document.querySelectorAll(".channel"));
    if (!cards.length) return;

    var SVG = {
      start: '<path d="M5 3.5l7 4.5-7 4.5z"/>',
      stop: '<rect x="4.5" y="4.5" width="7" height="7" rx="1"/>',
      pause: '<path d="M5 3v10M11 3v10"/>',
      cont: '<path d="M4 3.5l6 4.5-6 4.5z"/><path d="M12.5 3v10"/>',
      bulb: '<path d="M8 2.2a3.8 3.8 0 0 0-2.2 6.9c.4.3.6.7.6 1.1v.9h3.2v-.9c0-.4.2-.8.6-1.1A3.8 3.8 0 0 0 8 2.2z"/><path d="M6.4 13h3.2"/>',
      bulbOff: '<path d="M8 2.2a3.8 3.8 0 0 0-2.2 6.9c.4.3.6.7.6 1.1v.9h3.2v-.9c0-.4.2-.8.6-1.1A3.8 3.8 0 0 0 8 2.2z"/><path d="M6.4 13h3.2"/><path d="M2.5 2.5l11 11"/>',
      tag: '<path d="M2.5 7.2V2.5h4.7l6.3 6.3-4.7 4.7z"/><circle cx="5.2" cy="5.2" r=".8"/>',
      bell: '<path d="M4 7a4 4 0 0 1 8 0v3l1.5 2h-11L4 10z"/><path d="M6.2 13a1.8 1.8 0 0 0 3.6 0"/>',
      eye: '<path d="M1.5 8s2.3-4 6.5-4 6.5 4 6.5 4-2.3 4-6.5 4S1.5 8 1.5 8z"/><circle cx="8" cy="8" r="1.8"/>',
      chart: '<path d="M3 13V3"/><path d="M3 13h10"/><path d="M5.2 10.2l2.8-3.6 2 1.9 3-4.2"/>'
    };
    function svg(name) {
      return '<svg viewBox="0 0 16 16" aria-hidden="true">' + (SVG[name] || "") + "</svg>";
    }
    function stateMeta(st) {
      if (st === "running") return { text: "运行中", cls: "run" };
      if (st === "paused") return { text: "已暂停", cls: "warn" };
      if (st === "stop") return { text: "已停止", cls: "mute" };
      if (st === "idle") return { text: "空闲", cls: "mute" };
      return { text: "离线", cls: "mute" };
    }
    var LOW = [
      { act: "light_on", label: "点灯", icon: "bulb" },
      { act: "light_off", label: "熄灭", icon: "bulbOff" },
      { act: "clearflag", label: "清标记", icon: "tag", danger: true },
      { act: "resetalarm", label: "声光复位", icon: "bell" }
    ];

    var menu = document.createElement("div");
    menu.className = "menu";
    menu.setAttribute("role", "menu");
    menu.hidden = true;
    document.body.appendChild(menu);

    var modal = document.createElement("div");
    modal.className = "modal";
    modal.hidden = true;
    modal.innerHTML =
      '<div class="modal-back" data-close></div>' +
      '<div class="modal-card" role="dialog" aria-modal="true" aria-labelledby="ctlTitle">' +
      '<h2 id="ctlTitle">确认执行？</h2>' +
      '<p id="ctlBody"></p>' +
      '<div class="modal-risk" id="ctlRisk" hidden></div>' +
      '<p class="modal-note">演示：本 mock 不会真的写入控制队列，也不会向设备下发。</p>' +
      '<div class="modal-actions">' +
      '<button class="btn btn-secondary" type="button" data-close>取消</button>' +
      '<button class="btn btn-primary" type="button" id="ctlConfirm">确认执行</button>' +
      "</div></div>";
    document.body.appendChild(modal);

    var titleEl = modal.querySelector("#ctlTitle");
    var bodyEl = modal.querySelector("#ctlBody");
    var riskEl = modal.querySelector("#ctlRisk");
    var confirmBtn = modal.querySelector("#ctlConfirm");

    var current = null;
    var currentTrigger = null;
    var lastFocus = null;
    var pending = null;
    var holdOpen = false;

    function item(o) {
      var cls = "menu-item" + (o.danger ? " is-danger" : "") +
        (o.disabled ? " is-disabled" : "");
      var attrs = ' type="button" role="menuitem" data-kind="' + o.kind + '"';
      if (o.act) attrs += ' data-act="' + o.act + '"';
      if (o.href) attrs += ' data-href="' + o.href + '"';
      if (o.label) attrs += ' data-label="' + o.label + '"';
      if (o.disabled) {
        attrs += ' aria-disabled="true" tabindex="-1" title="' + o.reason + '"';
      }
      var tail = "";
      if (o.disabled && o.badge) tail = '<span class="menu-badge">' + o.badge + "</span>";
      else if (o.demo) tail = '<span class="menu-badge">演示</span>';
      else if (o.arrow) tail = '<span class="menu-arrow" aria-hidden="true">›</span>';
      return '<button class="' + cls + '"' + attrs + ">" + svg(o.icon) +
        "<span>" + o.text + "</span>" + tail + "</button>";
    }

    function build(card) {
      var st = card.dataset.state;
      var m = stateMeta(st);
      var test = card.dataset.test || "—";
      var startable = st === "stop" || st === "idle";
      var stoppable = st === "running" || st === "paused";
      var lightBlocked = st === "running";
      var startReason = st === "running" ? "通道正在测试，不能再次启动"
        : st === "paused" ? "通道已暂停；先接续或停止"
        : "状态未知，先确认设备在线";
      var startBadge = st === "running" ? "运行中" : st === "paused" ? "已暂停" : "离线";
      var stopReason = st === "offline" ? "状态未知，不能停止" : "通道没有在跑测试";
      var stopBadge = st === "offline" ? "离线" : "未运行";

      var html = '<div class="menu-head" role="presentation"><b>' + card.dataset.short +
        "</b>" + '<span class="pill ' + m.cls + '">' + m.text + "</span>" +
        '<span class="menu-meta">' + (test === "—" ? "无测试号" : "测试号 " + test) +
        "</span></div>";
      html += '<div class="menu-label" role="presentation">测试程序</div>';
      html += item({ kind: "start", icon: "start", text: "启动…",
        disabled: !startable, reason: startReason, badge: startBadge, arrow: true });
      html += item({ kind: "stop", icon: "stop", text: "停止",
        disabled: !stoppable, reason: stopReason, badge: stopBadge, danger: true });
      html += item({ kind: "preview", icon: "pause", text: "暂停", label: "暂停",
        disabled: st !== "running", reason: "没有在跑测试", badge: "未运行", demo: true });
      html += item({ kind: "preview", icon: "cont", text: "接续", label: "接续",
        disabled: st !== "paused", reason: "没有暂停的测试", badge: "未暂停", demo: true });
      html += '<div class="menu-sep" role="separator"></div>' +
        '<div class="menu-label" role="presentation">低风险控制</div>';
      LOW.forEach(function (a) {
        var blocked = lightBlocked && (a.act === "light_on" || a.act === "light_off");
        html += item({ kind: "low", icon: a.icon, text: a.label, act: a.act, label: a.label,
          disabled: blocked, reason: "通道正在测试，设备会拒绝点灯",
          badge: "测试中禁用", danger: a.danger });
      });
      html += '<div class="menu-sep" role="separator"></div>' +
        '<div class="menu-label" role="presentation">查看</div>';
      html += item({ kind: "nav", icon: "eye", text: "查看详情", href: "mock-06-dataset.html" });
      html += item({ kind: "nav", icon: "chart", text: "在分析页打开", href: "mock-04-analysis.html" });
      menu.innerHTML = html;
    }

    function close(restore) {
      if (menu.hidden) return;
      menu.hidden = true;
      if (current) {
        var b = current.querySelector(".ch-more");
        if (b) b.setAttribute("aria-expanded", "false");
      }
      if (restore && currentTrigger) currentTrigger.focus();
      current = null;
    }

    function open(card, x, y, anchorRect) {
      close(false);
      current = card;
      build(card);
      menu.hidden = false;
      var pad = 8;
      var mw = menu.offsetWidth;
      var mh = menu.offsetHeight;
      var left = anchorRect ? anchorRect.right - mw : x;
      var top = anchorRect ? anchorRect.bottom + 6 : y;
      left = Math.max(pad, Math.min(left, window.innerWidth - mw - pad));
      top = Math.max(pad, Math.min(top, window.innerHeight - mh - pad));
      menu.style.left = left + "px";
      menu.style.top = top + "px";
      var b = card.querySelector(".ch-more");
      if (b) b.setAttribute("aria-expanded", "true");
      var first = menu.querySelector(".menu-item:not(.is-disabled)");
      if (first) first.focus();
    }

    function setCtl(card, text) {
      var el = card.querySelector(".ch-ctl");
      if (!el) return;
      el.hidden = false;
      el.textContent = text;
    }

    function openModal(o) {
      titleEl.textContent = o.title;
      bodyEl.textContent = o.body;
      riskEl.hidden = !o.risk;
      riskEl.textContent = o.risk || "";
      confirmBtn.textContent = o.ok || "确认执行";
      pending = o.onOk;
      lastFocus = currentTrigger;
      modal.hidden = false;
      confirmBtn.focus();
    }

    function closeModal(restore) {
      if (modal.hidden) return;
      modal.hidden = true;
      pending = null;
      if (restore && lastFocus) lastFocus.focus();
    }

    function askLow(card, act, label) {
      openModal({
        title: "确认对 " + card.dataset.short + " 执行「" + label + "」？",
        body: "指令会写入控制队列，采集器在 60 秒内串行执行；超过 60 秒未执行就过期，不会补执行。",
        risk: act === "clearflag"
          ? "清标记会清除该通道的测试程序标记；如果通道还在跑，请先确认这确实是你想做的。"
          : "",
        ok: "确认执行",
        onOk: function () {
          setCtl(card, "已提交「" + label + "」，等待采集器执行…（演示）");
          toast("已提交（演示，未写入队列）");
          card.setAttribute("aria-busy", "true");
          setTimeout(function () {
            card.removeAttribute("aria-busy");
            setCtl(card, "设备确认成功：" + label + "（演示）");
          }, 1000);
        }
      });
    }

    function askStop(card) {
      var test = card.dataset.test || "—";
      openModal({
        title: "确认停止 " + card.dataset.short + " 的测试？",
        body: "当前测试号 " + test + "。停止后这段测试无法接续，数据无法追溯。",
        risk: "停止不可恢复；请确认测试号与通道一致。",
        ok: "确认停止",
        onOk: function () {
          setCtl(card, "已提交停止，等待设备确认…（演示）");
          toast("已提交停止（演示）");
          card.setAttribute("aria-busy", "true");
          setTimeout(function () {
            card.removeAttribute("aria-busy");
            setCtl(card, "设备确认停止（演示）");
            var pill = card.querySelector(".ch-id .pill");
            if (pill) { pill.className = "pill mute"; pill.textContent = "已停止"; }
            card.dataset.state = "stop";
            card.classList.remove("sev-ok", "sev-warn", "sev-bad", "sev-off");
            card.classList.add("sev-warn");
          }, 1000);
        }
      });
    }

    cards.forEach(function (card) {
      var last = card.querySelector(".ch-ctl");
      if (last) last.setAttribute("role", "status");
      var btn = card.querySelector(".ch-more");
      if (btn) {
        btn.addEventListener("click", function (e) {
          e.stopPropagation();
          if (!menu.hidden && current === card) { close(true); return; }
          currentTrigger = btn;
          open(card, 0, 0, btn.getBoundingClientRect());
        });
      }
      card.addEventListener("contextmenu", function (e) {
        e.preventDefault();
        currentTrigger = btn || card;
        open(card, e.clientX, e.clientY, null);
      });
      card.addEventListener("keydown", function (e) {
        if (e.target !== card) return;
        if (e.key === "Enter" || e.key === " " || e.key === "ContextMenu") {
          e.preventDefault();
          currentTrigger = btn || card;
          var r = card.getBoundingClientRect();
          open(card, r.left + 24, r.bottom + 6, null);
        }
      });
    });

    menu.addEventListener("click", function (e) {
      var it = e.target.closest(".menu-item");
      if (!it || it.classList.contains("is-disabled")) return;
      var card = current;
      var kind = it.dataset.kind;
      close(false);
      if (kind === "start") {
        location.href = "mock-07-start.html?ch=" + encodeURIComponent(card.dataset.short);
      } else if (kind === "stop") {
        askStop(card);
      } else if (kind === "nav") {
        location.href = it.dataset.href;
      } else if (kind === "preview") {
        setCtl(card, it.dataset.label + "：界面演示，不会下发设备");
        toast(it.dataset.label + "：界面演示");
      } else if (kind === "low") {
        askLow(card, it.dataset.act, it.dataset.label);
      }
    });

    menu.addEventListener("keydown", function (e) {
      var items = Array.prototype.slice.call(
        menu.querySelectorAll(".menu-item:not(.is-disabled)"));
      if (!items.length) return;
      var i = items.indexOf(document.activeElement);
      if (e.key === "ArrowDown") {
        e.preventDefault();
        items[i < 0 ? 0 : (i + 1) % items.length].focus();
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        items[i < 0 ? items.length - 1 : (i - 1 + items.length) % items.length].focus();
      } else if (e.key === "Home") {
        e.preventDefault();
        items[0].focus();
      } else if (e.key === "End") {
        e.preventDefault();
        items[items.length - 1].focus();
      } else if (e.key === "Escape") {
        e.preventDefault();
        close(true);
      } else if (e.key === "Tab") {
        close(false);
      }
    });

    document.addEventListener("pointerdown", function (e) {
      if (menu.hidden) return;
      if (menu.contains(e.target)) return;
      if (current && current.contains(e.target) && e.target.closest(".ch-more")) return;
      close(false);
    });
    window.addEventListener("scroll", function () { if (!holdOpen) close(false); }, true);
    window.addEventListener("resize", function () { if (!holdOpen) close(false); });

    modal.addEventListener("click", function (e) {
      if (e.target.closest("[data-close]")) closeModal(true);
    });
    modal.addEventListener("keydown", function (e) {
      if (e.key === "Escape") { e.preventDefault(); closeModal(true); return; }
      if (e.key === "Tab") {
        e.preventDefault();
        var cancel = modal.querySelector(".m-cancel") || modal.querySelector("[data-close]");
        if (document.activeElement === cancel) confirmBtn.focus();
        else cancel.focus();
      }
    });
    confirmBtn.addEventListener("click", function () {
      var fn = pending;
      closeModal(false);
      if (fn) fn();
    });

    /* 评审用：?menu=10-5 展开菜单；?confirm=stop / clearflag 打开确认框 */
    try {
      var qs = new URLSearchParams(location.search);
      var wantMenu = qs.get("menu");
      if (wantMenu) {
        holdOpen = true;
        var target = cards.filter(function (c) { return c.dataset.short === wantMenu; })[0];
        if (target) {
          currentTrigger = target.querySelector(".ch-more") || target;
          var tr = target.getBoundingClientRect();
          open(target, tr.left + 30, tr.top + 30, null);
        }
      }
      var wantConfirm = qs.get("confirm");
      if (wantConfirm === "stop") {
        holdOpen = true;
        var running = cards.filter(function (c) { return c.dataset.state === "running"; })[0];
        if (running) { currentTrigger = running; askStop(running); }
      } else if (wantConfirm === "clearflag") {
        holdOpen = true;
        currentTrigger = cards[0].querySelector(".ch-more");
        askLow(cards[0], "clearflag", "清标记");
      }
    } catch (e) { /* 忽略 */ }
  }

  /* ---------------- 启动实验 ---------------- */
  function initStartPage() {
    var firstPanel = document.querySelector('.step-panel[data-panel="0"]');
    if (!firstPanel) return;

    function $(id) { return document.getElementById(id); }
    function esc(v) {
      return String(v == null ? "" : v).replace(/[&<>"]/g, function (c) {
        return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c];
      });
    }

    var CH = {
      "10-1": { state: "测试中", blocked: true,
        reason: "10-1 正在测试，不能再次启动；先停止或等它结束。" },
      "10-2": { state: "测试中", blocked: true,
        reason: "10-2 正在测试，不能再次启动；先停止或等它结束。" },
      "10-3": { state: "已暂停", blocked: true,
        reason: "10-3 已暂停；先接续或停止，再决定是否重新启动。" },
      "10-4": { state: "离线", blocked: true,
        reason: "10-4 离线/无快照；先确认设备在线，再启动。" },
      "10-5": { state: "空闲", blocked: false, reason: "" },
      "10-6": { state: "测试中", blocked: true,
        reason: "10-6 正在测试，不能再次启动；先停止或等它结束。" },
      "10-7": { state: "已停止", blocked: false, reason: "" },
      "10-8": { state: "测试中", blocked: true,
        reason: "10-8 正在测试，不能再次启动；先停止或等它结束。" }
    };
    var qs;
    try { qs = new URLSearchParams(location.search); } catch (e) { qs = { get: function () { return null; } }; }
    var ch = qs.get("ch") || "10-7";
    if (!CH[ch]) ch = "10-7";
    var meta = CH[ch];
    var blocked = !!meta.blocked;

    $("chName").textContent = ch;
    $("chName2").textContent = ch;
    $("chState").textContent = meta.state;
    $("rChannel").textContent = ch + " · " + meta.state;
    $("startModalTitle").textContent = "确认启动 " + ch + "？";
    $("readyText").textContent = "已确认通道 " + ch + " 已装好样品、可以启动";
    if (blocked) {
      var warn = $("startWarn");
      warn.hidden = false;
      warn.innerHTML = "<span><b>不能启动 " + esc(ch) + "。</b>" + esc(meta.reason) + "</span>";
    }

    var BASE = [
      { no: 1, name: "搁置", cls: "st-rest", time: "00:00:03.000" },
      { no: 2, name: "恒流恒压充电", cls: "st-charge", i: "0.1", ci: "0.05",
        other: "表达式电压bdsdy: 3.8+User1*0.01\n如果 电压>3.9V goto 工步5\n设置User2: U1+1(User1+1)\n设置User1: U1=U2(User2)" },
      { no: 3, name: "搁置", cls: "st-rest", time: "00:00:05.000" },
      { no: 4, name: "循环", cls: "st-loop", time: "起始工步 2", v: "循环次数 999" },
      { no: 5, name: "搁置", cls: "st-rest", time: "00:00:05.000" },
      { no: 6, name: "恒流放电", cls: "st-discharge", i: "0.1" },
      { no: 7, name: "搁置", cls: "st-rest", time: "00:00:05.000" },
      { no: 8, name: "结束", cls: "st-loop" }
    ];
    var STEP_DATA = {
      "HK-正极-3.8~1.8V-cycle.xml": BASE,
      "HK-HC-0.01~2V-cycle.xml": [
        { no: 1, name: "搁置", cls: "st-rest", time: "00:00:10.000" },
        { no: 2, name: "恒流充电", cls: "st-charge", i: "0.05", cv: "4.2", ci: "0.01" },
        { no: 3, name: "搁置", cls: "st-rest", time: "00:00:05.000" },
        { no: 4, name: "恒流放电", cls: "st-discharge", i: "0.05", cv: "2.0" },
        { no: 5, name: "搁置", cls: "st-rest", time: "00:00:05.000" },
        { no: 6, name: "结束", cls: "st-loop" }
      ],
      "SOC.xml": [
        { no: 1, name: "搁置", cls: "st-rest", time: "00:00:05.000" },
        { no: 2, name: "恒流充电", cls: "st-charge", i: "0.1", cv: "4.2", ci: "0.05" },
        { no: 3, name: "搁置", cls: "st-rest", time: "00:02:00.000" },
        { no: 4, name: "结束", cls: "st-loop" }
      ]
    };

    var tabs = Array.prototype.slice.call(document.querySelectorAll(".step"));
    var panels = Array.prototype.slice.call(document.querySelectorAll(".step-panel"));
    var fileList = $("fileList");
    var items = Array.prototype.slice.call(fileList.querySelectorAll(".fileitem"));
    var currentFile = "HK-正极-3.8~1.8V-cycle.xml";
    var cur = 0;
    var visited = [true, false, false, false];

    var stepTitle = $("stepTitle");
    var stepSub = $("stepSub");
    var stepRows = $("stepRows");
    var startStep = $("startStep");
    var barcode = $("bBarcode");
    var batch = $("bBatch");
    var creator = $("bCreator");
    var note = $("bNote");
    var dir = $("bDir");
    var timed = $("bTimed");
    var interval = $("bInterval");
    var fixed = $("bFixed");
    var fixedAt = $("bFixedAt");
    var idle = $("bIdle");
    var allDone = $("bAllDone");
    var folderNote = $("bFolderNote");
    var folderDate = $("bFolderDate");
    var summaryEl = $("startSummary");
    var prevBtn = $("prevBtn");
    var nextBtn = $("nextBtn");
    var startBtn = $("startBtn");
    var modal = $("startModal");
    var sReady = $("sReady");
    var confirmStart = $("confirmStart");
    var startOk = $("startOk");
    var okText = $("okText");

    $("fileCount").textContent = items.length + " 个";
    $("startModalRisk").hidden = true;

    function radioVal(name) {
      var el = document.querySelector('input[name="' + name + '"]:checked');
      return el ? el.value : "";
    }
    function nameText() {
      var m = radioVal("fname");
      if (m === "barcode") return "条码";
      if (m === "batch") return "批号";
      if (m === "custom") return "自定义：" + ($("bCustomName").value || "—");
      return "默认";
    }
    function formatText() {
      var f = radioVal("ffmt");
      return f === "excel" ? "EXCEL" : f === "csv" ? "CSV" : "NDA";
    }
    function waysText() {
      var out = [];
      if (timed.checked) out.push("定时 " + (interval.value || "—") + " min");
      if (fixed.checked) out.push("定点 " + (fixedAt.value || "—") + " 时");
      if (idle.checked) out.push("空闲");
      if (allDone.checked) out.push("工步完成");
      return out.length ? out.join(" · ") : "不自动备份";
    }
    function foldersText() {
      var a = [];
      if (folderNote.checked) a.push("备注");
      if (folderDate.checked) a.push("启动日期");
      return a.length ? "按 " + a.join(" / ") + " 建子文件夹" : "不建子文件夹";
    }
    function summary() {
      summaryEl.textContent = [ch, currentFile || "未选文件",
        barcode.value.trim() || "条码 —",
        dir.value.trim() || "备份目录未设置"].join(" · ");
    }

    function collect() {
      var errors = [], warns = [];
      if (!currentFile) errors.push({ tab: 0, msg: "还没有选择工步文件" });
      if (!dir.value.trim()) errors.push({ tab: 2, msg: "备份目录为空" });
      var m = radioVal("fname");
      if (m === "barcode" && !barcode.value.trim()) {
        errors.push({ tab: 1, msg: "文件名选了“条码”，但电池条码为空" });
      }
      if (m === "batch" && !batch.value.trim()) {
        errors.push({ tab: 1, msg: "文件名选了“批号”，但电池批号为空" });
      }
      if (timed.checked && !(Number(interval.value) > 0)) {
        errors.push({ tab: 2, msg: "定时备份间隔必须大于 0" });
      }
      if (fixed.checked) {
        var h = Number(fixedAt.value);
        if (!(h >= 0 && h <= 23)) errors.push({ tab: 2, msg: "定点备份时间点需在 0–23 时" });
      }
      if (!barcode.value.trim()) {
        warns.push({ tab: 1, msg: "电池条码为空：数据无法归属到具体电芯" });
      }
      if (!timed.checked && !fixed.checked && !idle.checked && !allDone.checked) {
        warns.push({ tab: 2, msg: "没有选任何备份方式：数据只留在 BTS 主机" });
      }
      if (blocked) errors.push({ tab: 3, msg: meta.reason });
      return { errors: errors, warns: warns };
    }

    function paintTabs() {
      var v = collect();
      tabs.forEach(function (t, i) {
        t.classList.remove("done", "error");
        if (v.errors.some(function (e) { return e.tab === i; })) t.classList.add("error");
        else if (visited[i] && i < 3) t.classList.add("done");
      });
      startBtn.disabled = v.errors.length > 0 || blocked;
      startBtn.title = blocked ? meta.reason : (v.errors[0] ? v.errors[0].msg : "");
      prevBtn.disabled = cur === 0;
    }

    function renderSteps(rows) {
      stepRows.innerHTML = rows.map(function (r) {
        return "<tr>" +
          '<td class="num">' + r.no + "</td>" +
          '<td class="' + (r.cls || "") + '">' + esc(r.name) + "</td>" +
          '<td class="dim">' + esc(r.time || "—") + "</td>" +
          '<td class="num">' + esc(r.v || "—") + "</td>" +
          '<td class="num">' + esc(r.i || "—") + "</td>" +
          '<td class="num">' + esc(r.cv || "—") + "</td>" +
          '<td class="num">' + esc(r.ci || "—") + "</td>" +
          '<td class="num">' + esc(r.cap || "—") + "</td>" +
          '<td class="num">' + esc(r.rate || "—") + "</td>" +
          '<td class="num">' + esc(r.cutrate || "—") + "</td>" +
          '<td class="other">' + esc(r.other || "").replace(/\n/g, "<br>") + "</td>" +
          "</tr>";
      }).join("");
    }

    function selectFile(name, btn) {
      currentFile = name;
      items.forEach(function (x) {
        var on = x === btn;
        x.classList.toggle("on", on);
        if (on) x.setAttribute("aria-current", "true");
        else x.removeAttribute("aria-current");
      });
      stepTitle.textContent = name;
      var rows = STEP_DATA[name] || BASE;
      renderSteps(rows);
      stepSub.textContent = rows.length + " 个工步 · 只读预览 · 来自 BTS 主机 · 表格可横向滚动";
      startStep.max = rows.length;
      if (Number(startStep.value) > rows.length) startStep.value = rows.length;
      if (Number(startStep.value) < 1) startStep.value = 1;
      summary();
      paintTabs();
    }

    function line(cls, text) {
      var ico = cls === "ok" ? "✓" : cls === "warn" ? "!" : "×";
      return '<div class="checkline ' + cls + '"><span class="ico">' + ico +
        "</span><span>" + esc(text) + "</span></div>";
    }

    function renderReview() {
      var v = collect();
      $("rChannel").textContent = ch + " · " + meta.state;
      $("rFile").textContent = currentFile || "—";
      $("rStart").textContent = startStep.value || "1";
      $("rBarcode").textContent = barcode.value.trim() || "—";
      $("rBatch").textContent = batch.value.trim() || "—";
      $("rCreator").textContent = creator.value.trim() || "—";
      $("rNote").textContent = note.value.trim() || "—";
      $("rDir").textContent = dir.value.trim() || "—";
      $("rName").textContent = nameText();
      $("rFolders").textContent = foldersText();
      $("rFmt").textContent = formatText();
      $("rWays").textContent = waysText();
      $("rChecks").innerHTML =
        line(currentFile ? "ok" : "bad", "工步文件：" + (currentFile || "未选择")) +
        line(dir.value.trim() ? "ok" : "bad", "备份目录：" + (dir.value.trim() || "未设置")) +
        line(barcode.value.trim() ? "ok" : "warn",
          barcode.value.trim() ? "电池条码：" + barcode.value.trim()
            : "电池条码为空：数据无法归属到具体电芯") +
        line(v.errors.some(function (e) { return e.tab === 1; }) ? "bad" : "ok",
          "文件名规则：" + nameText()) +
        line(waysText() === "不自动备份" ? "warn" : "ok", "备份方式：" + waysText()) +
        line(blocked ? "bad" : "ok", blocked ? meta.reason : "通道状态：已停止，可启动");
    }

    function go(i) {
      cur = Math.max(0, Math.min(3, i));
      tabs.forEach(function (t, k) {
        t.classList.toggle("on", k === cur);
        if (k === cur) t.setAttribute("aria-current", "step");
        else t.removeAttribute("aria-current");
        if (k <= cur) visited[k] = true;
      });
      panels.forEach(function (p, k) { p.hidden = k !== cur; });
      nextBtn.hidden = cur === 3;
      startBtn.hidden = cur !== 3;
      if (cur === 3) renderReview();
      paintTabs();
      summary();
      if (cur === 3) window.scrollTo(0, 0);
    }

    function onFormChange() {
      $("customNameWrap").hidden = radioVal("fname") !== "custom";
      interval.disabled = !timed.checked;
      fixedAt.disabled = !fixed.checked;
      summary();
      paintTabs();
      if (cur === 3) renderReview();
    }

    /* 文件列表 */
    items.forEach(function (b) {
      b.addEventListener("click", function () { selectFile(b.dataset.file, b); });
    });
    $("fileQ").addEventListener("input", function () {
      var q = $("fileQ").value.trim().toLowerCase();
      var n = 0;
      items.forEach(function (x) {
        var hit = !q || x.dataset.file.toLowerCase().indexOf(q) >= 0;
        x.hidden = !hit;
        if (hit) n++;
      });
      $("fileCount").textContent = q ? n + " / " + items.length + " 个" : items.length + " 个";
      $("fileEmpty").hidden = n !== 0;
    });
    $("fileRefresh").addEventListener("click", function () {
      toast("演示：重新读取 BTS 主机目录");
    });

    /* 表单 */
    Array.prototype.forEach.call(document.querySelectorAll(
      "#bBarcode,#bBatch,#bCreator,#bNote,#bDir,#bInterval,#bFixedAt,#bCustomName,#bMass,#bCap"),
      function (el) { el.addEventListener("input", onFormChange); });
    Array.prototype.forEach.call(document.querySelectorAll(
      'input[name="fname"],input[name="ffmt"],#bTimed,#bFixed,#bIdle,#bAllDone,#bFolderNote,#bFolderDate,#bRate'),
      function (el) { el.addEventListener("change", onFormChange); });
    startStep.addEventListener("input", function () { summary(); });
    startStep.addEventListener("change", function () {
      var n = Number(startStep.value) || 1;
      var max = Number(startStep.max) || 1;
      startStep.value = Math.max(1, Math.min(n, max));
      if (cur === 3) renderReview();
    });
    $("bBrowse").addEventListener("click", function () {
      toast("演示：目录选择需要 BTS 主机提供文件夹接口");
    });
    $("bReportCfg").addEventListener("click", function () {
      toast("演示：报表设置沿用 BTS 的报表配置");
    });

    /* 步骤切换 */
    tabs.forEach(function (t, i) {
      t.addEventListener("click", function () { go(i); });
    });
    prevBtn.addEventListener("click", function () { go(cur - 1); });
    nextBtn.addEventListener("click", function () {
      if (cur === 0 && !currentFile) { toast("先选择一个工步文件"); return; }
      go(cur + 1);
    });

    /* 启动确认 */
    function closeModal(restore) {
      if (modal.hidden) return;
      modal.hidden = true;
      if (restore) startBtn.focus();
    }
    startBtn.addEventListener("click", function () {
      var v = collect();
      if (v.errors.length) {
        var t = v.errors[0].tab;
        toast(v.errors[0].msg);
        if (t >= 0 && t < 3) go(t);
        return;
      }
      var dl = "";
      [["通道", ch + " · " + meta.state], ["工步文件", currentFile],
       ["起始工步", startStep.value], ["电池条码", barcode.value.trim() || "—"],
       ["备份目录", dir.value.trim() || "—"], ["文件格式", formatText()],
       ["备份方式", waysText()]].forEach(function (row) {
        dl += "<dt>" + esc(row[0]) + "</dt><dd>" + esc(row[1]) + "</dd>";
      });
      $("startModalDl").innerHTML = dl;
      var w = v.warns.map(function (x) { return x.msg; });
      $("startModalRisk").hidden = !w.length;
      $("startModalRisk").textContent = w.join("；");
      sReady.checked = false;
      confirmStart.disabled = true;
      modal.hidden = false;
      sReady.focus();
    });
    modal.addEventListener("click", function (e) {
      if (e.target.closest("[data-close]")) closeModal(true);
    });
    modal.addEventListener("keydown", function (e) {
      if (e.key === "Escape") { e.preventDefault(); closeModal(true); return; }
      if (e.key === "Tab") {
        var f = [sReady, modal.querySelector("[data-close]"), confirmStart];
        var i = f.indexOf(document.activeElement);
        e.preventDefault();
        var n = e.shiftKey ? (i - 1 + f.length) % f.length : (i + 1) % f.length;
        f[n].focus();
      }
    });
    sReady.addEventListener("change", function () {
      confirmStart.disabled = !sReady.checked;
    });
    confirmStart.addEventListener("click", function () {
      closeModal(false);
      startOk.hidden = false;
      okText.textContent = ch + " · " + currentFile;
      startBtn.disabled = true;
      startBtn.textContent = "已提交（演示）";
      nextBtn.disabled = true;
      toast("已提交启动（演示），未向 BTS 下发指令");
      window.scrollTo(0, 0);
    });

    selectFile(currentFile, items.filter(function (x) {
      return x.dataset.file === currentFile;
    })[0]);
    onFormChange();
    var wantStep = Number(qs.get("step"));
    if (qs.get("step") !== null && !isNaN(wantStep)) {
      go(Math.max(0, Math.min(3, wantStep)));
    } else {
      go(0);
    }
    /* 评审用：?modal=1 直接打开启动确认框 */
    if (qs.get("modal") === "1") {
      go(3);
      startBtn.click();
    }
  }

  /* ---------------- 启动 ---------------- */
  initDataPage();
  initReports();
  initQa();
  initGrid();
  initControlMenu();
  initStartPage();
  initAnalysis();
  initDetail();
})();
