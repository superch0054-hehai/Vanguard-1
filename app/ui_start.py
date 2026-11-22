#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""启动实验任务页（S2）。

★ 本页**只配置、不下发**：确认启动按钮在 S3 前禁用，不向设备发任何命令。
★ 工步 XML 在浏览器本地解析（DOMParser，不上传）；只认 Neware Step File v18 的
  `Limit/Main` 字段，不取 `Record/Protect/Main`。单位按文件原值：
  `Curr=mA`、`Stop_Volt=0.1mV`（÷10000→V）、`Time=ms`、`Rate=C`。
★ 任务页无侧栏：`shell(..., with_sidebar=False)`，宽度与 mock-07 同为 1200。
"""
from __future__ import annotations

import html
from pathlib import Path
from typing import Any

import grid_live
import ui_ai
from ui import layout as ui_layout

CHANNELS = grid_live.LIVE_CHANNELS
SHORT = {key: "-".join(key.split("-")[2:]) for key in CHANNELS}
DEFAULT_TEMPLATE_DIR = r"D:\Program Files\NEWARE\BTSClient80\StepManager\Template"

CSS = """
.startpage{max-width:none}
.startpage .crumbs{font-size:12.5px;color:var(--mut);margin:14px 0 4px}
.startpage .crumbs a{color:var(--accent);text-decoration:none}
.startpage .crumbs .sp{margin:0 6px;color:var(--line)}
.startpage .sp-head{display:flex;align-items:flex-end;justify-content:space-between;
  gap:16px;flex-wrap:wrap;padding:4px 0 14px}
