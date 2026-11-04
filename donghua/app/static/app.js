/* 河海大学 · 电化学数据报告工作台 —— 前端逻辑（无构建、无外部依赖） */
(function () {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const L_ORDER = ["L11", "L12", "L31", "L31B", "L32", "L33", "L34", "L35", "L36",
                   "L42A", "L42B", "L42C", "L43A", "L43B", "L43C", "L43D", "L51", "L52"];
  const BLOCK_LABELS = {
    L11: "研究目标", L12: "验证项", L31: "CV 曲线判读", L31B: "CV 可逆性",
    L32: "扩散判读", L33: "EIS 界面判读", L34: "LSV 还原判读", L35: "LSV 氧化判读",
    L36: "证据强度", L42A: "成膜机制", L42B: "膜稳定性", L42C: "高电位氧化",
    L43A: "样品建议", L43B: "方法建议", L43C: "配方建议", L43D: "表征建议",
    L51: "局限", L52: "应用判断",
  };
  const P_LABELS = {
    P12B: "样品数说明", P21: "电池体系", P22: "仪器条件", P23: "工步引导",
    P23B: "解码对账", P24: "样品数", P31: "CV 数据", P32: "RS 数据",
    P33: "EIS 数据", P33B: "OCV 提醒", P34: "LSV 还原数据", P35: "LSV 氧化数据",
    P36: "横向对比数据", P41: "核心结论", P42D: "机制提醒", P51: "数值总结",
    PAPP1: "附录 A1", PAPP2: "附录 A2", PAPP3: "附录 A3",
  };
  const EIS_STATES = [["0.1C", "1圈"], ["0.1C", "3圈"], ["1C", "1圈"], ["1C", "50圈"]];
  const EIS_ELECS = ["STD", "1%PBSF"];
  const FIG_KEYS = [["cv", "CV 回线 + Randles–Sevcik"], ["eis", "EIS Nyquist 四状态"],
                    ["lsv_red", "LSV 还原"], ["lsv_ox", "LSV 氧化"]];
  const STAGES = [
    ["pull", "拉取", "拉取原始数据"],
    ["compute", "计算", "解析与计算"],
    ["figures", "图表", "图表生成"],
    ["ai", "撰写", "正文撰写"],
    ["render", "排版", "报告排版"],
    ["pdf", "PDF", "PDF 导出"],
  ];
  const STAGE_NAME = Object.fromEntries(STAGES.map((s) => [s[0], s[2]]));
  const SECTIONS = [
    { title: "1 实验目的", blocks: ["L11", "L12"] },
    { title: "3.1 CV", blocks: ["L31", "L31B"] },
    { title: "3.2 Randles–Sevcik", blocks: ["L32"] },
    { title: "3.3 EIS", blocks: ["L33"] },
    { title: "3.4 / 3.5 LSV", blocks: ["L34", "L35"] },
    { title: "3.6 横向对比", blocks: ["L36"] },
    { title: "4.2 机制", blocks: ["L42A", "L42B", "L42C"] },
    { title: "4.3 下一步", blocks: ["L43A", "L43B", "L43C", "L43D"] },
    { title: "5 总结", blocks: ["L51", "L52"] },
  ];
  const REPORT_SECTIONS = [
    { title: "1 实验目的", blocks: ["L11", "L12"] },
    { title: "2 实验方法", blocks: ["P21", "P22", "P23", "P23B", "P24"], tables: ["1", "2", "3"] },
    { title: "3.1 CV", blocks: ["L31", "P31", "L31B"], tables: ["4"], figs: ["1"] },
    { title: "3.2 Randles–Sevcik", blocks: ["P32", "L32"], tables: ["5"] },
    { title: "3.3 EIS", blocks: ["P33", "P33B", "L33"], tables: ["6"], figs: ["2"] },
    { title: "3.4 LSV 还原", blocks: ["P34", "L34"], figs: ["3"] },
    { title: "3.5 LSV 氧化", blocks: ["P35", "L35"], figs: ["4"] },
    { title: "3.6 横向对比", blocks: ["P36", "L36"], tables: ["8"] },
    { title: "4 结论与机制", blocks: ["P41", "L42A", "L42B", "L42C", "P42D", "L43A", "L43B", "L43C", "L43D"] },
    { title: "5 总结", blocks: ["P51", "L51", "L52"] },
    { title: "附录", blocks: ["PAPP1", "PAPP2", "PAPP3"], tables: ["A1"] },
  ];
  const EXAMPLES = ["用当前数据集生成分析报告", "打开报告库"];

  const state = {
    datasets: [], dataset: null,
    catalog: null, catalogLoaded: false, preview: null, overrides: {},
    job: null, es: null, lastSeq: -1, startTs: 0, timer: null,
    logs: 0, stream: "", done: false, hasPdf: false, progress: 0,
    activeTab: "run", autoSwitched: false, forcedTab: null,
    counters: { files: [0, 0], eis: [0, 16], lsv: [0, 12], figs: [0, 4], blocks: [0, 18] },
    eis: { points: [], fit: [], label: "", params: null, count: 0 },
    eisByRole: {}, eisPickKey: null,
    cv: { STD: [], "1%PBSF": [] },
    lsv: { STD: { "还原": null, "氧化": null }, "1%PBSF": { "还原": null, "氧化": null } },
    figs: {}, figQueue: {}, figTimer: {}, figFinal: {},
    assembly: null, outline: {}, metrics: null, metricsFull: null,
    stageTimes: {}, stageStart: {}, pdfInfo: null,
    charts: { eis: null, cv: null, lsv: null, pick: null }, timeline: [],
  };

  // ---------------------------------------------------------------- utils
  function api(path, opts) {
    return fetch(path, opts).then(async (r) => {
      const text = await r.text();
      let data = null;
      try { data = text ? JSON.parse(text) : null; } catch (e) { data = text; }
      if (!r.ok) throw new Error((data && data.detail) || data || r.statusText);
      return data;
    });
  }
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }
  function dsLabel(s) {
    const t = String(s == null ? "" : s);
    return /PBSF/.test(t) && /对比/.test(t) ? "电化学表征数据集" : t;
  }
  function fmtBytes(n) { return !n ? "0 MB" : (n / 1e6).toFixed(2) + " MB"; }
  function pad(n) { return n < 10 ? "0" + n : "" + n; }
  function fmtTime(s) { s = Math.max(0, Math.floor(s)); return pad(Math.floor(s / 60)) + ":" + pad(s % 60); }
  function fmtSci(x) {
    if (!isFinite(x)) return "—";
    const [m, e] = Number(x).toExponential(2).split("e");
    const sup = { "-": "⁻", "0": "⁰", "1": "¹", "2": "²", "3": "³", "4": "⁴", "5": "⁵", "6": "⁶", "7": "⁷", "8": "⁸", "9": "⁹" };
    return m + "×10" + [...e].map((c) => sup[c] || c).join("");
  }
  function fmtClock(ts) {
    const d = new Date(ts);
    if (isNaN(d.getTime())) return "--:--:--";
    try { return d.toLocaleTimeString("zh-CN", { hour12: false }); }
    catch (e) { return "--:--:--"; }
  }
  function toast(msg, bad) {
    const d = document.createElement("div");
    d.textContent = msg;
    d.style.cssText = "position:fixed;left:50%;bottom:28px;transform:translateX(-50%);z-index:99;" +
      "background:" + (bad ? "#8E2F2F" : "#0B2239") + ";color:#fff;padding:10px 18px;border-radius:10px;" +
      "font-size:13px;box-shadow:0 10px 30px rgba(0,0,0,.2);opacity:0;transition:.25s";
    document.body.appendChild(d);
    requestAnimationFrame(() => { d.style.opacity = "1"; });
    setTimeout(() => { d.style.opacity = "0"; setTimeout(() => d.remove(), 300); }, 2600);
  }

  // ---------------------------------------------------------------- routing
  function route() {
    const name = (location.hash.replace(/^#\/?/, "") || "home").split("?")[0];
    document.body.dataset.page = name;
    ["home", "datasets", "library", "help"].forEach((v) => {
      const el = $("view-" + v);
      if (el) el.hidden = v !== name;
    });
    document.querySelectorAll("[data-view]").forEach((a) => a.classList.toggle("active", a.dataset.view === name));
    if (!state.job) { $("tabBadgeRun").textContent = "待命"; $("tabBadgeRun").className = "tab-badge"; }
    const titles = { datasets: "数据集", library: "报告库", help: "使用说明" };
    const kicks = { datasets: "数据管理", library: "历史报告", help: "使用说明" };
    if (name === "home") {
      $("runTitle").textContent = state.job ? (state.done ? "报告已生成" : "正在生成报告") : "电化学数据报告工作台";
      if (!state.job) {
        $("wsMeta").textContent = "DH7006B · 台式电化学工作站";
        $("runTimer").textContent = "未开始";
        $("runStatus").textContent = "待命";
        $("runStatus").className = "pill";
      }
      $("topKicker").textContent = "DH7006B · CV / EIS / LSV";
      $("commandBar").hidden = false;
    } else {
      $("runTitle").textContent = "电化学数据报告工作台";
      $("topKicker").textContent = kicks[name] || "工作台";
      $("commandBar").hidden = true;
    }
    if (name === "library") loadLibrary();
    if (name === "datasets") loadCatalog();
  }
  window.addEventListener("hashchange", route);

  // ---------------------------------------------------------------- health
  function loadHealth() {
    const box = $("boxStatus"), text = $("boxStatusText");
    api("/api/health/box").then((d) => {
      if (d.ok) { box.classList.add("ok"); text.textContent = "盒子在线"; box.title = "模型：" + (d.models || []).join(", "); }
      else { box.classList.add("bad"); text.textContent = "盒子未连接"; box.title = d.error || ""; }
    }).catch(() => { box.classList.add("bad"); text.textContent = "盒子未连接"; });
  }

  // ---------------------------------------------------------------- datasets / catalog / builder
  function loadDatasets() {
    return api("/api/datasets").then((rows) => {
      state.datasets = rows;
      if (!rows.length) {
        $("dsName").textContent = "未发现数据集";
        $("dsDesc").textContent = "请到“数据集”页从盒子全量目录新建一份。";
        $("btnGenerate").disabled = true; $("btnMock").disabled = true;
        renderDatasetList();
        return null;
      }
      const saved = localStorage.getItem("dh_dataset");
      const chosen = rows.find((x) => x.id === saved) || rows.find((x) => x.id === "pbsf_compare") || rows[0];
      return api("/api/datasets/" + encodeURIComponent(chosen.id)).then((full) => {
        state.dataset = full;
        renderDatasetCard(); renderDatasetList();
        return full;
      });
    }).catch((e) => toast("读取数据集失败：" + e.message, true));
  }
  function dsStatusHtml(d) {
    const total = d.source_total != null ? d.source_total : (Array.isArray(d.files) ? d.files.length : (d.files || 0));
    const raw = d.raw_cached != null ? d.raw_cached : (d.cached || 0);
    const pre = d.precomputed_cached != null ? d.precomputed_cached : 0;
    return '<span>盒子源 <b>' + total + '/' + total + '</b></span>' +
      '<span>原始缓存 <b>' + raw + '/' + total + '</b></span>' +
      '<span class="ds-pre">预计算 <b>' + pre + '/' + total + '</b></span>';
  }
  function renderDatasetCard() {
    const d = state.dataset;
    if (!d) return;
    $("dsName").textContent = dsLabel(d.name);
    $("dsDesc").textContent = d.description || "";
    const files = Array.isArray(d.files) ? d.files.length : (d.files || 0);
    $("dsFiles").textContent = files;
    $("dsSize").textContent = fmtBytes(d.total_bytes || d.bytes || 0);
    $("dsGroups").textContent = (d.groups || []).length;
    $("dsGroupsRow").innerHTML = (d.groups || []).map((g) =>
      '<span class="group-chip">' + esc(g.name) + " <b>" + g.files + "</b></span>").join("");
    $("dsStatus").innerHTML = dsStatusHtml(d);
    $("integrity").className = "integrity";
    $("integrity").innerHTML = '<span class="mini-dot"></span> 点击“数据预检”核对盒子源与缓存';
    if (d.drift && d.drift.count) $("integrity").title = d.drift.count + " 个文件与旧快照哈希不同，解码指标已核对一致。";
  }
  function renderDatasetList() {
    const box = $("dsList");
    if (!box) return;
    if (!state.datasets.length) { box.innerHTML = '<div class="empty">还没有数据集。</div>'; return; }
    box.innerHTML = state.datasets.map((d) => {
      const cur = state.dataset && d.id === state.dataset.id;
      return '<div class="ds-item ' + (cur ? "current" : "") + '">' +
        '<div class="ds-item-name">' + esc(dsLabel(d.name)) + "</div>" +
        '<div class="ds-item-meta">' + (d.files || 0) + " 文件 · " + fmtBytes(d.bytes || 0) + "</div>" +
        '<div class="ds-status">' + dsStatusHtml(d) + "</div>" +
        '<div class="ds-item-actions">' +
        (cur ? '<span class="badge">当前</span>' : '<button class="btn ghost" data-use="' + esc(d.id) + '">设为当前</button>') +
        (d.id !== "pbsf_compare" ? '<button class="btn link" data-del="' + esc(d.id) + '">删除</button>' : "") +
        "</div></div>";
    }).join("");
    box.querySelectorAll("[data-use]").forEach((b) => b.onclick = () => setDataset(b.dataset.use));
    box.querySelectorAll("[data-del]").forEach((b) => b.onclick = () => {
      if (!confirm("删除这个数据集档案？（不会删除盒子数据）")) return;
      api("/api/datasets/" + encodeURIComponent(b.dataset.del), { method: "DELETE" })
        .then(() => loadDatasets()).catch((e) => toast(e.message, true));
    });
  }
  function setDataset(id) {
    return api("/api/datasets/" + encodeURIComponent(id)).then((full) => {
      state.dataset = full;
      localStorage.setItem("dh_dataset", id);
      renderDatasetCard(); renderDatasetList();
      toast("已切换数据集：" + dsLabel(full.name));
      return full;
    }).catch((e) => toast(e.message, true));
  }
  function preflight() {
    if (!state.dataset) return;
    const el = $("integrity");
    el.className = "integrity";
    el.innerHTML = '<span class="mini-dot"></span> 正在逐个校验 sha1…';
    api("/api/preflight/" + encodeURIComponent(state.dataset.id)).then((d) => {
      const total = d.total || 0;
      const raw = d.ok || 0;
      const pre = d.precomputed_ok || 0;
      if (pre === total && total > 0) {
        el.className = "integrity ok";
        el.innerHTML = '<span class="mini-dot"></span> 预计算可用 ' + pre + "/" + total +
          " · 原始缓存 " + raw + "/" + total + (raw < total ? "（生成时不需要）" : "");
      } else if (raw === total && total > 0) {
        el.className = "integrity ok";
        el.innerHTML = '<span class="mini-dot"></span> 原始缓存完整 ' + raw + "/" + total +
          " · 预计算 " + pre + "/" + total;
      } else {
        el.className = "integrity warn";
        el.innerHTML = '<span class="mini-dot"></span> 盒子源 ' + (d.source_total || total) + "/" + total +
          " · 原始缓存 " + raw + "/" + total + " · 预计算 " + pre + "/" + total +
          "；生成时从盒子准备";
      }
    }).catch((e) => {
      el.className = "integrity warn";
      el.innerHTML = '<span class="mini-dot"></span> 预检失败：' + esc(e.message);
    });
  }

  function loadCatalog(force) {
    if (!state.catalogLoaded || force) {
      const meta = $("catalogMeta");
      if (meta) meta.textContent = "正在读取盒子目录…";
      const p = force ? api("/api/catalog/refresh", { method: "POST" }) : api("/api/catalog");
      return p.then((d) => {
        state.catalog = d; state.catalogLoaded = true;
        if (meta) meta.textContent = d.summary.files + " 个文件 · " + d.summary.roots +
          " 个实验目录 · 扫描于 " + d.summary.scanned_at;
        populateSelects(d.roots);
        return d;
      }).catch((e) => { if (meta) meta.textContent = "目录读取失败：" + e.message; });
    }
    if (state.catalog) populateSelects(state.catalog.roots);
    return Promise.resolve(state.catalog);
  }
  function inferRoot(type) {
    const d = state.dataset;
    if (!d || !Array.isArray(d.files)) return null;
    const f = d.files.find((x) => x.kind === type.toLowerCase());
    if (!f) return null;
    const roots = (state.catalog && state.catalog.roots || []).filter((r) => r.type === type);
    let best = null;
    for (const r of roots) {
      if (f.rel.startsWith(r.root + "/") && (!best || r.root.length > best.length)) best = r.root;
    }
    return best;
  }
  function rootLabel(r) {
    const tail = r.date || r.root.split("/").slice(-1)[0];
    const sample = r.type === "CV" ? "" : (r.sample ? r.sample + "/" : "");
    return sample + tail;
  }
  function updateRootMeta() {
    const map = [["selCv", "CV", "cvRootMeta"], ["selEis", "EIS", "eisRootMeta"], ["selLsv", "LSV", "lsvRootMeta"]];
    for (const [id, type, metaId] of map) {
      const sel = $(id), meta = $(metaId);
      if (!sel || !meta) continue;
      const r = ((state.catalog && state.catalog.roots) || []).find((x) => x.type === type && x.root === sel.value);
      if (r) {
        meta.title = r.root;
        meta.innerHTML = "<b>" + r.dat + "</b> 个 .dat · " + r.files + " 个文件" +
          (r.sample ? " · " + esc(r.sample) : "") + (r.date ? " · " + esc(r.date) : "");
      } else {
        meta.removeAttribute("title");
        meta.textContent = sel.value ? "目录索引里找不到这个路径" : "请选择目录";
      }
    }
  }
  function updateGuideState() {
    const steps = [...document.querySelectorAll("#guideSteps li")];
    if (!steps.length) return;
    steps.forEach((s) => s.classList.remove("active", "done", "warn"));
    const ready = ["selCv", "selEis", "selLsv"].every((id) => $(id) && $(id).value);
    if (!ready) { steps[0].classList.add("active"); return; }
    steps[0].classList.add("done");
    if (state.preview && !state.preview.ok) {
      steps[1].classList.add("warn");
      return;
    }
    if (state.preview && state.preview.ok) {
      steps[1].classList.add("done");
      steps[2].classList.add("active");
    } else {
      steps[1].classList.add("active");
    }
  }
  function useCurrentRoots() {
    let found = 0;
    const map = [["selCv", "CV"], ["selEis", "EIS"], ["selLsv", "LSV"]];
    for (const [id, type] of map) {
      const sel = $(id);
      const root = inferRoot(type);
      if (sel && root) { sel.value = root; if (sel.value === root) found += 1; }
    }
    state.overrides = {}; state.preview = null;
    $("previewBox").hidden = true;
    updateRootMeta(); updateGuideState();
    toast(found === 3 ? "已填入当前数据集的三个目录" : "当前数据集缺少目录，请手动选择", found !== 3);
  }
  function populateSelects(roots) {
    const map = { CV: "selCv", EIS: "selEis", LSV: "selLsv" };
    for (const [type, id] of Object.entries(map)) {
      const sel = $(id);
      if (!sel) continue;
      const rows = (roots || []).filter((r) => r.type === type);
      sel.innerHTML = rows.map((r) =>
        '<option value="' + esc(r.root) + '" title="' + esc(r.root) + '">' +
        esc(rootLabel(r)) + "</option>").join("");
      const guess = inferRoot(type);
      if (guess && rows.some((r) => r.root === guess)) sel.value = guess;
      else if (rows.length) sel.value = rows[0].root;
    }
    updateRootMeta();
    updateGuideState();
  }
  function builderSpec() {
    const date = ($("dsDate") && $("dsDate").value || "").trim();
    const name = ($("dsNameInput") && $("dsNameInput").value || "").trim() || ("表征数据集 " + (date || ""));
    return {
      name: name.trim(),
      cv_root: $("selCv").value, eis_root: $("selEis").value, lsv_root: $("selLsv").value,
      overrides: state.overrides, date: date || null,
      hc_mg: parseFloat($("dsMass").value) || null,
      area_cm2: parseFloat($("dsArea").value) || null,
    };
  }
  function previewDataset() {
    const spec = builderSpec();
    if (!spec.cv_root || !spec.eis_root || !spec.lsv_root) { toast("请先选择三个目录", true); return; }
    const btn = $("btnPreview"); btn.disabled = true;
    api("/api/datasets/preview", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(spec),
    }).then((pv) => {
      state.preview = pv;
      if (!$("dsDate").value) {
        const now = new Date();
        $("dsDate").value = now.getFullYear() + "-" + pad(now.getMonth() + 1);
      }
      if (!$("dsNameInput").value) $("dsNameInput").value = "表征数据集 " + $("dsDate").value;
      renderPreview(pv);
    }).catch((e) => toast("匹配失败：" + e.message, true))
      .finally(() => { btn.disabled = false; });
  }
  function shortRel(rel) {
    const s = String(rel || "");
    return s.length > 76 ? "…" + s.slice(-76) : s;
  }
  function renderPreview(pv) {
    state.preview = pv;
    $("previewBox").hidden = false;
    const c = $("completeness");
    if (pv.ok) {
      c.className = "completeness ok";
      c.textContent = "角色完整：" + pv.totals.matched + " / " + pv.totals.expected +
        "（CV 2 · EIS 16 · LSV 12），可以保存。";
    } else {
      c.className = "completeness bad";
      c.textContent = "角色不完整：缺 " + pv.missing.length + " 个 —— " +
        pv.missing.slice(0, 8).map((m) => m.label).join("；") +
        (pv.missing.length > 8 ? " …" : "") + "。请在明细里手动指定，或换目录。";
    }
    const groups = {
      cv: { label: "CV", hint: "STD + 1% PBSF", done: 0, total: 0 },
      eis: { label: "EIS", hint: "4 状态 × 2 电解液 × 2 平行", done: 0, total: 0 },
      lsv: { label: "LSV", hint: "2 方向 × 2 电解液 × 3 平行", done: 0, total: 0 },
    };
    (pv.roles || []).forEach((r) => {
      const g = groups[String(r.key || "").split(":")[0]];
      if (!g) return;
      g.total += 1;
      if (r.rel) g.done += 1;
    });
    $("roleSummary").innerHTML = Object.values(groups).map((g) => {
      const ok = g.total > 0 && g.done === g.total;
      const pct = g.total ? Math.round(100 * g.done / g.total) : 0;
      return '<div class="role-summary-card ' + (ok ? "ok" : "bad") + '">' +
        '<div class="rs-top"><b>' + g.label + "</b><span>" + g.done + " / " + g.total + "</span></div>" +
        '<div class="rs-bar"><i style="width:' + pct + '%"></i></div>' +
        "<small>" + esc(g.hint) + "</small></div>";
    }).join("");
    const candidates = pv.candidates || [];
    const optionsFor = (r) => {
      const isOverride = r.rel && r.auto_rel && r.rel !== r.auto_rel;
      let html = '<option value=""' + (isOverride ? "" : " selected") + ">" +
        (r.auto_rel ? "自动：" + shortRel(r.auto_rel) : "自动匹配（无）") + "</option>";
      html += candidates.map((c2) =>
        '<option value="' + esc(c2.rel) + '"' +
        (isOverride && r.rel === c2.rel ? " selected" : "") + ">" +
        esc(shortRel(c2.rel)) + "</option>").join("");
      return html;
    };
    $("roleTable").innerHTML = pv.roles.map((r) => {
      const badge = r.rel ? '<span class="badge">已匹配</span>' : '<span class="badge missing">缺失</span>';
      return '<div class="role-row"><span class="role-label">' + esc(r.label) + "</span>" +
        '<span class="role-file" title="' + esc(r.rel || "") + '">' +
        esc(r.rel ? shortRel(r.rel) : "—") + "</span>" +
        '<span class="role-control">' + badge +
        '<select data-role="' + esc(r.key) + '">' + optionsFor(r) + "</select></span></div>";
    }).join("");
    $("roleTable").querySelectorAll("select[data-role]").forEach((s) => {
      s.onchange = () => {
        const k = s.dataset.role;
        if (s.value) state.overrides[k] = s.value; else delete state.overrides[k];
        previewDataset();
      };
    });
    $("btnSaveDataset").disabled = !pv.ok;
    $("saveHint").textContent = pv.ok ? "保存后会新增一份数据集档案，并设为当前数据集。" : "补齐缺失角色后才能保存。";
    updateGuideState();
  }
  function saveDataset() {
    if (!state.preview || !state.preview.ok) { toast("角色还不完整", true); return; }
    const btn = $("btnSaveDataset");
    const oldText = btn.textContent;
    btn.disabled = true; btn.textContent = "正在保存…";
    $("saveHint").textContent = "正在写入数据集档案…";
    api("/api/datasets/build", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(builderSpec()),
    }).then((r) => {
      const id = r.dataset.id;
      localStorage.setItem("dh_dataset", id);
      state.overrides = {};
      return api("/api/datasets/" + encodeURIComponent(id)).then((full) => {
        state.dataset = full;
        renderDatasetCard();
        return loadDatasets();
      }).then(() => {
        location.hash = "#/home";
        toast("数据集已保存并设为当前");
      });
    }).catch((e) => {
      toast("保存失败：" + e.message, true);
      $("saveHint").textContent = "保存失败：" + e.message;
    }).finally(() => {
      btn.disabled = false; btn.textContent = oldText;
    });
  }

  // ---------------------------------------------------------------- workspace
  function renderPipeline() {
    $("pipeline").innerHTML = STAGES.map(([id, short, name], i) => {
      const node = '<div class="pipe-node" data-stage="' + id + '">' +
        '<span class="pipe-dot">' + (i + 1) + '</span>' +
        '<span class="pipe-name" title="' + esc(name) + '">' + esc(short) + '</span>' +
        '<span class="pipe-meta" data-meta="' + id + '">等待</span></div>';
      return i < STAGES.length - 1 ? node + '<span class="pipe-link" data-link="' + id + '"></span>' : node;
    }).join("");
  }
  function setPipeline(stage, status, meta) {
    const node = document.querySelector('.pipe-node[data-stage="' + stage + '"]');
    if (!node) return;
    node.classList.remove("active", "done", "error");
    if (status) node.classList.add(status);
    if (meta != null) {
      const m = node.querySelector('[data-meta="' + stage + '"]');
      if (m) m.textContent = meta;
    }
    const idx = STAGES.findIndex((s) => s[0] === stage);
    document.querySelectorAll(".pipe-link").forEach((l, i) => {
      l.classList.remove("done", "active");
      const left = STAGES[i][0];
      const leftNode = document.querySelector('.pipe-node[data-stage="' + left + '"]');
      if (leftNode && leftNode.classList.contains("done")) l.classList.add("done");
      if (leftNode && leftNode.classList.contains("done") && i + 1 <= idx) l.classList.add("done");
      if (i === idx - 1 && status === "active") l.classList.add("active");
    });
  }

  function renderCounters() {
    const items = [
      ["files", "文件"], ["eis", "EIS 拟合"], ["lsv", "LSV 曲线"], ["figs", "图表"], ["blocks", "正文块"],
    ];
    $("counterGrid").innerHTML = items.map(([k, label]) =>
      '<div class="counter" data-counter="' + k + '"><b>0/0</b><span>' + label + "</span></div>").join("");
    Object.keys(state.counters).forEach((k) => setCounter(k, state.counters[k][0], state.counters[k][1], false));
  }
  function setCounter(key, done, total, bump) {
    state.counters[key] = [done, total];
    const el = document.querySelector('[data-counter="' + key + '"]');
    if (!el) return;
    el.querySelector("b").textContent = done + "/" + total;
    if (bump) { el.classList.remove("bump"); void el.offsetWidth; el.classList.add("bump"); }
  }

  function setRing(p, stageLabel) {
    p = Math.max(0, Math.min(100, Number(p) || 0));
    state.progress = Math.max(state.progress, p);
    $("ring").style.setProperty("--p", state.progress);
    $("pctNum").textContent = Math.round(state.progress);
    if (stageLabel) $("stageLabel").textContent = stageLabel;
  }

  function baseAxis(name, pos) {
    const isY = pos === "y";
    return {
      type: "value", name: name,
      nameLocation: "middle",
      nameGap: isY ? 38 : 26,
      nameRotate: isY ? 90 : 0,
      nameTextStyle: { fontSize: 9.5, color: "#6C8497" },
      axisLine: { lineStyle: { color: "#C9DDEB" } },
      axisLabel: { color: "#6C8497", fontSize: 8.5, hideOverlap: true, margin: 8 },
      splitLine: { lineStyle: { color: "#EAF2F8" } },
    };
  }
  function initCharts() {
    if (!window.echarts || !$("eisChart")) return;
    disposeCharts();
    const C = state.charts;
    C.eis = echarts.init($("eisChart"));
    C.eis.setOption({
      animationDuration: 350,
      grid: { left: 56, right: 20, top: 32, bottom: 46 },
      tooltip: { trigger: "item", backgroundColor: "#FFFFFF", borderColor: "#DCE9F3", textStyle: { color: "#0F2A3D" } },
      xAxis: baseAxis("Z′ (Ω)", "x"),
      yAxis: baseAxis("−Z″ (Ω)", "y"),
      series: [
        { name: "实测", type: "scatter", data: [], symbolSize: 4, itemStyle: { color: "#0D71AD" } },
        { name: "拟合", type: "line", data: [], showSymbol: false, lineStyle: { color: "#C9891B", width: 2 } },
      ],
    });
    C.cv = echarts.init($("cvChart"));
    C.cv.setOption({
      animationDuration: 350,
      grid: { left: 56, right: 18, top: 30, bottom: 42 },
      tooltip: { trigger: "axis", backgroundColor: "#FFFFFF", borderColor: "#DCE9F3", textStyle: { color: "#0F2A3D" } },
      xAxis: baseAxis("E / V", "x"),
      yAxis: baseAxis("I / mA", "y"),
      series: [],
    });
    C.lsv = echarts.init($("lsvChart"));
    C.lsv.setOption({
      animationDuration: 350,
      grid: { left: 56, right: 18, top: 30, bottom: 42 },
      tooltip: { trigger: "axis", backgroundColor: "#FFFFFF", borderColor: "#DCE9F3", textStyle: { color: "#0F2A3D" } },
      xAxis: baseAxis("E / V", "x"),
      yAxis: baseAxis("j / (mA·cm⁻²)", "y"),
      series: [],
    });
    C.pick = echarts.init($("eisPickChart"));
    C.pick.setOption({
      animationDuration: 300,
      grid: { left: 56, right: 22, top: 34, bottom: 46 },
      tooltip: { trigger: "item", backgroundColor: "#FFFFFF", borderColor: "#DCE9F3", textStyle: { color: "#0F2A3D" } },
      legend: { top: 6, right: 10, itemWidth: 14, itemHeight: 8, textStyle: { color: "#6C8497", fontSize: 9 } },
      xAxis: baseAxis("Z′ (Ω)", "x"),
      yAxis: baseAxis("−Z″ (Ω)", "y"),
      series: [
        { name: "实测", type: "scatter", data: [], symbolSize: 4, itemStyle: { color: "#94A3B8" } },
        { name: "3RQ 主拟合", type: "line", data: [], showSymbol: false, lineStyle: { color: "#0D71AD", width: 2 } },
      ],
    });
  }
  function disposeCharts() {
    ["eis", "cv", "lsv", "pick"].forEach((k) => { if (state.charts[k]) { state.charts[k].dispose(); state.charts[k] = null; } });
  }
  function resizeCharts() {
    ["eis", "cv", "lsv", "pick"].forEach((k) => { if (state.charts[k]) state.charts[k].resize(); });
  }

  function renderMatrix() {
    const rows = [];
    for (const [rate, cyc] of EIS_STATES) {
      rows.push('<div class="eis-row"><span class="matrix-label">' + rate + " · " + cyc + "</span>" +
        EIS_ELECS.map((elec) => {
          const title = (elec === "STD" ? "STD" : "1% PBSF") + " · " + rate + " · " + cyc;
          return '<div class="eis-cell" data-cell="' + elec + '|' + rate + '|' + cyc + '">' +
            '<div class="cell-title">' + esc(title) + "</div>" +
            '<div class="rep-row"><span class="rep" data-rep="' + elec + "|" + rate + "|" + cyc + '|1">1</span>' +
            '<span class="rep" data-rep="' + elec + "|" + rate + "|" + cyc + '|2">2</span></div></div>';
        }).join("") + "</div>");
    }
    $("eisMatrix").innerHTML = rows.join("");
    $("eisCount").textContent = "0 / 16";
    $("eisMatrix").querySelectorAll(".rep").forEach((rep) => {
      rep.onclick = () => selectEisRole(rep.dataset.rep);
    });
  }
  function eisRoleLabel(key) {
    const [elec, rate, cyc, rep] = String(key).split("|");
    return (elec === "STD" ? "STD" : "1% PBSF") + " · " + rate + " · " + cyc + " · #" + rep;
  }
  function selectEisRole(key) {
    state.eisPickKey = key;
    document.querySelectorAll(".rep.selected").forEach((x) => x.classList.remove("selected"));
    document.querySelectorAll(".eis-cell.selected").forEach((x) => x.classList.remove("selected"));
    const [elec, rate, cyc] = String(key).split("|");
    const rep = document.querySelector('.rep[data-rep="' + key + '"]');
    const cell = document.querySelector('.eis-cell[data-cell="' + elec + "|" + rate + "|" + cyc + '"]');
    if (rep) rep.classList.add("selected");
    if (cell) cell.classList.add("selected");
    $("eisPickLabel").textContent = eisRoleLabel(key);
    const d = state.eisByRole[key];
    const chart = state.charts.pick;
    if (!d) {
      $("eisPickEmpty").hidden = false;
      $("eisPickEmpty").innerHTML = "<b>该角色尚未完成拟合</b><span>完成后会自动显示</span>";
      $("eisPickParams").textContent = "等待该角色的 3RQ 拟合结果";
      if (chart) chart.setOption({ series: [{ data: [] }, { data: [] }] });
      return;
    }
    $("eisPickEmpty").hidden = true;
    const p3 = d.params3 || d.params2 || {};
    const fit = d.fit3 && d.fit3.length ? d.fit3 : (d.fit2 || []);
    $("eisPickParams").innerHTML =
      '<span class="param">Rs <b>' + (p3.Rs || 0).toFixed(2) + " Ω</b></span>" +
      '<span class="param">Rf <b>' + (p3.Rf || 0).toFixed(2) + " Ω</b></span>" +
      '<span class="param">Rct <b>' + (p3.Rct || 0).toFixed(0) + " Ω</b></span>" +
      '<span class="param">R3 <b>' + (p3.R3 || 0).toFixed(0) + " Ω</b></span>" +
      '<span class="param">α<sub>ct</sub> <b>' + (p3.alpha_ct || 0).toFixed(2) + "</b></span>" +
      '<span class="param">RMSE <b>' + ((d.rmse3 || 0) * 100).toFixed(1) + "%</b></span>" +
      '<span class="param">报告表按 3RQ</span>';
    if (chart) {
      chart.setOption({ series: [
        { data: d.points || [] },
        { data: fit },
      ] });
    }
  }
  function markEis(e, status) {
    const key = e.elec + "|" + e.rate + "|" + e.cyc + "|" + e.rep;
    const rep = document.querySelector('.rep[data-rep="' + key + '"]');
    const cell = document.querySelector('.eis-cell[data-cell="' + e.elec + "|" + e.rate + "|" + e.cyc + '"]');
    if (rep) {
      rep.classList.remove("active", "done");
      rep.classList.add(status === "start" ? "active" : "done");
      if (state.eisPickKey === key) rep.classList.add("selected");
    }
    if (cell) {
      const done = cell.querySelectorAll(".rep.done").length;
      cell.classList.toggle("done", done === 2);
      cell.classList.toggle("active", status === "start");
      if (state.eisPickKey && state.eisPickKey.indexOf(e.elec + "|" + e.rate + "|" + e.cyc + "|") === 0) {
        cell.classList.add("selected");
      }
    }
    if (status === "done") {
      const done = document.querySelectorAll(".rep.done").length;
      state.eis.count = done;
      $("eisCount").textContent = done + " / 16";
      setCounter("eis", done, 16, true);
      setPipeline("compute", "active", done + "/16");
      if (state.eisPickKey === key) selectEisRole(key);
    }
  }

  function renderFigCards() {
    $("figLiveGrid").innerHTML = FIG_KEYS.map(([key, name]) =>
      '<div class="fig-live-card" data-figcard="' + key + '">' +
        '<div class="fig-live-head"><span>' + esc(name) + '</span><span data-figstatus="' + key + '">排队中</span></div>' +
        '<div class="fig-live-img"><span class="skeleton"></span>' +
          '<div class="fig-live-empty" data-figempty="' + key + '"><b>排队中</b><span>等待计算完成</span></div>' +
          '<img data-figimg="' + key + '" alt=""></div>' +
        '<div class="fig-steps" data-figsteps="' + key + '">' +
        ["画布", "曲线", "拟合", "标注"].map((s) => '<span class="fs">' + s + "</span>").join("") +
        "</div></div>").join("");
    state.figs = {}; state.figQueue = {}; state.figTimer = {}; state.figFinal = {};
    $("figCount").textContent = "0 / 4";
    $("figStage").textContent = "等待计算";
  }
  function figUrl(jid, url) {
    const base = String(url || "").split("/").pop();
    if (url.includes("/frames/")) return "/api/jobs/" + jid + "/frame/" + base;
    return "/api/jobs/" + jid + "/assets/" + base;
  }
  function figFrame(e) {
    const q = state.figQueue[e.fig] || (state.figQueue[e.fig] = []);
    q.push(e);
    playFrames(e.fig);
  }
  function playFrames(key) {
    if (state.figTimer[key]) return;
    const q = state.figQueue[key] || [];
    const card = document.querySelector('[data-figcard="' + key + '"]');
    if (!card) return;
    const img = card.querySelector('[data-figimg="' + key + '"]');
    const steps = card.querySelectorAll('[data-figsteps="' + key + '"] .fs');
    const status = card.querySelector('[data-figstatus="' + key + '"]');
    const tick = () => {
      const item = q.shift();
      if (item) {
        img.src = figUrl(state.job.id, item.url);
        img.classList.add("shown");
        card.classList.add("has-img");
        const idx = Math.min(steps.length, Math.max(1, item.step || 1));
        steps.forEach((s, i) => { s.classList.toggle("on", i === idx - 1); s.classList.toggle("ok", i < idx - 1); });
        status.textContent = item.label || "绘制中";
        state.figTimer[key] = setTimeout(tick, 360);
        return;
      }
      if (state.figFinal[key]) {
        img.src = figUrl(state.job.id, state.figFinal[key]);
        img.classList.add("shown");
        steps.forEach((s) => { s.classList.remove("on"); s.classList.add("ok"); });
        card.classList.remove("active"); card.classList.add("done");
        status.textContent = "完成";
        state.figTimer[key] = null;
        return;
      }
      state.figTimer[key] = null;
    };
    state.figTimer[key] = setTimeout(tick, 220);
  }
  function figStart(e) {
    const card = document.querySelector('[data-figcard="' + e.fig + '"]');
    if (card) card.classList.add("active");
    const st = document.querySelector('[data-figstatus="' + e.fig + '"]');
    if (st) st.textContent = "绘制中";
    const empty = document.querySelector('[data-figempty="' + e.fig + '"]');
    if (empty) empty.innerHTML = "<b>绘制中</b><span>正在生成中间帧</span>";
    $("figStage").textContent = "绘制中";
    addTimeline("fig", "图表 · 开始：" + e.name);
    setPipeline("figures", "active", (e.index - 1) + "/4");
  }
  function figDone(e) {
    state.figFinal[e.fig] = e.url;
    const card = document.querySelector('[data-figcard="' + e.fig + '"]');
    if (card) card.classList.add("done");
    playFrames(e.fig);
    state.counters.figs[0] += 1;
    setCounter("figs", state.counters.figs[0], 4, true);
    $("figCount").textContent = state.counters.figs[0] + " / 4";
    $("figStage").textContent = state.counters.figs[0] >= 4 ? "完成" : "绘制中";
    setPipeline("figures", "active", state.counters.figs[0] + "/4");
    addTimeline("fig", "图表 · 完成：" + e.name);
  }

  function renderOutline() {
    $("outlineList").innerHTML = SECTIONS.map((s, i) =>
      '<div class="outline-row" data-outline="' + i + '">' +
      '<div class="outline-top"><span>' + esc(s.title) + '</span><span data-ocount="' + i + '">0/' + s.blocks.length + "</span></div>" +
      '<div class="outline-bar"><i data-obar="' + i + '"></i></div></div>').join("");
    state.outline = {};
    updateOutline();
  }
  function updateOutline(activeBlock) {
    let totalDone = 0;
    SECTIONS.forEach((s, i) => {
      const done = s.blocks.filter((b) => state.outline[b] === "done").length;
      totalDone += done;
      const row = document.querySelector('[data-outline="' + i + '"]');
      if (!row) return;
      row.classList.toggle("done", done === s.blocks.length);
      row.classList.toggle("active", !!activeBlock && s.blocks.includes(activeBlock));
      const cnt = row.querySelector('[data-ocount="' + i + '"]');
      if (cnt) cnt.textContent = done + "/" + s.blocks.length;
      const bar = row.querySelector('[data-obar="' + i + '"]');
      if (bar) bar.style.width = Math.round(100 * done / s.blocks.length) + "%";
    });
    $("outlineCount").textContent = totalDone + " / 18";
  }
  function renderAssembly(e) {
    state.assembly = e;
    const blocks = e.blocks || [];
    const pDone = blocks.filter((b) => !L_ORDER.includes(b)).length;
    $("assemblyGrid").innerHTML = blocks.map((b) => {
      const isL = L_ORDER.includes(b);
      const label = isL ? (BLOCK_LABELS[b] || b) : (P_LABELS[b] || b);
      return '<span class="asm-cell ' + (isL ? "l" : "p done") + '" data-asm="' + b + '" title="' +
        b + " · " + esc(label) + '">' + esc(label) + "</span>";
    }).join("");
    $("assemblyCount").textContent = pDone + " / " + blocks.length;
    renderReportStructure();
  }
  function asmUpdate(bid, status) {
    const cell = document.querySelector('[data-asm="' + bid + '"]');
    if (cell) {
      cell.classList.remove("active", "done");
      if (status) cell.classList.add(status);
    }
    if (status === "done") {
      const total = state.assembly ? state.assembly.blocks.length : 37;
      let done = document.querySelectorAll(".asm-cell.done").length;
      $("assemblyCount").textContent = done + " / " + total;
    }
  }
  function renderReportStructure() {
    const box = $("reportStructure");
    if (!box) return;
    box.innerHTML = "<h3>报告结构（只读）</h3>" + REPORT_SECTIONS.map((s) => {
      const chips = (s.blocks || []).map((b) =>
        '<span class="rs-block ' + (L_ORDER.includes(b) ? "l" : "") + '">' + esc(b) + " " + esc(BLOCK_LABELS[b] || P_LABELS[b] || "") + "</span>").join("") +
        (s.tables || []).map((t) => '<span class="rs-block t">表 ' + esc(t) + "</span>").join("") +
        (s.figs || []).map((f) => '<span class="rs-block f">图 ' + esc(f) + "</span>").join("");
      return '<div class="rs-row"><span class="rs-title">' + esc(s.title) + "</span>" +
        '<span class="rs-blocks">' + chips + "</span></div>";
    }).join("");
  }

  function addTimeline(cat, text, ts) {
    if (!text) return;
    const stamp = ts || new Date().toISOString();
    state.timeline.push({ cat, text, ts: stamp });
    if (state.timeline.length > 200) state.timeline.shift();
    const box = $("timeline");
    if (!box) return;
    const div = document.createElement("div");
    div.className = "tl-item";
    div.innerHTML = '<span class="tl-time">' + esc(fmtClock(stamp)) + "</span>" +
      '<span class="tl-cat ' + esc(cat) + '">' + ({
        stage: "阶段", compute: "计算", fig: "图表", ai: "撰写",
        warn: "校验", pdf: "导出", log: "日志",
      }[cat] || "日志") + "</span>" +
      '<span class="tl-text" title="' + esc(text) + '">' + esc(text) + "</span>";
    box.appendChild(div);
    while (box.children.length > 200) box.removeChild(box.firstChild);
    box.scrollTop = box.scrollHeight;
    $("timelineCount").textContent = state.timeline.length;
  }

  function pushStream(text) {
    state.stream += text;
    if (state.stream.length > 12000) state.stream = state.stream.slice(-12000);
    $("streamText").innerHTML = esc(state.stream) + '<span class="cursor">▍</span>';
    const pre = $("streamText");
    pre.scrollTop = pre.scrollHeight;
  }
  function pushLog(text) {
    state.logs += 1;
    $("logCount").textContent = state.logs;
    const pre = $("logText");
    pre.textContent += (pre.textContent ? "\n" : "") + text;
    pre.scrollTop = pre.scrollHeight;
  }
  function updateBlockCount() {
    const n = document.querySelectorAll(".block-chip.done, .block-chip.degraded").length;
    $("blockCount").textContent = n + " / 18";
    setCounter("blocks", n, 18, true);
    setPipeline("ai", "active", n + "/18");
    if (state.metrics) renderQuality(state.metrics);
  }

  // ---------------------------------------------------------------- tabs
  function setTab(name, user) {
    if (name !== "run" && name !== "results") name = "results";
    if (name === "results" && $("tabBtnResults").disabled) return;
    state.activeTab = name;
    ["run", "results"].forEach((t) => {
      const panel = $("tab-" + t);
      if (panel) panel.hidden = t !== name;
      const btn = $("tabBtn" + t.charAt(0).toUpperCase() + t.slice(1));
      if (btn) btn.classList.toggle("active", t === name);
    });
    if (name === "run") setTimeout(resizeCharts, 30);
    if (user) state.autoSwitched = true;
  }
  function enableTab(name) {
    if (name !== "results") return;
    const btn = $("tabBtnResults");
    if (btn) btn.disabled = false;
    const badge = $("tabBadgeResults");
    if (badge) { badge.textContent = "就绪"; badge.className = "tab-badge done"; }
  }

  // ---------------------------------------------------------------- start / reset
  function renderBlocks() {
    $("blocks").innerHTML = L_ORDER.map((id) =>
      '<span class="block-chip" data-block="' + id + '" title="' + id + '">' + esc(BLOCK_LABELS[id] || id) + "</span>").join("");
    $("blockCount").textContent = "0 / 18";
  }
  function resetWorkspace() {
    state.stream = ""; state.logs = 0; state.lastSeq = -1; state.done = false;
    state.hasPdf = false; state.hasPreview = false; state.progress = 0; state.activeTab = "run";
    state.autoSwitched = false; state.timeline = []; state.metrics = null; state.metricsFull = null;
    state.stageTimes = {}; state.stageStart = {}; state.pdfInfo = null;
    state.counters = { files: [0, 0], eis: [0, 16], lsv: [0, 12], figs: [0, 4], blocks: [0, 18] };
    state.eis = { points: [], fit: [], label: "", params: null, count: 0 };
    state.eisByRole = {}; state.eisPickKey = null;
    state.cv = { STD: [], "1%PBSF": [] };
    state.lsv = { STD: { "还原": null, "氧化": null }, "1%PBSF": { "还原": null, "氧化": null } };
    state.assembly = null; state.outline = {};
    $("streamText").innerHTML = '<span class="cursor">▍</span>';
    $("streamBlock").textContent = "—";
    $("logText").textContent = ""; $("logCount").textContent = "0";
    $("errorBox").hidden = true;
    $("pctNum").textContent = "0"; $("ring").style.setProperty("--p", 0);
    $("stageLabel").textContent = "等待开始";
    $("currentAction").textContent = "等待开始…";
    $("runStatus").className = "pill"; $("runStatus").textContent = "准备中";
    $("tabBadgeRun").textContent = "进行中"; $("tabBadgeRun").className = "tab-badge";
    $("tabBadgeResults").textContent = "等待"; $("tabBadgeResults").className = "tab-badge";
    $("tabBtnResults").disabled = true;
    $("btnTopPdf").disabled = true; $("btnTopDownload").disabled = true;
    $("timeline").innerHTML = ""; $("timelineCount").textContent = "0";
    $("kpiGrid").innerHTML = ""; $("qualityGrid").innerHTML = "";
    $("traceCard").innerHTML = ""; $("stageTimes").innerHTML = "";
    $("deliveryCard").hidden = true; $("deliveryCard").classList.remove("no-poster");
    $("deliverySamples").textContent = "CV n=1 · EIS n=2 · LSV n=3";
    $("deliveryDataset").textContent = "";
    $("pdfPoster").removeAttribute("src");
    $("pdfPosterWrap").hidden = true; $("pdfFallback").hidden = true;
    $("pdfFrame").removeAttribute("src"); $("pdfFrame").hidden = true;
    $("htmlFrame").removeAttribute("src"); $("htmlFrame").hidden = true;
    $("pdfMeta").textContent = "—";
    $("btnGoReport").disabled = true; $("btnDownloadPdf").disabled = true;
    $("btnGoInline").disabled = true; $("btnGoHtmlInline").disabled = true;
    ["btnOpenHtml", "btnPackage"].forEach((id) => { const el = $(id); if (el) el.href = "#"; });
    ["eisEmpty", "cvEmpty", "lsvEmpty"].forEach((id) => { const el = $(id); if (el) el.hidden = false; });
    $("eisPickLabel").textContent = "点击矩阵中的 #1 / #2";
    $("eisPickEmpty").hidden = false;
    $("eisPickEmpty").innerHTML = "<b>点击矩阵中的 #1 / #2</b><span>查看该角色的 3RQ 拟合</span>";
    $("eisPickParams").textContent = "选择矩阵中的平行样后显示参数";
    $("figStage").textContent = "等待计算";
    renderBlocks(); renderPipeline(); renderCounters(); renderMatrix(); renderFigCards(); renderOutline(); renderReportStructure();
    state.counters.files[1] = state.dataset && Array.isArray(state.dataset.files) ? state.dataset.files.length : 30;
    setCounter("files", 0, state.counters.files[1], false);
    setTab("run");
    initCharts();
  }
  function showWorkspace(job, scroll) {
    $("runEmpty").hidden = true; $("runEmpty").style.display = "none";
    $("wsLive").hidden = false;
    state.job = job;
    state.startTs = job.started ? new Date(job.started).getTime() : Date.now();
    resetWorkspace();
    $("runTitle").textContent = job.mock ? "演示模式：生成示例报告" : "正在生成报告";
    $("wsMeta").textContent = job.id + " · " + (state.dataset ? dsLabel(state.dataset.name) : job.dataset_id || "");
    if (scroll !== false) $("workspace").scrollIntoView({ behavior: "smooth", block: "start" });
    if (state.timer) clearInterval(state.timer);
    state.timer = setInterval(updateTimer, 1000);
    updateTimer();
  }
  function updateTimer() {
    const s = Math.floor((Date.now() - state.startTs) / 1000);
    let text = "用时 " + fmtTime(s);
    if (state.progress > 2 && state.progress < 100) {
      const remain = Math.round(s * (100 - state.progress) / state.progress);
      text += " · 约剩 " + fmtTime(remain);
    } else if (state.progress >= 100) text += " · 完成";
    $("runTimer").textContent = text;
  }
  function stopTimer() { if (state.timer) clearInterval(state.timer); state.timer = null; }

  // ---------------------------------------------------------------- events
  function handleEvent(e) {
    if (e.seq <= state.lastSeq) return;
    state.lastSeq = e.seq;
    if (typeof e.progress === "number") setRing(e.progress);
    switch (e.type) {
      case "stage": {
        const label = STAGE_NAME[e.stage] || e.stage;
        if (e.status === "start") {
          const meta = e.meta || (e.stage === "ai" ? "0/18" : e.stage === "render" ? "37 块" : e.stage === "pdf" ? "导出中" : null);
          setPipeline(e.stage, "active", meta);
          $("stageLabel").textContent = "当前：" + label;
          $("currentAction").textContent = e.message || ("开始：" + label);
          state.stageStart[e.stage] = e.ts ? new Date(e.ts).getTime() : Date.now();
          if (e.stage === "figures") $("figStage").textContent = "绘制中";
          addTimeline("stage", "阶段 · 开始：" + label, e.ts);
        } else {
          setPipeline(e.stage, "done", null);
          const t0 = state.stageStart[e.stage];
          if (t0) state.stageTimes[e.stage] = Math.max(0, ((e.ts ? new Date(e.ts).getTime() : Date.now()) - t0) / 1000);
          $("stageLabel").textContent = "完成：" + label;
          $("currentAction").textContent = "完成：" + label;
          addTimeline("stage", "阶段 · 完成：" + label, e.ts);
          if (e.stage === "compute") { enableTab("results"); }
        }
        break;
      }
      case "subprogress": {
        const sub = e.sub === "cv" ? "CV " : e.sub === "eis" ? "EIS " : e.sub === "lsv" ? "LSV " : "";
        $("currentAction").textContent = "正在：" + (STAGE_NAME[e.stage] || e.stage) + "（" + sub + e.done + "/" + e.total + "）";
        if (e.stage === "compute") setPipeline("compute", "active", (sub.trim() || "计算") + " " + e.done + "/" + e.total);
        break;
      }
      case "pull": {
        setPipeline("pull", "active", e.done + "/" + e.total);
        setCounter("files", e.done, e.total, true);
        $("currentAction").textContent = (e.cached ? "命中缓存：" : "拉取：") + (e.file || "");
        if (e.done === e.total) addTimeline("log", "数据就绪：" + e.total + " 个文件");
        break;
      }
      case "work": handleWork(e); break;
      case "figure":
        if (e.status === "start") figStart(e); else figDone(e);
        break;
      case "figure_frame":
        figFrame(e);
        break;
      case "assembly":
        renderAssembly(e);
        addTimeline("ai", "报告装配：37 块 / 9 表 / 4 图");
        break;
      case "metrics":
        setMetrics(e.values);
        break;
      case "validation": {
        const b = e.block, lab = BLOCK_LABELS[b] || b;
        if (e.degraded) addTimeline("warn", "校验 · " + lab + " 降级为固定句");
        else addTimeline("warn", "校验 · " + lab + " 重写：" + (e.errors || []).join("；"));
        break;
      }
      case "block": handleBlock(e); break;
      case "token": pushStream(e.delta || ""); break;
      case "log": {
        pushLog(e.text || "");
        if (e.text) {
          $("currentAction").textContent = e.text;
          if (!/^(EIS 拟合|CV 解析|LSV 解析|绘图：)/.test(e.text)) addTimeline("log", e.text, e.ts);
        }
        break;
      }
      case "artifact":
        if (!state.job.artifacts) state.job.artifacts = {};
        state.job.artifacts[e.kind] = e.url;
        if (e.kind === "pdf") {
          state.hasPdf = true; state.pdfInfo = e;
          setPipeline("pdf", "done", (e.pages ? e.pages + " 页" : "完成"));
          addTimeline("pdf", "PDF · " + (e.pages ? e.pages + " 页 · " : "") + fmtBytes(e.bytes), e.ts);
        }
        if (e.kind === "preview") state.hasPreview = true;
        break;
      case "error":
        $("errorBox").hidden = false; $("errorBox").textContent = e.message || "未知错误";
        addTimeline("warn", "错误 · " + (e.message || ""));
        break;
      case "done":
        finishJob(e.error);
        break;
    }
  }

  function handleWork(e) {
    if (e.kind === "eis") {
      const known = EIS_ELECS.includes(e.elec) &&
        EIS_STATES.some(([r, c]) => r === e.rate && c === e.cyc) &&
        (e.rep === "1" || e.rep === "2");
      if (!known) return;
      if (e.status === "start") {
        state.eis = { points: e.points || [], fit: [], label: e.label, params: null, count: state.eis.count };
        $("eisLabel").textContent = e.label + " · 拟合中";
        $("eisEmpty").hidden = true;
        if (state.charts.eis) {
          state.charts.eis.setOption({ series: [{ data: e.points || [] }, { data: [] }] });
        }
        $("eisParams").innerHTML = '<span class="param">' + esc(e.label) + '</span>' +
          '<span class="param">频率 ' + (e.freq ? e.freq[1] + " → " + e.freq[0] + " Hz" : "—") + "</span>" +
          '<span class="param">实测 ' + (e.points ? e.points.length : 0) + " 点</span>" +
          '<span class="param">拟合中…</span>';
        markEis(e, "start");
        addTimeline("compute", "EIS 拟合开始 · " + e.label, e.ts);
        $("currentAction").textContent = "正在拟合：" + e.label + "（" + (e.done + 1) + "/16）";
      } else {
        const isDiag = !!(e.diag_fit && e.diag_fit.length);
        const line = isDiag ? e.diag_fit : (e.fit || []);
        const p = (isDiag ? e.diag_params : e.params) || {};
        const rmse = isDiag ? (e.diag_rmse || 0) : (p.rmse || 0);
        const rmse2 = (e.params && e.params.rmse != null) ? e.params.rmse : null;
        const roleKey = e.elec + "|" + e.rate + "|" + e.cyc + "|" + e.rep;
        const pts = (e.points && e.points.length) ? e.points : (state.eis.points || []);
        state.eis.points = pts;
        const p3 = e.diag_params || e.params || {};
        state.eisByRole[roleKey] = {
          points: pts.slice(),
          fit2: e.fit || [], params2: e.params || {}, rmse2: rmse2 || 0,
          fit3: e.diag_fit || e.fit || [], params3: p3,
          rmse3: e.diag_rmse != null ? e.diag_rmse : (p3.rmse || 0),
          label: e.label,
        };
        state.eis.fit = line;
        state.eis.params = p;
        state.eis.count = e.done;
        if (state.charts.eis) {
          state.charts.eis.setOption({ series: [{ data: state.eis.points }, { data: line }] });
        }
        $("eisLabel").textContent = e.label + (isDiag ? " · 3RQ" : " · 2RQ（历史）");
        $("eisParams").innerHTML = '<span class="param">Rs <b>' + (p.Rs || 0).toFixed(2) + " Ω</b></span>" +
          '<span class="param">Rf <b>' + (p.Rf || 0).toFixed(2) + " Ω</b></span>" +
          '<span class="param">Rct <b>' + (p.Rct || 0).toFixed(0) + " Ω</b></span>" +
          (p.R3 != null ? '<span class="param">R3 <b>' + p.R3.toFixed(0) + " Ω</b></span>" : "") +
          '<span class="param">α<sub>ct</sub> <b>' + (p.alpha_ct || 0).toFixed(2) + "</b></span>" +
          '<span class="param">RMSE <b>' + (rmse * 100).toFixed(1) + "%</b></span>" +
          (isDiag ? '<span class="param">报告表按 3RQ</span>' : "");
        markEis(e, "done");
        addTimeline("compute", "EIS " + (isDiag ? "3RQ" : "2RQ（历史）") + " · " + e.label + " · RMSE " + (rmse * 100).toFixed(1) + "%", e.ts);
        $("currentAction").textContent = "完成拟合：" + e.label + "（" + e.done + "/16）";
      }
    } else if (e.kind === "cv") {
      if (e.status === "done") {
        const elec = e.elec === "PBSF" ? "1%PBSF" : e.elec;
        state.cv[elec] = e.curves || [];
        drawCv();
        $("cvEmpty").hidden = true;
        const lab = elec === "STD" ? "STD" : "1% PBSF";
        $("cvLabel").textContent = lab + " · " + (e.curves || []).length + " 档";
        addTimeline("compute", "CV 解析完成 · " + lab, e.ts);
        setCounter("files", state.counters.files[0], state.counters.files[1], false);
      }
    } else if (e.kind === "lsv") {
      if (e.status === "done") {
        if (state.lsv[e.elec]) state.lsv[e.elec][e.direction] = e.curve;
        drawLsv();
        $("lsvEmpty").hidden = true;
        state.counters.lsv[0] += 1;
        setCounter("lsv", state.counters.lsv[0], 12, true);
        $("lsvLabel").textContent = e.label;
        setPipeline("compute", "active", "LSV " + state.counters.lsv[0] + "/12");
        addTimeline("compute", "LSV 解析 · " + e.label, e.ts);
      }
    }
  }
  function drawCv() {
    if (!state.charts.cv) return;
    const series = [];
    const colors = { STD: "#38BDF8", "1%PBSF": "#C9891B" };
    for (const elec of ["STD", "1%PBSF"]) {
      const curves = state.cv[elec] || [];
      if (!curves.length) continue;
      const c = curves.reduce((a, b) => (b.rate > a.rate ? b : a), curves[0]);
      series.push({
        name: elec === "STD" ? "STD" : "1% PBSF",
        type: "line", showSymbol: false, smooth: false,
        lineStyle: { color: colors[elec], width: 1.4 },
        data: c.E.map((x, i) => [x, c.I[i]]),
      });
    }
    state.charts.cv.setOption({ series });
  }
  function drawLsv() {
    if (!state.charts.lsv) return;
    const colors = { STD: "#38BDF8", "1%PBSF": "#C9891B" };
    const series = [];
    for (const elec of ["STD", "1%PBSF"]) {
      for (const dir of ["还原", "氧化"]) {
        const c = state.lsv[elec][dir];
        if (!c) continue;
        series.push({
          name: elec + " · " + dir,
          type: "line", showSymbol: false, smooth: false,
          lineStyle: { color: colors[elec], width: 1.2, type: dir === "还原" ? "solid" : "dashed" },
          data: c.E.map((x, i) => [x, c.I[i]]),
        });
      }
    }
    state.charts.lsv.setOption({ series });
  }

  function handleBlock(e) {
    const chip = document.querySelector('.block-chip[data-block="' + e.block + '"]');
    const label = BLOCK_LABELS[e.block] || e.block;
    if (e.status === "start") {
      state.outline[e.block] = "active";
      if (chip) { chip.classList.remove("done", "degraded"); chip.classList.add("streaming"); }
      $("streamBlock").textContent = e.block + " · " + label;
      $("currentAction").textContent = "正在撰写：" + label + "（" + e.index + "/18）";
      addTimeline("ai", "撰写 · 开始：" + label, e.ts);
      asmUpdate(e.block, "active");
      updateOutline(e.block);
      pushStream("\n\n【" + label + "】");
    } else {
      state.outline[e.block] = "done";
      if (chip) {
        chip.classList.remove("streaming");
        chip.classList.add("done");
        if (e.degraded) chip.classList.add("degraded");
      }
      $("streamBlock").textContent = e.block + " · 完成";
      $("currentAction").textContent = "完成：" + label;
      addTimeline("ai", "撰写 · 完成：" + label + (e.degraded ? "（降级）" : ""), e.ts);
      asmUpdate(e.block, "done");
      updateOutline(e.block);
      updateBlockCount();
    }
  }

  function setMetrics(v) {
    state.metrics = v;
    renderKpis(v);
    renderQuality(v);
    renderDeliveryMeta();
    enableTab("results");
    addTimeline("compute", "指标就绪：Kₐ " + v.K_std.toFixed(2) + " / " + v.K_pbsf.toFixed(2));
    setPipeline("compute", "active", "指标就绪");
  }
  function metricsToValues(m) {
    const k = m.cv_fit.anodic, red = m.lsv.red, ox = m.lsv.ox;
    return { K_std: k.K_std, K_pbsf: k.K_pbsf, D_std: k.D_std, D_pbsf: k.D_pbsf,
             dEh: red.dEh_mV, dIpl: red.dIpl_pct, ratio45: ox.ratio45, spike: ox.spike_max,
             max_rmse: m.flags.max_rmse, fit_ok: m.flags.fit_ok, n: m.n,
             files: m.files ? m.files.length : null };
  }
  function renderKpis(v) {
    if (!v) return;
    const cards = [
      { label: "Kₐ（STD / 1% PBSF）", value: v.K_std.toFixed(2) + " / " + v.K_pbsf.toFixed(2), sub: "mA·(V/s)⁻¹ᐟ²",
        tip: "Randles–Sevcik 拟合斜率。Kₐ 越大，峰电流对扫描速率越敏感；由单一样品拟合，按趋势解读。" },
      { label: "Dₐₚₚ（STD / 1% PBSF）", value: fmtSci(v.D_std) + " / " + fmtSci(v.D_pbsf), sub: "cm²·s⁻¹",
        tip: "由 Kₐ 估算的表观扩散系数，反映相对变化，不等同于体相扩散系数绝对值。" },
      { label: "ΔE½（1% PBSF − STD）", value: v.dEh.toFixed(2) + " mV", sub: "还原 LSV 半波电位",
        tip: "还原 LSV 半波电位差。负值表示 1% PBSF 更早进入还原，需结合平台电流一并判断。" },
      { label: "氧化电流比 @4.5 V", value: v.ratio45.toFixed(2), sub: "峰值 " + v.spike.toFixed(1) + " mA·cm⁻²",
        tip: "4.5 V 处 PBSF 与 STD 的氧化电流比。该电位附近有尖峰，建议同时查看氧化 LSV 曲线和 5.0/5.4 V 数据。" },
    ];
    $("kpiGrid").innerHTML = cards.map((c) =>
      '<div class="kpi" title="' + esc(c.tip) + '"><span class="kpi-help" title="' + esc(c.tip) + '">?</span>' +
      '<div class="kpi-label">' + esc(c.label) + '</div>' +
      '<div class="kpi-value">' + esc(c.value) + '</div><div class="kpi-sub">' + esc(c.sub) + "</div></div>").join("");
  }
  function renderDeliveryMeta() {
    const v = state.metrics;
    const n = (v && v.n) ? v.n : { cv: 1, eis: 2, lsv: 3 };
    $("deliverySamples").textContent = "CV n=" + n.cv + " · EIS n=" + n.eis + " · LSV n=" + n.lsv;
    const d = state.dataset;
    const j = state.job;
    $("deliveryDataset").textContent = dsLabel((j && j.dataset_name) || (d && d.name) || "当前数据集") +
      (j && j.id ? " · " + j.id : "");
  }
  function renderQuality(v) {
    if (!v) return;
    const degraded = document.querySelectorAll(".block-chip.degraded").length;
    const items = [
      ["样品数", "CV " + (v.n ? v.n.cv : 1) + " · EIS " + (v.n ? v.n.eis : 2) + " · LSV " + (v.n ? v.n.lsv : 3), "未做统计检验 · 按初筛/趋势解读"],
      ["EIS 拟合", v.fit_ok ? "通过" : "需复核", "最大 RMSE " + (v.max_rmse * 100).toFixed(2) + "%"],
      ["正文质量", degraded ? degraded + " 块降级" : "0 降级", "18 个 L 块 / 8 条校验"],
      ["数据追溯", (v.files || 30) + " 个源文件", "sha1 已校验"],
    ];
    $("qualityGrid").innerHTML = items.map(([label, value, sub]) =>
      '<div class="quality"><div class="quality-label">' + esc(label) + '</div>' +
      '<div class="quality-value">' + esc(value) + '</div><div class="quality-sub">' + esc(sub) + "</div></div>").join("");
  }
  function renderStageTimes() {
    if (!state.stageTimes || !Object.keys(state.stageTimes).length) { $("stageTimes").innerHTML = ""; return; }
    const max = Math.max(...Object.values(state.stageTimes), 1);
    $("stageTimes").innerHTML = '<div class="panel-head block-head"><span>阶段耗时</span><span>总计 ' +
      fmtTime(Object.values(state.stageTimes).reduce((a, b) => a + b, 0)) + "</span></div>" +
      STAGES.map(([id, , name]) => {
        const t = state.stageTimes[id] || 0;
        return '<div class="st-row"><span>' + esc(name) + '</span><span class="st-bar"><i style="width:' +
          Math.round(100 * t / max) + '%"></i></span><span class="st-time">' + t.toFixed(1) + "s</span></div>";
      }).join("");
  }
  function renderTrace(m) {
    const d = state.dataset;
    const files = (m && m.files) || [];
    const drift = d && d.drift ? d.drift.count : 0;
    $("traceCard").innerHTML = "<details><summary>数据与追溯（" + (files.length || (d && d.files ? d.files.length : 30)) +
      " 个源文件）</summary>" +
      '<div class="trace-row"><span>数据集：' + esc(dsLabel(d ? d.name : "—")) + "</span>" +
      "<span>ID：<code>" + esc(d ? d.id : "—") + "</code></span>" +
      (drift ? "<span>哈希差异：" + drift + " 个（解码指标已核对一致）</span>" : "") + "</div>" +
      '<div class="trace-files">' + files.map((f) => esc(f.path) + " · " + esc(String(f.sha1).slice(0, 12))).join("<br>") +
      "</div></details>";
  }

  function loadResults(jid) {
    const finish = (m) => {
      if (m) { state.metricsFull = m; const v = metricsToValues(m); if (!state.metrics) setMetrics(v); renderTrace(m); }
      renderStageTimes();
      renderDeliveryMeta();
    };
    if (state.metricsFull) finish(state.metricsFull);
    else api("/api/jobs/" + jid + "/metrics").then(finish).catch(() => {});
    document.querySelectorAll("#figGrid figure").forEach((fig) => {
      const img = fig.querySelector("img");
      img.src = "/api/jobs/" + jid + "/assets/" + fig.dataset.fig + "?t=" + Date.now();
      fig.onclick = () => openLightbox(img.src, fig.querySelector("figcaption").textContent);
    });
    const has = state.hasPdf || (state.job.artifacts && state.job.artifacts.pdf);
    const url = "/api/jobs/" + jid + "/pdf";
    const frame = $("pdfFrame"), fb = $("pdfFallback");
    const card = $("deliveryCard");
    const preview = state.job.artifacts && state.job.artifacts.preview;
    card.hidden = false;
    card.classList.toggle("no-poster", !(has && preview));
    $("btnOpenHtml").href = "/api/jobs/" + jid + "/report";
    $("btnPackage").href = "/api/jobs/" + jid + "/package";
    $("btnGoHtmlInline").disabled = false;
    $("btnGoInline").textContent = "在页面内预览 PDF";
    renderDeliveryMeta();

    if (has) {
      const info = state.pdfInfo || {};
      $("pdfMeta").textContent = (info.pages ? info.pages + " 页 · " : "") + (info.bytes ? fmtBytes(info.bytes) : "PDF 已生成");
      $("btnGoReport").disabled = false;
      $("btnDownloadPdf").disabled = false;
      $("btnGoInline").disabled = false;
      $("btnTopPdf").disabled = false;
      $("btnTopDownload").disabled = false;
      if (preview) {
        $("pdfPosterWrap").hidden = false;
        $("pdfPoster").src = "/api/jobs/" + jid + "/preview?t=" + Date.now();
        frame.hidden = true;
      } else {
        $("pdfPosterWrap").hidden = true;
        frame.hidden = false;
        frame.src = url + "#view=FitH&toolbar=1";
      }
      fb.hidden = true;
    } else {
      $("pdfPosterWrap").hidden = true;
      frame.hidden = true; frame.removeAttribute("src");
      fb.hidden = false;
      fb.textContent = "PDF 未生成（容器内可能没有 Chromium）。可以打开网页版报告，用浏览器打印为 PDF。";
      $("pdfMeta").textContent = "未生成";
      $("btnGoReport").disabled = true;
      $("btnDownloadPdf").disabled = true;
      $("btnGoInline").disabled = true;
      $("btnTopPdf").disabled = true;
      $("btnTopDownload").disabled = true;
    }

    $("btnGoReport").onclick = openPdf;
    $("pdfPosterWrap").onclick = has ? openPdf : null;
    $("btnDownloadPdf").onclick = has ? () => downloadFile(url + "?download=1", jid + "_report.pdf") : null;
    $("btnGoInline").onclick = has ? () => {
      const show = frame.hidden;
      frame.hidden = !show;
      if (show) {
        frame.src = url + "#view=FitH&toolbar=1";
        setTimeout(() => frame.scrollIntoView({ behavior: "smooth", block: "center" }), 80);
      }
      $("btnGoInline").textContent = show ? "收起页面内预览" : "在页面内预览 PDF";
    } : null;
    $("btnGoHtmlInline").onclick = openHtmlInline;
    $("btnPackage").onclick = (ev) => {
      ev.preventDefault();
      downloadFile($("btnPackage").href, jid + "_数据包.zip");
    };
  }

  function downloadFile(url, name) {
    if (!url || url === "#") { toast("下载地址还没准备好", true); return; }
    fetch(url).then((r) => {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.blob();
    }).then((blob) => {
      const a = document.createElement("a");
      const u = URL.createObjectURL(blob);
      a.href = u; a.download = name;
      document.body.appendChild(a); a.click();
      setTimeout(() => { URL.revokeObjectURL(u); a.remove(); }, 1500);
      toast("已开始下载：" + name);
    }).catch((e) => toast("下载失败：" + e.message, true));
  }

  function openPdf() {
    if (!state.job) return;
    const url = "/api/jobs/" + state.job.id + "/pdf";
    const w = window.open(url, "_blank");
    if (!w) {
      toast("浏览器拦截了新窗口，已切到页面内预览", true);
      setTab("results", true);
      $("pdfFrame").hidden = false;
      $("pdfFrame").src = url + "#view=FitH&toolbar=1";
      $("btnGoInline").textContent = "收起页面内预览";
    }
  }

  function openHtmlInline() {
    if (!state.job) return;
    const f = $("htmlFrame");
    f.hidden = false;
    f.src = "/api/jobs/" + state.job.id + "/report";
    setTimeout(() => f.scrollIntoView({ behavior: "smooth", block: "center" }), 100);
  }

  function finishJob(error) {
    if (state.done) return;
    state.done = true;
    stopTimer();
    if (state.es) { state.es.close(); state.es = null; }
    setRing(100, "全部阶段完成");
    const dur = (state.job && state.job.started && state.job.finished)
      ? (new Date(state.job.finished) - new Date(state.job.started)) / 1000
      : (Date.now() - state.startTs) / 1000;
    $("runTimer").textContent = "用时 " + fmtTime(dur) + " · 完成";
    renderStageTimes();
    if (error) {
      $("runStatus").textContent = "失败"; $("runStatus").className = "pill bad";
      $("runTitle").textContent = "生成失败";
      $("currentAction").textContent = "请查看错误信息";
      $("errorBox").hidden = false; $("errorBox").textContent = error;
      $("tabBadgeRun").textContent = "失败"; $("tabBadgeRun").className = "tab-badge";
      addTimeline("warn", "任务失败 · " + error);
      return;
    }
    $("runStatus").textContent = "已完成"; $("runStatus").className = "pill ok";
    $("runTitle").textContent = "报告已生成";
    $("currentAction").textContent = "报告与 PDF 已生成";
    STAGES.forEach(([id]) => setPipeline(id, "done", null));
    ["eisEmpty", "cvEmpty", "lsvEmpty"].forEach((id) => { const el = $(id); if (el) el.hidden = true; });
    if (state.counters.figs[0] >= 4) {
      $("figStage").textContent = "完成";
    } else if (!state.counters.figs[0]) {
      $("figStage").textContent = "历史任务";
      document.querySelectorAll(".fig-live-card").forEach((card) => {
        card.classList.remove("active");
        card.classList.add("done");
        const empty = card.querySelector(".fig-live-empty");
        if (empty) empty.innerHTML = "<b>历史任务</b><span>未记录中间帧</span>";
        const st = card.querySelector("[data-figstatus]");
        if (st) st.textContent = "完成";
      });
    }
    $("tabBadgeRun").textContent = "已完成"; $("tabBadgeRun").className = "tab-badge done";
    enableTab("results");
    addTimeline("stage", "任务完成");
    loadResults(state.job.id);
    if (!state.autoSwitched && !state.forcedTab && state.activeTab === "run") {
      state.autoSwitched = true;
      setTab("results");
      toast("报告已生成，可查看结果概览");
    }
  }

  // ---------------------------------------------------------------- job control
  function startJob(mock) {
    if (!state.dataset) { toast("请先选择数据集", true); return; }
    location.hash = "#/home";
    $("btnGenerate").disabled = true; $("btnMock").disabled = true;
    api("/api/jobs", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ dataset_id: state.dataset.id, mock: !!mock }),
    }).then((job) => {
      showWorkspace(job); connect(job.id);
      api("/api/jobs").then((rows) => setHistoryCount(rows.length)).catch(() => {});
    })
      .catch((e) => toast("启动失败：" + e.message, true))
      .finally(() => { $("btnGenerate").disabled = false; $("btnMock").disabled = false; });
  }
  function connect(jid) {
    if (state.es) { state.es.close(); state.es = null; }
    const es = new EventSource("/api/jobs/" + jid + "/events?after=" + (state.lastSeq + 1));
    state.es = es;
    es.onmessage = (ev) => { try { handleEvent(JSON.parse(ev.data)); } catch (err) { console.warn(err); } };
    es.onerror = () => { if (state.done) { es.close(); state.es = null; } };
  }
  function watchJob(jid) {
    location.hash = "#/home";
    api("/api/jobs/" + jid).then((job) => {
      showWorkspace(job, false);
      state.lastSeq = -1;
      connect(jid);
      setTimeout(() => {
        if (!state.done && state.job && state.job.status === "done") finishJob();
        if (state.forcedTab) setTab(state.forcedTab, true);
      }, 2500);
    }).catch((e) => toast(e.message, true));
  }

  // ---------------------------------------------------------------- library
  function setHistoryCount(n) {
    const el = $("historyCount");
    if (el) el.textContent = String(n);
  }
  function loadLibrary() {
    const box = $("libraryList");
    box.innerHTML = '<div class="empty">正在读取…</div>';
    api("/api/jobs").then((rows) => {
      setHistoryCount(rows.length);
      if (!rows.length) { box.innerHTML = '<div class="empty">还没有报告。回到工作台生成第一份。</div>'; return; }
      box.innerHTML = rows.map((j) => {
        const status = j.status === "done" ? "已完成" : j.status === "error" ? "失败" : "生成中";
        const cls = j.status === "done" ? "ok" : j.status === "error" ? "bad" : "";
        const pdf = j.artifacts && j.artifacts.pdf;
        const base = "/api/jobs/" + j.id;
        let actions = "";
        if (j.status === "done") {
          actions += pdf
            ? '<a class="btn primary" href="' + base + '/pdf" target="_blank">打开 PDF</a>' +
              '<button class="btn ghost" data-dl="' + j.id + '">下载</button>'
            : '<a class="btn primary" href="' + base + '/report" target="_blank">打开网页版</a>';
        }
        actions += '<button class="btn ghost" data-watch="' + j.id + '">查看详情</button>' +
          '<button class="btn link" data-del="' + j.id + '">删除</button>';
        return '<article class="job-card">' +
          '<div class="job-meta"><span class="pill ' + cls + '">' + status + "</span>" +
          "<span>" + esc(dsLabel(j.dataset_name || j.dataset_id)) + "</span>" +
          "<span>" + esc((j.created || "").replace("T", " ")) + "</span>" +
          (j.mock ? "<span>演示</span>" : "") + "</div>" +
          "<h3>" + (j.mock ? "演示报告" : "分析报告") + "</h3>" +
          '<div class="job-progress"><i style="width:' + (j.progress || 0) + '%"></i></div>' +
          '<div class="job-meta">进度 ' + Math.round(j.progress || 0) + "%" +
          (j.error ? " · " + esc(j.error) : "") + "</div>" +
          '<div class="row">' + actions + "</div></article>";
      }).join("");
      box.querySelectorAll("[data-watch]").forEach((b) => b.onclick = () => watchJob(b.dataset.watch));
      box.querySelectorAll("[data-dl]").forEach((b) => b.onclick = () => {
        downloadFile("/api/jobs/" + b.dataset.dl + "/pdf?download=1", b.dataset.dl + "_report.pdf");
      });
      box.querySelectorAll("[data-del]").forEach((b) => b.onclick = () => {
        if (!confirm("删除这份报告？")) return;
        api("/api/jobs/" + b.dataset.del, { method: "DELETE" }).then(loadLibrary).catch((e) => toast(e.message, true));
      });
    }).catch((e) => { box.innerHTML = '<div class="empty">读取失败：' + esc(e.message) + "</div>"; });
  }

  // ---------------------------------------------------------------- command
  function submitCommand(text) {
    api("/api/intent", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text }),
    }).then(renderIntent).catch((e) => toast(e.message, true));
  }
  function renderIntent(d) {
    const box = $("intentBox");
    box.hidden = false;
    if (d.action === "generate") {
      box.innerHTML = "<b>" + esc(d.reply) + "</b><ul>" +
        (d.explain || []).map((x) => "<li>" + esc(x) + "</li>").join("") + "</ul>" +
        '<button class="btn primary" id="intentRun">开始生成</button>' +
        '<button class="btn ghost" id="intentCancel">取消</button>';
      $("intentRun").onclick = () => {
        box.hidden = true;
        const go = d.dataset_id && (!state.dataset || state.dataset.id !== d.dataset_id)
          ? setDataset(d.dataset_id) : Promise.resolve();
        go.then(() => startJob(d.mock));
      };
      $("intentCancel").onclick = () => { box.hidden = true; };
    } else if (d.action === "library") { location.hash = "#/library"; box.hidden = true; }
    else if (d.action === "help") { location.hash = "#/help"; box.hidden = true; }
    else if (d.action === "clarify") {
      box.innerHTML = "<b>" + esc(d.reply) + '</b><div class="chips" style="margin-top:8px">' +
        (d.datasets || []).map((x) => '<span class="chip" data-ds="' + esc(x.id) + '">' + esc(dsLabel(x.name)) + "</span>").join("") + "</div>";
      box.querySelectorAll("[data-ds]").forEach((c) => c.onclick = () => {
        setDataset(c.dataset.ds).then(() => { box.hidden = true; startJob(false); });
      });
    } else {
      box.innerHTML = "<b>" + esc(d.reply) + '</b><div class="chips" style="margin-top:8px">' +
        (d.examples || EXAMPLES).map((x) => '<span class="chip">' + esc(x) + "</span>").join("") + "</div>";
      box.querySelectorAll(".chip").forEach((c) => c.onclick = () => {
        $("commandInput").value = c.textContent;
        submitCommand(c.textContent);
      });
    }
  }

  // ---------------------------------------------------------------- lightbox
  function openLightbox(src, cap) {
    $("lbImg").src = src; $("lbCap").textContent = cap || "";
    $("lightbox").hidden = false; document.body.style.overflow = "hidden";
  }
  function closeLightbox() {
    $("lightbox").hidden = true; $("lbImg").removeAttribute("src"); document.body.style.overflow = "";
  }

  // ---------------------------------------------------------------- bind / init
  function bind() {
    $("btnGenerate").onclick = () => startJob(false);
    $("btnMock").onclick = () => startJob(true);
    $("btnPreflight").onclick = preflight;
    $("btnRefreshCatalog").onclick = () => loadCatalog(true);
    $("btnUseCurrentRoots").onclick = useCurrentRoots;
    $("btnPreview").onclick = previewDataset;
    $("btnSaveDataset").onclick = saveDataset;
    $("btnRefreshLibrary").onclick = loadLibrary;
    $("commandForm").onsubmit = (ev) => {
      ev.preventDefault();
      const text = $("commandInput").value.trim();
      if (text) submitCommand(text);
    };
    $("btnCopyJob").onclick = () => {
      if (!state.job) return;
      navigator.clipboard && navigator.clipboard.writeText(state.job.id);
      toast("任务号已复制：" + state.job.id);
    };
    $("btnTopPdf").onclick = openPdf;
    $("btnTopDownload").onclick = () => {
      if (!state.job) return;
      downloadFile("/api/jobs/" + state.job.id + "/pdf?download=1", state.job.id + "_report.pdf");
    };
    $("lbClose").onclick = closeLightbox;
    $("lightbox").onclick = (ev) => { if (ev.target === $("lightbox")) closeLightbox(); };
    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape") closeLightbox();
      if (ev.key === "1") { location.hash = "#/home"; setTab("run", true); }
      if (ev.key === "2") { location.hash = "#/home"; setTab("results", true); }
    });
    document.querySelectorAll(".tab").forEach((b) => b.onclick = () => { location.hash = "#/home"; setTab(b.dataset.tab, true); });
    window.addEventListener("resize", resizeCharts);
    ["selCv", "selEis", "selLsv"].forEach((id) => {
      const el = $(id);
      if (el) el.onchange = () => {
        state.overrides = {}; state.preview = null;
        $("previewBox").hidden = true;
        updateRootMeta(); updateGuideState();
      };
    });
    $("commandChips").innerHTML = EXAMPLES.slice(0, 3).map((x) =>
      '<span class="chip">' + esc(x) + "</span>").join("");
    document.querySelectorAll("#commandChips .chip").forEach((c) => c.onclick = () => {
      $("commandInput").value = c.textContent; submitCommand(c.textContent);
    });
  }

  function init() {
    renderBlocks();
    bind();
    loadHealth();
    api("/api/jobs").then((rows) => setHistoryCount(rows.length)).catch(() => {});
    const tabParam = (location.search.match(/[?&]tab=(run|results)/) || [])[1];
    if (tabParam) state.forcedTab = tabParam;
    loadDatasets().then(() => {
      const jobParam = (location.search.match(/[?&]job=([^&]+)/) || [])[1];
      if (jobParam) { watchJob(jobParam); route(); return; }
      if (location.search.includes("demo=1") || location.hash.includes("demo=1")) { startJob(true); route(); return; }
      api("/api/jobs").then((rows) => {
        setHistoryCount(rows.length);
        const running = rows.find((j) => j.status === "running" || j.status === "queued");
        if (running) {
          api("/api/jobs/" + running.id).then((job) => {
            showWorkspace(job, false); state.lastSeq = -1; connect(running.id);
          });
        }
      });
      route();
    });
  }

  document.addEventListener("DOMContentLoaded", init);
})();