.startpage .sp-head h1{margin:0 0 4px;font-size:24px;color:var(--ink)}
.startpage .sp-head p{margin:0;color:var(--mut);font-size:13.5px}
.startpage .sp-head .actions{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.startpage .pill{display:inline-flex;align-items:center;gap:5px;height:22px;padding:0 8px;
  border:1px solid var(--line);border-radius:999px;background:var(--panel);color:var(--mut);
  font-size:12px;white-space:nowrap}
.startpage .pill::before{content:"";width:5px;height:5px;border-radius:50%;background:currentColor}
.startpage .pill.run{background:color-mix(in srgb,var(--ok) 12%,transparent);color:var(--ok);
  border-color:color-mix(in srgb,var(--ok) 28%,transparent)}
.startpage .pill.warn{background:color-mix(in srgb,var(--warn) 12%,transparent);color:var(--warn);
  border-color:color-mix(in srgb,var(--warn) 28%,transparent)}
.startpage .pill.bad{background:color-mix(in srgb,var(--bad) 12%,transparent);color:var(--bad);
  border-color:color-mix(in srgb,var(--bad) 28%,transparent)}
.startpage .pill.mute{background:var(--tint);color:var(--mut)}
.startpage .btn{display:inline-flex;align-items:center;justify-content:center;gap:6px;
  border-radius:7px;padding:8px 14px;font:inherit;font-size:13px;cursor:pointer;
  text-decoration:none;border:1px solid transparent}
.startpage .btn:disabled{opacity:.55;cursor:not-allowed}
.startpage .btn[hidden]{display:none}
.startpage .btn-primary{background:var(--accent);border-color:var(--accent);color:#fff}
.startpage .btn-secondary{background:var(--panel);border-color:var(--line);color:var(--fg)}
.startpage .btn-ghost{background:transparent;border-color:var(--line);color:var(--accent)}
.startpage .banner{border:1px solid var(--line);border-radius:8px;padding:9px 12px;
  margin:0 0 12px;font-size:12.5px;line-height:1.65;color:var(--mut);background:var(--tint)}
.startpage .banner.bad{border-color:color-mix(in srgb,var(--bad) 28%,transparent);
  background:color-mix(in srgb,var(--bad) 10%,transparent);color:var(--bad)}
.startpage .banner.warn{border-color:color-mix(in srgb,var(--warn) 28%,transparent);
  background:color-mix(in srgb,var(--warn) 10%,transparent);color:var(--warn)}
.startpage .steps{display:flex;gap:4px;background:var(--panel);border:1px solid var(--line);
  border-radius:10px;padding:4px;margin:4px 0 14px;overflow-x:auto}
.startpage .step{display:flex;align-items:center;gap:7px;flex:1 0 auto;border:0;
  background:transparent;color:var(--mut);border-radius:7px;padding:0 12px;height:36px;
  font:inherit;font-size:13px;cursor:pointer;white-space:nowrap}
.startpage .step .n{display:inline-grid;place-items:center;width:19px;height:19px;
  border-radius:50%;background:var(--tint);color:var(--accent);font-size:11px;font-weight:600}
.startpage .step[aria-current="step"]{background:var(--accent);color:#fff}
.startpage .step[aria-current="step"] .n{background:#fff;color:var(--accent)}
.startpage .step-panel[hidden]{display:none}
.startpage .split{display:grid;grid-template-columns:240px minmax(0,1fr);gap:14px}
.startpage .filebox,.startpage .stepmain,.startpage .formcard,.startpage .card{
  background:var(--panel);border:1px solid var(--line);border-radius:10px}
.startpage .filebox{display:flex;flex-direction:column;min-height:380px;overflow:clip}
.startpage .filebox-head{display:flex;align-items:center;justify-content:space-between;
  gap:8px;padding:10px 12px;border-bottom:1px solid var(--line)}
.startpage .filebox-head b{font-size:13px;color:var(--ink)}
.startpage .filebox-head .muted{margin-left:6px;font-size:11px;color:var(--mut)}
.startpage .pathbar{display:flex;align-items:center;gap:6px;padding:7px 12px;
  border-bottom:1px solid var(--line);color:var(--mut);font-size:11px;
  white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.startpage .pathbar svg{width:13px;height:13px;flex:0 0 auto;stroke:currentColor;fill:none;stroke-width:1.5}
.startpage .filelist{flex:1;overflow:auto;padding:4px}
.startpage .fileitem{display:flex;align-items:center;gap:8px;width:100%;border:0;
  background:transparent;border-radius:6px;padding:7px 8px;color:var(--fg);
  font:inherit;font-size:12.5px;text-align:left;cursor:pointer;white-space:nowrap;
  overflow:hidden;text-overflow:ellipsis}
.startpage .fileitem:hover{background:var(--tint)}
.startpage .fileitem.on{background:var(--tint);color:var(--accent);font-weight:600}
.startpage .fileitem svg{width:14px;height:14px;flex:0 0 auto;stroke:currentColor;fill:none;stroke-width:1.5}
.startpage .filefoot{margin:0;padding:9px 12px;border-top:1px solid var(--line);
  color:var(--mut);font-size:11px}
.startpage .empty-inline{padding:18px 12px;color:var(--mut);font-size:12px;text-align:center}
.startpage .stepmain{padding:12px 14px 14px;min-width:0}
.startpage .card-head{display:flex;align-items:flex-start;justify-content:space-between;
  gap:12px;flex-wrap:wrap;margin-bottom:10px}
.startpage .card-head h2{margin:0;font-size:16px;color:var(--ink)}
.startpage .card-head p{margin:3px 0 0;font-size:11.5px;color:var(--mut)}
.startpage .badge{font-size:10.5px;color:var(--mut);border:1px solid var(--line);
  border-radius:999px;padding:1px 7px;white-space:nowrap}
.startpage .step-table{overflow:auto;border:1px solid var(--line);border-radius:8px}
.startpage table.data{width:100%;min-width:860px;border-collapse:collapse;font-size:12px}
.startpage table.data th,.startpage table.data td{padding:7px 9px;border-bottom:1px solid var(--line);
  text-align:left;white-space:nowrap}
.startpage table.data th:last-child,.startpage table.data td:last-child{
  white-space:normal;min-width:128px}
.startpage table.data th{background:var(--tint);color:var(--mut);font-weight:600;font-size:11px}
.startpage table.data td.num,.startpage table.data th.num{text-align:right;
  font-variant-numeric:tabular-nums}
.startpage .step-meta{display:flex;align-items:center;gap:14px;flex-wrap:wrap;
  margin-top:10px;color:var(--mut);font-size:11.5px}
.startpage .step-meta .grow{flex:1}
.startpage .formcard{padding:16px}
.startpage .formgrid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px 18px}
.startpage .field{min-width:0}
.startpage .field.full{grid-column:1/-1}
.startpage .field label{display:block;font-size:12px;color:var(--mut);margin-bottom:5px}
.startpage .input, .startpage textarea{width:100%;border:1px solid var(--line);
  border-radius:7px;padding:8px 10px;font:inherit;font-size:13px;color:var(--fg);
  background:var(--panel)}
.startpage .input:focus, .startpage textarea:focus{outline:2px solid var(--tint);
  border-color:var(--accent)}
.startpage textarea{min-height:72px;resize:vertical}
.startpage .field-hint{margin-top:5px;font-size:11px;color:var(--mut)}
.startpage .unit-input{display:flex;align-items:center;gap:6px}
.startpage .unit-input .input{flex:1}
.startpage .unit-input .unit{color:var(--mut);font-size:12px}
.startpage .check{display:inline-flex;align-items:center;gap:6px;font-size:12.5px;color:var(--fg)}
.startpage .form-section + .form-section{margin-top:18px;padding-top:16px;border-top:1px solid var(--line)}
.startpage .form-section h2{margin:0 0 10px;font-size:14px;color:var(--ink)}
.startpage .radio-group{display:flex;gap:14px;flex-wrap:wrap;align-items:center}
.startpage .radio{display:inline-flex;align-items:center;gap:6px;font-size:12.5px}
.startpage .review{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px}
.startpage .card{padding:14px 16px}
.startpage .card dl{display:grid;grid-template-columns:80px minmax(0,1fr);gap:7px 10px;
  margin:0;font-size:12.5px}
.startpage .card dt{color:var(--mut)}
.startpage .card dd{margin:0;color:var(--fg);overflow-wrap:anywhere}
.startpage .checklist{display:grid;gap:7px;font-size:12.5px}
.startpage .chk{display:flex;align-items:flex-start;gap:8px;line-height:1.6}
.startpage .chk .mark{flex:0 0 auto;font-weight:700}
.startpage .chk.ok .mark{color:var(--ok)}
.startpage .chk.warn .mark{color:var(--warn)}
.startpage .startbar{position:sticky;bottom:0;display:flex;align-items:center;
  justify-content:space-between;gap:12px;flex-wrap:wrap;margin-top:16px;padding:12px 0;
  border-top:1px solid var(--line);background:var(--bg)}
.startpage .startbar-sum{display:flex;flex-direction:column;gap:2px;font-size:12.5px;
  color:var(--mut);min-width:0;overflow:hidden}
.startpage .startbar-sum #startSummary{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.startpage .startbar-sum #startCtl{font-size:11.5px;color:var(--warn);line-height:1.4}
.startpage .startbar-actions{display:flex;gap:8px;flex-wrap:wrap}
.startmodal{position:fixed;inset:0;z-index:130;display:grid;place-items:center;
  padding:16px;color:var(--fg)}
.startmodal[hidden]{display:none}
.startmodal-back{position:absolute;inset:0;background:rgba(11,45,69,.42)}
.startmodal-card{position:relative;width:min(420px,100%);background:var(--panel);
  border:1px solid var(--line);border-radius:14px;box-shadow:0 8px 24px rgba(11,45,69,.18);
  padding:20px 22px}
.startmodal-card h2{margin:0 0 8px;font-size:17px;color:var(--ink)}
.startmodal-card p{margin:0 0 10px;font-size:13px;color:var(--mut);line-height:1.65}
.startmodal .check{display:flex;align-items:center;gap:6px;font-size:13px;margin:10px 0 0}
.startmodal-actions{display:flex;justify-content:flex-end;gap:8px;margin-top:14px}
.startmodal-actions button{border-radius:7px;padding:8px 14px;font:inherit;
  font-size:13px;cursor:pointer}
.startmodal-actions .btn-secondary{border:1px solid var(--line);background:var(--panel);color:var(--fg)}
.startmodal-actions .btn-primary{border:1px solid var(--accent);background:var(--accent);color:#fff}
.startmodal-actions button:disabled{opacity:.55;cursor:not-allowed}
@media(max-width:900px){
  .startpage .split{grid-template-columns:1fr}
  .startpage .review{grid-template-columns:1fr}
  .startpage .formgrid{grid-template-columns:1fr}
  .startpage .field.full{grid-column:auto}
}
@media(max-width:720px){
  .startpage .steps{border-radius:9px}
  .startpage .step{padding:0 9px;height:34px;font-size:12px}
  .startpage .startbar{position:static}
  .startpage .startbar-actions{width:100%}
  .startpage .startbar-actions .btn{flex:1 1 0}
}
"""

JS = """
const STEP_NAMES = {1: "恒流充电", 2: "恒流放电", 4: "搁置", 5: "循环", 6: "结束"};

function num(v) {
  if (v === null || v === undefined || v === "") return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
}

function dash(v) {
  return v === null || v === undefined || v === "" ? "—" : String(v);
}

function childOf(parent, tag) {
  if (!parent) return null;
  const el = Array.prototype.slice.call(parent.children)
    .filter(function (c) { return c.tagName === tag; })[0];
  return el || null;
}

function valueOf(parent, tag) {
  const el = childOf(parent, tag);
  return el ? el.getAttribute("Value") : null;
}

function hms(ms) {
  const n = num(ms);
  if (n === null || n < 0) return "—";
  const t = Math.round(n / 1000);
  const h = Math.floor(t / 3600), m = Math.floor((t % 3600) / 60), s = t % 60;
  const p = function (v) { return String(v).padStart(2, "0"); };
  return (h > 0 ? h + ":" + p(m) : String(m)) + ":" + p(s);
}

function volts(raw) {
  const n = num(raw);
  return n === null ? "—" : (n / 10000).toFixed(4);
}

/* Neware Step File（version 18）浏览器端解析：不联网、不上传。
   单位按文件原值：Curr=mA、Stop_Volt=0.1mV、Time=ms、Rate=C。 */
function parseStepXml(text) {
  const doc = new DOMParser().parseFromString(text, "application/xml");
  if (doc.getElementsByTagName("parsererror").length) {
    throw new Error("XML 格式错误，无法解析");
  }
  const cfg = doc.documentElement && doc.documentElement.tagName === "config"
    ? doc.documentElement : doc.getElementsByTagName("config")[0];
  if (!cfg || (cfg.getAttribute("type") || "") !== "Step File") {
    throw new Error("不是 Neware 工步文件（缺少 config type=\\"Step File\\"）");
  }
  const info = cfg.getElementsByTagName("Step_Info")[0];
  if (!info) throw new Error("工步文件缺少 Step_Info");
  const head = cfg.getElementsByTagName("Head_Info")[0] || null;
  const els = Array.prototype.slice.call(info.children)
    .filter(function (el) { return /^Step\\d+$/.test(el.tagName); });
  if (!els.length) throw new Error("工步文件里没有工步");
  els.sort(function (a, b) {
    return (num(a.getAttribute("Step_ID")) || 0) - (num(b.getAttribute("Step_ID")) || 0);
  });
  function headValue(tag) {
    if (!head) return "";
    const el = Array.prototype.slice.call(head.children)
      .filter(function (c) { return c.tagName === tag; })[0];
    return el ? (el.getAttribute("Value") || "") : "";
  }
  const steps = els.map(function (el) {
    const type = num(el.getAttribute("Step_Type"));
    const limit = childOf(el, "Limit");
    const main = childOf(limit, "Main");
    const other = childOf(limit, "Other");
    const curr = valueOf(main, "Curr");
    const rate = valueOf(main, "Rate");
    const stopVolt = valueOf(main, "Stop_Volt");
    const timeMs = valueOf(main, "Time");
    const startStep = valueOf(other, "Start_Step");
    const cycleCount = valueOf(other, "Cycle_Count");
    const cnd = other ? Array.prototype.slice.call(other.children)
      .filter(function (c) { return c.tagName === "Cnd1"; })[0] : null;
    const jump = cnd ? cnd.getAttribute("Jump_Line") : "";
    const bits = [];
    if (type === 5) {
      bits.push("回到第 " + dash(startStep) + " 步 × " + dash(cycleCount) + " 次");
    }
    if (type === 6) bits.push("测试结束");
    if (jump) bits.push("条件跳转 → 第 " + jump + " 步");
    return {
      id: el.getAttribute("Step_ID") || "",
      type: type,
      name: STEP_NAMES[type] || ("类型 " + dash(type)),
      time: hms(timeMs),
      volt: "—",
      curr: dash(curr),
      stopVolt: volts(stopVolt),
      stopCurr: "—",
      cap: "—",
      rate: dash(rate),
      stopRate: "—",
      other: bits.join("；") || "—"
    };
  });
  return {
    steps: steps,
    meta: {
      count: steps.length,
      num: info.getAttribute("Num") || "",
      creator: headValue("Creator"),
      pn: headValue("PN"),
      startStep: headValue("Start_Step"),
      specificCap: headValue("SpecificCap")
    }
  };
}

(function () {
  "use strict";
  const panels = Array.prototype.slice.call(document.querySelectorAll(".step-panel"));
  const tabs = Array.prototype.slice.call(document.querySelectorAll(".step"));
  const prevBtn = document.getElementById("prevBtn");
  const nextBtn = document.getElementById("nextBtn");
  const startBtn = document.getElementById("startBtn");
  const startCtl = document.getElementById("startCtl");
  const summary = document.getElementById("startSummary");
  const page = document.querySelector(".startpage");
  const fullChannel = page.dataset.channel;
  const blocked = page.dataset.blocked === "1";
  let current = 0;
  let startstopEnabled = false;
  let startBusy = false;
  let startDone = false;
  const state = { file: "", parsed: null,
                  barcode: "", batch: "", creator: "", dir: "", fmt: "NDA",
                  root: document.getElementById("bRoot").value.trim() };

  function show(i) {
    current = Math.max(0, Math.min(panels.length - 1, i));
    panels.forEach(function (p, k) { p.hidden = k !== current; });
    tabs.forEach(function (t, k) {
      if (k === current) t.setAttribute("aria-current", "step");
      else t.removeAttribute("aria-current");
    });
    prevBtn.disabled = current === 0;
    const last = current === panels.length - 1;
    nextBtn.hidden = last;
    startBtn.hidden = !last;
    nextBtn.disabled = !state.parsed;
    refreshStartBtn();
    if (last) review();
    summary.textContent = chShort + " · " + (state.file || "未选工步文件")
      + (state.parsed ? " · " + state.parsed.steps.length + " 步" : "");
  }

  function setText(id, text) {
    const el = document.getElementById(id);
    if (el) el.textContent = text || "—";
  }

  function review() {
    setText("rChannel", chShort + " · " + chState);
    setText("rFile", state.file || "—");
    setText("rSteps", state.parsed ? state.parsed.steps.length + " 步" : "—");
    setText("rStart", state.parsed && state.parsed.meta.startStep
      ? state.parsed.meta.startStep : "—");
    setText("rBarcode", state.barcode || "—");
    setText("rBatch", state.batch || "—");
    setText("rCreator", state.creator || "—");
    setText("rDir", state.dir || "—");
    setText("rFmt", state.fmt);
    const items = [
      [!blocked, blocked ? "通道当前不可启动：" + chReason : "通道状态可启动"],
      [!!state.parsed, state.parsed ? "已解析工步文件（" + state.parsed.steps.length + " 步）" : "未选择/未解析工步文件"],
      [!!state.barcode, state.barcode ? "已填电池条码" : "电池条码未填"],
      [rootOk(), rootOk() ? "工步根目录有效" : "工步根目录无效"],
      [!!state.dir, state.dir ? "已填备份目录" : "备份目录未填"]
    ];
    const box = document.getElementById("rChecks");
    box.replaceChildren();
    items.forEach(function (it) {
      const row = document.createElement("div");
      row.className = "chk " + (it[0] ? "ok" : "warn");
      const mark = document.createElement("span");
      mark.className = "mark";
      mark.textContent = it[0] ? "✓" : "!";
      const text = document.createElement("span");
      text.textContent = it[1];
      row.append(mark, text);
      box.appendChild(row);
    });
  }

  function renderMeta(meta) {
    const mismatch = meta.num && String(meta.num) !== String(meta.count)
      ? "（Num=" + meta.num + "）" : "";
    setText("metaSteps", meta.count + " 步" + mismatch);
    setText("metaCreator", meta.creator);
    setText("metaPN", meta.pn);
    setText("metaCap", meta.specificCap);
    setText("metaStart", meta.startStep);
  }

  function rootValue() {
    let v = state.root;
    const sep = String.fromCharCode(92);
    while (v.endsWith("/") || v.endsWith(sep)) v = v.slice(0, -1);
    return v;
  }
  function rootOk() {
    const v = rootValue();
    return /^[A-Za-z]:/.test(v) && v.charAt(2) === String.fromCharCode(92);
  }
  function filePath() {
    return rootValue() + String.fromCharCode(92) + state.file;
  }
  function setCtl(text) { startCtl.textContent = text || ""; }

  function canStart() {
    return startstopEnabled && !blocked && !!state.parsed && !!state.barcode
      && rootOk() && !startBusy && !startDone;
  }

  function refreshStartBtn() {
    startBtn.disabled = !canStart();
    startBtn.textContent = startstopEnabled
      ? (startBusy ? "提交中…" : (startDone ? "已提交" : "确认启动"))
      : "确认启动（未使能）";
    startBtn.title = startstopEnabled ? "" : "启动/停止未使能：缺少 .startstop_enabled";
  }

  async function startstopInit() {
    try {
      const r = await fetch("/neware/grid/api/startstop/config", {cache: "no-store"});
      const cfg = await r.json();
      startstopEnabled = Boolean(cfg.enabled);
    } catch (e) {
      startstopEnabled = false;
    }
    refreshStartBtn();
  }

  function renderSteps(parsed) {
    const tbody = document.getElementById("stepRows");
    tbody.replaceChildren();
    parsed.steps.forEach(function (r) {
      const tr = document.createElement("tr");
      [r.id, r.name, r.time, r.volt, r.curr, r.stopVolt, r.stopCurr,
       r.cap, r.rate, r.stopRate, r.other].forEach(function (v, idx) {
        const td = document.createElement("td");
        if ([0, 3, 4, 5, 6, 7, 8, 9].indexOf(idx) >= 0) td.className = "num";
        td.textContent = v;
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    });
    document.getElementById("stepTable").hidden = false;
  }

  function showParseError(msg) {
    state.parsed = null;
    const tbody = document.getElementById("stepRows");
    tbody.replaceChildren();
    const tr = document.createElement("tr");
    const td = document.createElement("td");
    td.colSpan = 11;
    td.textContent = msg;
    tr.appendChild(td);
    tbody.appendChild(tr);
    const warn = document.getElementById("parseWarn");
    warn.hidden = false;
    warn.textContent = "解析失败：" + msg;
    setText("stepTitle", state.file || "工步文件");
    setText("stepSub", "解析失败，工步表未生成");
    nextBtn.disabled = true;
  }

  tabs.forEach(function (t, i) { t.addEventListener("click", function () { show(i); }); });
  prevBtn.addEventListener("click", function () { show(current - 1); });
  nextBtn.addEventListener("click", function () { show(current + 1); });
  document.getElementById("bRoot").addEventListener("input", function (e) {
    state.root = e.target.value.trim();
    if (current === panels.length - 1) review();
    refreshStartBtn();
  });

  /* 文件选择：HTTPS 用 showDirectoryPicker；HTTP 8091 退到 webkitdirectory。
     ★ 只列 .xml；选中后在本机读文本 + DOMParser 解析，不上传。 */
  const dirInput = document.getElementById("pickDir");
  const pickBtn = document.getElementById("pickBtn");
  const fileList = document.getElementById("fileList");
  const fileEmpty = document.getElementById("fileEmpty");
  const fileCount = document.getElementById("fileCount");
  const fileName = document.getElementById("dirName");

  function renderFiles(entries) {
    fileList.replaceChildren();
    entries.sort(function (a, b) { return a.name.localeCompare(b.name, "zh-CN"); });
    fileCount.textContent = entries.length + " 个";
    fileEmpty.hidden = entries.length !== 0;
    entries.forEach(function (entry) {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "fileitem";
      b.dataset.file = entry.name;
      const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      svg.setAttribute("viewBox", "0 0 16 16");
      svg.setAttribute("aria-hidden", "true");
      const p = document.createElementNS("http://www.w3.org/2000/svg", "path");
      p.setAttribute("d", "M4 2h5l3 3v9H4z M9 2v3h3");
      svg.appendChild(p);
      const span = document.createElement("span");
      span.textContent = entry.name;
      b.append(svg, span);
      b.addEventListener("click", function () { selectFile(entry); });
      fileList.appendChild(b);
    });
  }

  async function selectFile(entry) {
    state.file = entry.name;
    state.parsed = null;
    document.querySelectorAll(".fileitem").forEach(function (it) {
      if (it.dataset.file === entry.name) {
        it.classList.add("on");
        it.setAttribute("aria-current", "true");
      } else {
        it.classList.remove("on");
        it.removeAttribute("aria-current");
      }
    });
    setText("stepTitle", entry.name);
    setText("stepSub", "读取中…");
    document.getElementById("parseWarn").hidden = true;
    try {
      const file = entry.file || (entry.handle ? await entry.handle.getFile() : null);
      if (!file) throw new Error("读不到文件内容");
      const parsed = parseStepXml(await file.text());
      state.parsed = parsed;
      startDone = false;
      setCtl("");
      renderSteps(parsed);
      renderMeta(parsed.meta);
      setText("stepSub", parsed.steps.length +
        " 个工步 · 只读预览 · 浏览器本地解析 · 不上传");
    } catch (e) {
      showParseError(e && e.message ? e.message : "解析失败");
    }
    show(current);
  }

  pickBtn.addEventListener("click", async function () {
    if (window.showDirectoryPicker && window.isSecureContext) {
      try {
        const dir = await window.showDirectoryPicker({ mode: "read" });
        const entries = [];
        for await (const entry of dir.values()) {
          if (entry.kind === "file" && /\\.xml$/i.test(entry.name)) {
            entries.push({ name: entry.name, handle: entry });
          }
        }
        fileName.textContent = dir.name;
        fileName.title = dir.name;
        renderFiles(entries);
        return;
      } catch (e) {
        if (e && e.name === "AbortError") return;
      }
    }
    dirInput.click();
  });
  dirInput.addEventListener("change", function () {
    const files = Array.prototype.slice.call(dirInput.files || []);
    const first = files[0];
    const top = first && first.webkitRelativePath
      ? first.webkitRelativePath.split("/")[0] : "已选目录";
    fileName.textContent = top;
    fileName.title = top;
    renderFiles(files.filter(function (f) { return /\\.xml$/i.test(f.name); })
      .map(function (f) { return { name: f.name, file: f }; }));
  });

  [["bBarcode", "barcode"], ["bBatch", "batch"], ["bCreator", "creator"], ["bDir", "dir"]]
    .forEach(function (pair) {
      const el = document.getElementById(pair[0]);
      el.addEventListener("input", function () {
        state[pair[1]] = el.value.trim();
        if (current === panels.length - 1) review();
        if (pair[1] === "barcode") refreshStartBtn();
      });
    });
  document.querySelectorAll('input[name="ffmt"]').forEach(function (el) {
    el.addEventListener("change", function () {
      if (el.checked) state.fmt = el.value;
      if (current === panels.length - 1) review();
    });
  });

  const startModal = document.createElement("div");
  startModal.className = "startmodal";
  startModal.hidden = true;
  startModal.innerHTML =
    '<div class="startmodal-back" data-close></div>' +
    '<div class="startmodal-card" role="dialog" aria-modal="true" aria-labelledby="smTitle">' +
    '<h2 id="smTitle"></h2><p id="smBody"></p>' +
    '<label class="check"><input type="checkbox" id="smReady"> 已装好样品，可以启动</label>' +
    '<div class="startmodal-actions">' +
    '<button class="btn btn-secondary" type="button" data-close>取消</button>' +
    '<button class="btn btn-primary" type="button" id="smConfirm" disabled>确认启动</button>' +
    "</div></div>";
  document.body.appendChild(startModal);
  const smReady = startModal.querySelector("#smReady");
  const smConfirm = startModal.querySelector("#smConfirm");

  function closeStartModal() { startModal.hidden = true; }

  function openStartModal() {
    if (!canStart()) return;
    document.getElementById("smTitle").textContent = "确认启动 " + chShort + "？";
    document.getElementById("smBody").textContent =
      state.file + " · " + state.barcode + (state.dir ? " · 备份到 " + state.dir : "");
    smReady.checked = false;
    smConfirm.disabled = true;
    startModal.hidden = false;
    smReady.focus();
  }

  function openStartModalOrWarn() {
    if (!startstopEnabled) {
      setCtl("启动/停止未使能：缺少 .startstop_enabled");
      return;
    }
    openStartModal();
  }

  startBtn.addEventListener("click", openStartModalOrWarn);
  startModal.addEventListener("click", function (e) {
    if (e.target.closest("[data-close]")) closeStartModal();
  });
  startModal.addEventListener("keydown", function (e) {
    if (e.key === "Escape") { e.preventDefault(); closeStartModal(); }
  });
  smReady.addEventListener("change", function () {
    smConfirm.disabled = !smReady.checked;
  });
  smConfirm.addEventListener("click", function () {
    closeStartModal();
    startAsk();
  });

  async function startAsk() {
    startBusy = true;
    setCtl("已提交，等待采集器执行…");
    refreshStartBtn();
    try {
      const body = {
        channel: fullChannel,
        action: "start",
        stepFile: filePath(),
        barcode: state.barcode,
        batch: state.batch,
        creator: state.creator,
        note: document.getElementById("bNote").value.trim(),
        mass: document.getElementById("bMass").value.trim(),
        capacity: document.getElementById("bCap").value.trim(),
        rateMode: document.getElementById("bRate").checked,
        confirm: true,
        confirmChannel: fullChannel
      };
      if (state.dir) {
        body.backupDir = state.dir;
        body.fileType = state.fmt;
      }
      const r = await fetch("/neware/grid/api/startstop", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify(body)
      });
      const d = await r.json();
      if (!r.ok || !d.ok) throw new Error(d.error || "提交失败");
      await startPoll(d.id);
    } catch (e) {
      setCtl("提交失败：" + e.message);
    } finally {
      startBusy = false;
      refreshStartBtn();
    }
  }

  async function startPoll(id) {
    for (let i = 0; i < 150; i++) {
      await new Promise(function (resolve) { setTimeout(resolve, 2000); });
      const r = await fetch("/neware/grid/api/startstop/result?id=" +
                            encodeURIComponent(id), {cache: "no-store"});
      if (!r.ok) continue;
      const d = await r.json();
      if (d.state === "queued") {
        setCtl("已提交，等待采集器执行…");
        continue;
      }
      if (d.state === "done") {
        startDone = Boolean(d.ok);
        setCtl(d.ok ? "设备确认启动" : "设备确认失败：" + (d.error || ""));
        return;
      }
      const prefix = {expired: "请求已过期", refused: "请求被拒绝",
                      failed: "执行失败"}[d.state] || "未完成";
      setCtl(prefix + "：" + (d.error || ""));
      return;
    }
    setCtl("300 秒内没有拿到结果；请求已过期，可重新提交。");
  }

  startstopInit();
  show(0);
})();
"""

def resolve_channel(value: Any) -> str | None:
    """接受全名或界面短名（10-5）；只认 8 路白名单。"""
    raw = str(value or "").strip()
    if raw in CHANNELS:
        return raw
    if raw.startswith("10-") and ("27-188-" + raw) in CHANNELS:
        return "27-188-" + raw
    return None


def channel_state(row: dict[str, Any] | None) -> dict[str, Any]:
    """设备状态 → 启动页状态。start 只放行 stop / finish / protect。"""
    if (not row or row.get("stale") or row.get("status") == "offline"
            or str(row.get("deviceStatus") or "unknown").lower() == "unknown"):
        return dict(text="离线", cls="mute", startable=False, warn=False,
                    reason="离线/无快照：先确认设备在线，再启动。")
    raw = str(row.get("deviceStatus") or "").lower()
    if raw == "working":
        return dict(text="运行中", cls="run", startable=False, warn=False,
                    reason="通道正在测试，不能再次启动；先停止或等它结束。")
    if raw == "pause":
        return dict(text="已暂停", cls="warn", startable=False, warn=False,
                    reason="通道已暂停；先接续或停止，再决定是否重新启动。")
    if raw == "stop":
        return dict(text="已停止", cls="mute", startable=True, warn=False, reason="")
    if raw == "finish":
        return dict(text="已结束", cls="mute", startable=True, warn=False, reason="")
    if raw == "protect":
        return dict(text="保护", cls="bad", startable=True, warn=True,
                    reason="设备处于保护状态；确认已排除保护原因后再启动。")
    return dict(text="状态未知", cls="mute", startable=False, warn=False,
                reason="状态未知，先确认设备在线。")


def _snapshot(root: Path) -> dict[str, Any]:
    return {row["channel"]: row for row in grid_live.read_snapshots(Path(root))}


def render_start(root: Path, channel: Any) -> bytes:
    key = resolve_channel(channel)
    if key is None:
        raise ValueError("通道参数无效")
    row = _snapshot(root).get(key)
    st = channel_state(row)
    short = SHORT[key]
    test_id = (row or {}).get("testId") or ""
    blocked = "1" if not st["startable"] else "0"
    warn = f'<div class="banner warn">{html.escape(st["reason"])}</div>' if st["warn"] else ""
    stop = ("" if st["startable"] else
            f'<div class="banner bad">{html.escape(st["reason"])}</div>')
    test_line = (f" · 测试号 {html.escape(str(test_id))}" if test_id else "")
    body = f"""
<div class="startpage" data-blocked="{blocked}" data-channel="{html.escape(key)}"
     data-short="{html.escape(short)}" data-state="{html.escape(st['text'])}"
     data-reason="{html.escape(st['reason'])}">
  <nav class="crumbs" aria-label="面包屑">
    <a href="/neware/devices/bts">设备 · 新威</a><span class="sp">/</span>
    <span>{html.escape(short)}</span><span class="sp">/</span><span>启动实验</span>
  </nav>
  <header class="sp-head">
    <div>
      <h1>启动实验</h1>
      <p>通道 <b>{html.escape(short)}</b> · <span class="pill {st['cls']}">{html.escape(st['text'])}</span>{test_line}
        · 工步文件来自 BTS 主机（只读）</p>
    </div>
    <div class="actions">
      <span class="pill mute">只读配置</span>
      <a class="btn btn-secondary" href="/neware/devices/bts">取消</a>
    </div>
  </header>
  {stop}{warn}
  <div class="banner bad" id="parseWarn" hidden></div>
  <nav class="steps" aria-label="启动步骤">
    <button class="step" type="button" data-step="0"><span class="n">1</span>工步文件</button>
    <button class="step" type="button" data-step="1"><span class="n">2</span>条码与样品</button>
    <button class="step" type="button" data-step="2"><span class="n">3</span>数据备份</button>
    <button class="step" type="button" data-step="3"><span class="n">4</span>确认启动</button>
  </nav>

  <section class="step-panel" data-panel="0">
    <div class="split">
      <aside class="filebox" aria-label="工步文件列表">
        <div class="filebox-head">
          <div><b>工步文件</b><span class="muted" id="fileCount">0 个</span></div>
          <button class="btn btn-ghost" type="button" id="pickBtn">选择工步目录…</button>
        </div>
        <div class="pathbar" title="{html.escape(DEFAULT_TEMPLATE_DIR)}">
          <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M2 4h4l1.5 2H14v7H2z"/></svg>
          <span id="dirName">{html.escape(DEFAULT_TEMPLATE_DIR)}</span>
        </div>
        <input id="pickDir" type="file" webkitdirectory multiple hidden>
        <div class="filelist" id="fileList"></div>
        <div class="empty-inline" id="fileEmpty">尚未选择目录</div>
      </aside>
      <div class="stepmain">
        <div class="card-head">
          <div>
            <h2 id="stepTitle">未选择工步文件</h2>
            <p id="stepSub">选择文件后在此显示工步表（浏览器本地解析，不上传）</p>
          </div>
          <span class="badge">只读</span>
        </div>
        <div class="step-table" id="stepTable">
          <table class="data">
            <caption class="sr-only">工步只读预览</caption>
            <thead><tr>
              <th scope="col" class="num">工步号</th><th scope="col">工步名称</th>
              <th scope="col">工步时间</th><th scope="col" class="num">电压(V)</th>
              <th scope="col" class="num">电流(mA)</th><th scope="col" class="num">截止电压(V)</th>
              <th scope="col" class="num">截止电流(mA)</th><th scope="col" class="num">容量(mAh)</th>
              <th scope="col" class="num">倍率(C)</th><th scope="col" class="num">截止倍率(C)</th>
              <th scope="col">其他</th>
            </tr></thead>
            <tbody id="stepRows"><tr><td colspan="11">选择工步文件后在此显示（浏览器本地解析，不上传）。</td></tr></tbody>
          </table>
        </div>
        <div class="step-meta">
          <span>工步数 <b id="metaSteps">—</b></span>
          <span>创建者 <b id="metaCreator">—</b></span>
          <span>PN <b id="metaPN">—</b></span>
          <span>标称比容量 <b id="metaCap">—</b> mAh/g</span>
          <span>起始工步 <b id="metaStart">—</b></span>
        </div>
        <div class="field" style="margin-top:10px">
          <label for="bRoot">工步根目录（BTS 主机）</label>
          <input class="input" id="bRoot" value="{html.escape(DEFAULT_TEMPLATE_DIR)}" autocomplete="off">
        </div>
      </div>
    </div>
  </section>

  <section class="step-panel" data-panel="1" hidden>
    <div class="formcard">
      <div class="formgrid">
        <div class="field">
          <label for="bBarcode">电池条码</label>
          <input class="input" id="bBarcode" placeholder="扫枪或手输，例：HH-2026-0301" autocomplete="off">
        </div>
        <div class="field">
          <label for="bBatch">电池批号</label>
          <input class="input" id="bBatch" placeholder="例：NCM811-2026-11" autocomplete="off">
        </div>
        <div class="field">
          <label for="bCreator">创建者</label>
          <input class="input" id="bCreator" placeholder="例：张三" autocomplete="off">
        </div>
        <div class="field">
          <label for="bMass">活性物质</label>
          <div class="unit-input"><input class="input" id="bMass" type="number" step="0.01" placeholder="—"><span class="unit">mg</span></div>
        </div>
        <div class="field">
          <label for="bCap">标称比容量</label>
          <div class="unit-input"><input class="input" id="bCap" type="number" step="0.1" placeholder="—"><span class="unit">mAh/g</span></div>
        </div>
        <div class="field">
          <label>显示方式</label>
          <label class="check"><input type="checkbox" id="bRate"> 倍率模式</label>
        </div>
        <div class="field full">
          <label for="bNote">备注</label>
          <textarea id="bNote" placeholder="例：NCM811 半电池，2026-11-12 批"></textarea>
        </div>
      </div>
    </div>
  </section>

  <section class="step-panel" data-panel="2" hidden>
    <div class="formcard">
      <div class="form-section">
        <h2>备份目录</h2>
        <div class="field">
          <label for="bDir">BTS 主机上的目录</label>
          <input class="input" id="bDir" placeholder="例：D:\\测试数据\\黄埔\\放电\\20261112" autocomplete="off">
          <div class="field-hint">路径在 BTS 主机上；平台只传递参数，不创建、不删除目录。</div>
        </div>
      </div>
      <div class="form-section">
        <h2>文件格式</h2>
        <div class="radio-group" role="radiogroup" aria-label="文件格式">
          <label class="radio"><input type="radio" name="ffmt" value="NDA" checked> NDA（BTS 原生）</label>
          <label class="radio"><input type="radio" name="ffmt" value="EXCEL"> EXCEL</label>
        </div>
      </div>
    </div>
  </section>

  <section class="step-panel" data-panel="3" hidden>
    <div class="review">
      <div class="card">
        <div class="card-head"><div><h2>本次启动</h2></div></div>
        <dl>
          <dt>通道</dt><dd id="rChannel">—</dd>
          <dt>工步文件</dt><dd id="rFile">—</dd>
          <dt>工步数</dt><dd id="rSteps">—</dd>
          <dt>起始工步</dt><dd id="rStart">—</dd>
          <dt>电池条码</dt><dd id="rBarcode">—</dd>
          <dt>电池批号</dt><dd id="rBatch">—</dd>
          <dt>创建者</dt><dd id="rCreator">—</dd>
        </dl>
      </div>
      <div class="card">
        <div class="card-head"><div><h2>数据备份</h2></div></div>
        <dl>
          <dt>备份目录</dt><dd id="rDir">—</dd>
          <dt>文件格式</dt><dd id="rFmt">NDA</dd>
        </dl>
      </div>
    </div>
    <div class="card" style="margin-top:14px">
      <div class="card-head"><div><h2>启动前检查</h2></div></div>
      <div id="rChecks" class="checklist"></div>
    </div>
  </section>

  <div class="startbar">
    <div class="startbar-sum">
      <span id="startSummary">{html.escape(short)} · 未选工步文件</span>
      <span id="startCtl" role="status"></span>
    </div>
    <div class="startbar-actions">
      <button class="btn btn-secondary" type="button" id="prevBtn" disabled>上一步</button>
      <button class="btn btn-primary" type="button" id="nextBtn" disabled>下一步</button>
      <button class="btn btn-primary" type="button" id="startBtn" hidden disabled
              title="启动/停止未使能">确认启动（未使能）</button>
    </div>
  </div>
</div>
<script>
const chShort = {short!r};
const chState = {st['text']!r};
const chReason = {st['reason']!r};
{JS}
</script>
"""
    return ui_layout.page(root, f"启动实验 · {short}", body,
                          "/neware/devices/bts", extra_css=CSS)
