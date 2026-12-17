"""问答/会话/ASR 路由与助手健康探测（从 console.py 原样抽出，2026-12-05）。

★ 原样搬迁：/ai/ask 事件、5 个会话接口、语音识别、AI 图与 /ai/agent/health。
★ 方法转函数：第一个参数为 HTTP handler；逻辑与状态码未改。
"""
from __future__ import annotations

import array
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import uuid
import wave
from datetime import datetime
from pathlib import Path

import paths
import agent_client
import agent_guard
import agent_health
import agent_trace
import answer_receipt
import chat_sessions
import context_budget
import ui_ai
from dataset_info import page
from ui.figures import figure_rel


ASR_MAX_BYTES = 4_000_000       # 60 秒 16k/16bit 单声道约 1.9 MB，留双倍余量

ASR_MAX_SECONDS = 60.0          # 与前端那个 60 秒上限一致（两处要一起改）

ASR_LOCK = threading.Lock()

ASR_WAIT_S = 10                 # 等锁上限：等不到就回 503「忙」，别让请求挂住

CHAT_BODY_LIMIT = 64 * 1024    # 会话接口的 POST 体上限（64KB）

# 批次 7：输入长度上限（防超长文本撑爆会话/trace/上下文记账）。
ASK_MAX_Q = 8000
ASK_MAX_DEVICE = 128
SESSION_MAX_Q = 8000
SESSION_MAX_DEVICE = 128
SESSION_MAX_TITLE = 200

_CHAT_SAVE_WARNED = False
_TOOL_SAVE_WARNED = False
_CONTEXT_LOG_WARNED = False

AGENT_HEALTH_BASE = (os.environ.get("AGENT_HEALTH_BASE", "").strip()
                     or agent_health.DEFAULT_BASE)

AGENT_HEALTH_MODEL_BASE = (os.environ.get("AGENT_HEALTH_MODEL_BASE", "").strip()
                           or agent_health.DEFAULT_MODEL_BASE)

AGENT_HEALTH_AGENT = os.environ.get("AGENT_HEALTH_AGENT", "").strip() or "default"

HEALTH_HTTP_TIMEOUT = 0.8      # 每个配置接口最多 0.8 秒（本机/局域网，慢成这样已经算坏了）

HEALTH_PROBE_TIMEOUT = 1.6     # ?deep=1 的探针：1.6 秒没回就当失败，不让页面挂住

HEALTH_LOCK_WAIT = 1.0         # 上一次体检还没完就如实说"忙"，不让请求排在后面等

HEALTH_LOCK = threading.Lock()

def _asr_paths() -> tuple[Path, Path, Path]:
    """识别用的三个路径（python / 脚本 / 模型），**全部可用环境变量覆盖**。

    ★ 默认 python 就是本进程的 `sys.executable`：盒子上缺 python3-venv，
      依赖装在 `~/batterylab/.asr_pkgs/`、由 asr_once.py 自己加 sys.path，
      所以**没有 venv**，用系统 python3 直接跑（2026-10-20 实测）。
    """
    return (Path(os.environ.get("ASR_PYTHON") or sys.executable),
            Path(os.environ.get("ASR_SCRIPT") or paths.APP_DIR / "asr_once.py"),
            Path(os.environ.get("ASR_MODEL")
                 or paths.VENDOR_DIR / "asr" / "whisper-small-int8-ov"))

def _asr_check_wav(body: bytes) -> str:
    """合法返回空串，不合法返回人话原因（用 `wave` 真解析，不靠 RIFF 魔数猜）。"""
    import io
    import wave
    try:
        with wave.open(io.BytesIO(body), "rb") as w:
            if w.getnchannels() != 1:
                return "只支持单声道录音"
            if w.getsampwidth() != 2:
                return "只支持 16 位 PCM 录音"
            if w.getframerate() != 16000:
                return "采样率必须是 16000"
            if w.getnframes() / float(w.getframerate()) > ASR_MAX_SECONDS:
                return "录音太长了（最多 60 秒）"
    except Exception:
        return "这不是一个能读的 WAV 文件"
    return ""

def _asr_debug(wav_path: str) -> None:
    """调试留存：只有设了 `ASR_DEBUG_DIR` 才保存最近 5 段录音 + 音量统计。

    ★ 默认关闭（不设环境变量就什么都不留）；调试完把变量去掉即可。
      音频只落在盒子本地，供人工试听/对比模型，不写日志、不外发。
    """
    root = os.environ.get("ASR_DEBUG_DIR")
    if not root:
        return
    try:
        import array
        import wave
        d = Path(root).expanduser()
        d.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        dst = d / f"asr_{stamp}.wav"
        shutil.copyfile(wav_path, dst)
        with wave.open(str(dst), "rb") as w:
            n, rate, ch, sw = w.getnframes(), w.getframerate(), w.getnchannels(), w.getsampwidth()
            data = w.readframes(n)
        stats = {"seconds": round(n / rate, 2), "rate": rate, "channels": ch, "width": sw}
        if sw == 2 and data:
            a = array.array("h")
            a.frombytes(data)
            peak = max(abs(x) for x in a) / 32768.0
            rms = (sum(x * x for x in a) / len(a)) ** 0.5 / 32768.0
            stats.update({"peak": round(peak, 3), "rms": round(rms, 4)})
        (d / f"asr_{stamp}.json").write_text(
            json.dumps(stats, ensure_ascii=False), encoding="utf-8")
        # 只留最近 5 组（wav + json），避免越攒越多
        wavs = sorted(d.glob("asr_*.wav"))
        for old in wavs[:-5]:
            old.unlink(missing_ok=True)
            old.with_suffix(".json").unlink(missing_ok=True)
    except Exception:
        pass          # ★ 调试留存绝不影响识别本身

def _asr_transcribe(body: bytes) -> dict:
    """跑一次识别；成功返回 {"text","elapsed_s"}，失败抛 RuntimeError(消息, 状态码)。

    ★ 子进程的输出契约（与 asr_once.py 约定）：stdout **最后一行**是一行 JSON。
      前面多打几行日志不影响；读不出来就当失败（502），别猜。
    """
    py, script, model = _asr_paths()
    for p, what in ((py, "ASR_PYTHON"), (script, "ASR_SCRIPT"), (model, "ASR_MODEL")):
        if not p.exists():
            raise RuntimeError(f"语音识别还没安装好（缺 {what}）", 503)
    import tempfile
    fd, path = tempfile.mkstemp(suffix=".wav")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(body)
        _asr_debug(path)
        # ★ OMP_NUM_THREADS=2：别让一个识别把盒子的核全占了（采集/页面还要跑）
        env = dict(os.environ, OMP_NUM_THREADS="2")
        try:
            cmd = [str(py), str(script), "--wav", path, "--model", str(model)]
            # ★ 别和 35B 抢 CPU：Linux 上降优先级（Windows 没有 nice，跳过；
            #   OMP_NUM_THREADS=2 已经限了线程数）。
            if os.name != "nt":
                _nice = shutil.which("nice")
                if _nice:
                    cmd = [_nice, "-n", "10"] + cmd
            r = subprocess.run(cmd, capture_output=True, text=True,
                               timeout=float(os.environ.get("ASR_TIMEOUT", "60")), env=env)
        except subprocess.TimeoutExpired:
            raise RuntimeError("语音识别超时，请重试", 504) from None
        if r.returncode != 0:
            tail = (r.stderr or "").strip().splitlines()[-1:] or ["识别进程失败"]
            raise RuntimeError(f"没听清，请再说一遍（{tail[0][:120]}）", 502)
        lines = [ln for ln in (r.stdout or "").splitlines() if ln.strip()]
        try:
            got = json.loads(lines[-1])
            return {"text": str(got.get("text") or "").strip(),
                    "elapsed_s": got.get("elapsed_s")}
        except Exception:
            raise RuntimeError("识别结果读不出来", 502) from None
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass

def _warn_chat_save(exc: BaseException) -> None:
    """会话落盘失败：每个进程只喊一次（每条消息都喊会把日志刷满）。"""
    global _CHAT_SAVE_WARNED
    if _CHAT_SAVE_WARNED:
        return
    _CHAT_SAVE_WARNED = True
    print(f"[WARN] 会话历史落盘失败（这一轮不记历史，回答照常）："
          f"{type(exc).__name__}: {exc}", file=sys.stderr)

def _warn_tool_save(exc: BaseException) -> None:
    """工具旁路落盘失败：同样每个进程只喊一次，**绝不打断回答**。"""
    global _TOOL_SAVE_WARNED
    if _TOOL_SAVE_WARNED:
        return
    _TOOL_SAVE_WARNED = True
    print(f"[WARN] 工具留痕落盘失败（这一轮不记留痕，回答照常）："
          f"{type(exc).__name__}: {exc}", file=sys.stderr)

def _output_text(output) -> str:
    """工具返回统一成文本（与 agent_trace / agent_guard 的口径一致）。"""
    if isinstance(output, str):
        return output
    if isinstance(output, (dict, list)):
        try:
            return json.dumps(output, ensure_ascii=False)
        except (TypeError, ValueError):
            return ""
    if output is None:
        return ""
    return str(output)

def _context_text(question: str, answer: str, tool_outputs: list) -> str:
    """这一轮交给上下文估算的文本：问题 + 回答 + 所有工具返回。"""
    parts = [str(question or ""), str(answer or "")]
    parts.extend(_output_text(out) for out in (tool_outputs or []))
    return "\n".join(parts)

def _session_context_text(store, sid: str, question: str, answer: str,
                          tool_outputs: list) -> str:
    """会话累计的上下文估算文本：**整个会话**的消息 + 工具返回摘要。

    ★ 为什么不能只算这一轮：子环要反映“这个会话用了多少上下文”，
      单轮估算会随回答长短上下跳（实测 2%→8%→2%），看起来像被清零。
    ★ 旧 `web-…` 会话没有平台存储 → 退回单轮估算（如实降级，不编累计）。
    """
    parts: list[str] = []
    if store is not None and sid:
        try:
            for msg in store.messages(sid):
                text = msg.get("text") if isinstance(msg, dict) else ""
                if text:
                    parts.append(str(text))
            for rec in store.tools(sid):
                excerpt = rec.get("output_excerpt") if isinstance(rec, dict) else ""
                if excerpt:
                    parts.append(str(excerpt))
        except (OSError, ValueError):
            parts = []
    if not parts:
        return _context_text(question, answer, tool_outputs)
    return "\n".join(parts)

def _append_context_log(record: dict) -> None:
    """上下文告警落一行 `runtime/logs/agent/context.jsonl`（best-effort，绝不打断回答）。"""
    global _CONTEXT_LOG_WARNED
    try:
        path = paths.LOGS_DIR / "agent" / "context.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception as exc:                      # noqa: BLE001 —— 记账失败不影响回答
        if not _CONTEXT_LOG_WARNED:
            _CONTEXT_LOG_WARNED = True
            print(f"[WARN] 上下文记账落盘失败（这一轮照常回答）："
                  f"{type(exc).__name__}: {exc}", file=sys.stderr)

def ai_ask_events(text: str, session_id: str = "", store=None, device: str = "",
                  on_session=None):
    # ★ 一轮 = 一个 turn_id（时间 + uuid 短串）：旁路与 trace 靠它把"这一问的
    #   工具调用 / 最终回答"串起来（同一秒内两次提问也不会撞）。
    turn_id = datetime.now().strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:8]
    tools_used = 0
    tool_outputs: list = []          # 批 3 的 Guard 拿它核对回答里的数字（只收集）
    tool_infos: list = []            # 数据回执：工具名/参数/返回（只收集，不转发给界面）
    meta: dict | None = None
    wanted = (session_id or "").strip()
    kind = chat_sessions.classify_sid(wanted)
    if kind == "invalid":
        # 像平台号却形态不对 / 含 `/`、`..`：明确报错，**绝不**拼进文件名或静默换新会话
        yield ("error", {"code": "bad_session", "message": "会话号不合法"})
        return
    # kind == "legacy"：旧前端的 `web-…` 号 —— 不落盘、不建平台会话，原样交给 agent
    # （P1 先上后端、P2 才改页面；这段时间旧页面必须照常能问，行为一字不改）。
    if store is not None and kind in ("empty", "platform"):
        try:
            meta = store.ensure(wanted, text, device)
        except ValueError as exc:
            # 非法 sid（路径穿越等）：明确报错，**绝不**静默换成新会话
            yield ("error", {"code": "bad_session", "message": str(exc)})
            return
        except OSError as exc:
            # 存储坏了不挡问答（这一轮不落盘，照常回答），但要说一次。
            _warn_chat_save(exc)
            meta = None
        else:
            if meta["sid"] != wanted:
                payload = {"sid": meta["sid"], "title": meta["title"],
                           "device": meta["device"]}
                if on_session is not None:
                    on_session(payload)
                yield ("session", payload)

    def _save(role: str, body: str) -> None:
        if store is None or meta is None:
            return
        try:
            store.append(meta["sid"], role, body)
        except (OSError, ValueError) as exc:
            # 落盘失败不该把正在看的回答掐断，但**不许静默**：每个进程只喊一次，
            # 免得每条消息刷一行。
            _warn_chat_save(exc)

    # ★ 新会话把**平台发的 sid** 交给 agent：下一轮带同一个 sid 才接得上上下文
    #   （agent_client 对空 sid 会自己生成 `web-…`，那和平台历史是两套号）。
    agent_sid = meta["sid"] if meta else session_id
    for ev in agent_client.frames(text, agent_sid):
        if ev[0] == "delta":
            yield ("delta", {"text": ev[1]})
        elif ev[0] == "tool":
            yield ("status", {"text": ev[1]})
        elif ev[0] == "tool_call":
            # ★ 一次工具调用的**结构化记账**（批 2）：只写旁路 + trace，**不转发给界面**
            #   （界面仍只看上面那条 `("tool", 话术)`；参数/返回值不外流）。
            info = ev[1] if len(ev) > 1 and isinstance(ev[1], dict) else {}
            tools_used += 1
            tool_outputs.append(info.get("output"))
            tool_infos.append(info)
            # 平台会话（有 meta）才落旁路；旧 `web-…` 会话没有平台文件，只进 trace。
            if store is not None and meta is not None:
                try:
                    store.append_tool(meta["sid"], agent_trace.build_tool_record(
                        info, meta["sid"], turn_id))
                except Exception as exc:          # noqa: BLE001 —— 留痕失败绝不掐断回答
                    _warn_tool_save(exc)
            agent_trace.write_tool(None, agent_sid, turn_id, info)
        elif ev[0] == "done":
            # ★ 数据回执（2026-12-11 B 方案）：工具字段由平台拼，模型只写结论 + 下一步。
            #   回执是**附加证据**，不进 Guard 的"模型回答"（数字来源本来就是工具）。
            answer = ev[1]
            receipt = answer_receipt.build_receipt(tool_infos)
            body = answer + (("\n\n" + receipt) if receipt else "")
            # ★ 先落盘**原文 + 回执**，再 yield 给前端（actions 是界面附加的，不属于回答正文）
            _save("assistant", body)
            # ★ 领域 Guard（批 3）：只核对数字来源，**不改 answer、不阻断**；
            #   结论同时给前端（done.guard）和 trace（guard_result）。
            guard = agent_guard.verify_answer(text, answer, tool_outputs, tools_used)
            # ★ 上下文记账（批 5）：按**会话累计**（消息 + 工具摘要）估算，不再只算最后一轮。
            #   读不到模型端口 → level=unknown（不猜、不挡回答）；warn 才落一行日志。
            context = context_budget.check(_session_context_text(
                store, meta["sid"] if meta is not None else "", text, body, tool_outputs))
            if context["level"] == "warn":
                _append_context_log({
                    "ts": datetime.now().astimezone().isoformat(timespec="seconds"),
                    "session_id": agent_sid or "",
                    "turn_id": turn_id,
                    "estimated": context["estimated"],
                    "budget": context["budget"],
                    "max_model_len": context["max_model_len"],
                })
            # ★ trace 记账：先落 assistant，再记"这一轮答完"（tools_used 是事件数）。
            agent_trace.write_turn(None, agent_sid, turn_id, tools_used=tools_used,
                                   guard_result=guard, kind="answer")
            # ★ 指路按钮**只给回答里真提到的那几条**（`actions_for_text`）——
            #   原来是"无条件给全部四条"，于是回答下面又冒出四个按钮、和页面上
            #   "快捷操作"那四张卡重复（用户 2026-10-16 指出）。答完就没下文的那种
            #   （"10-1 跑了 104 圈"）一条都不给。
            # 回执以 delta 追加到界面（客户端已累积正文，done.text 不会重复显示）；
            # 指路按钮仍只依据**模型正文**，避免回执里的词触发多余按钮。
            if receipt:
                yield ("delta", {"text": "\n\n" + receipt})
            yield ("done", {"text": body, "actions": ui_ai.actions_for_text(answer),
                            "tools_used": tools_used,
                            "no_tool_call": tools_used == 0,
                            "guard": guard,
                            "context": context})
        else:
            # 失败也要留痕：历史里写清是哪一类错误，别让这一问凭空消失
            _save("assistant", f"[回答失败] {ev[1]}: {ev[2]}")
            # error 也是一轮结束：trace 记 answer 行（tools_used 照样带上）。
            agent_trace.write_turn(None, agent_sid, turn_id, tools_used=tools_used,
                                   guard_result=None, kind="answer")
            yield ("error", {"code": ev[1], "message": ev[2]})

def agent_health_snapshot(deep: bool = False) -> dict:
    """一次只读健康快照（给 `/ai/agent/health` 用）。

    `deep=False`（默认）只查 QwenPaw 的版本 / 生效模型 / 模型参数 / MCP 工具；
    `deep=True` 才追加工具调用探针（会真请求模型）。**任何异常都不外抛**。
    """
    def _now() -> str:
        # 页面上的时间一律这个形状（与 human_ts 一致，不带 ISO 的 T）
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    out = {"ok": False, "checks": [], "failed": [], "deep": bool(deep),
           "unreachable": False, "generated_at": _now()}

    if not HEALTH_LOCK.acquire(timeout=HEALTH_LOCK_WAIT):
        # 上一次体检还没结束：如实说，不排队等（页面不能因此挂住）
        out["checks"] = [{"name": "体检", "ok": False,
                          "detail": "上一次体检还没结束（助手响应太慢）"}]
        out["failed"] = ["体检"]
        return out
    try:
        old_http, old_probe = agent_health.HTTP_TIMEOUT, agent_health.PROBE_TIMEOUT
        agent_health.HTTP_TIMEOUT = HEALTH_HTTP_TIMEOUT
        agent_health.PROBE_TIMEOUT = HEALTH_PROBE_TIMEOUT
        try:
            res = agent_health.run_checks(
                base=AGENT_HEALTH_BASE, model_base=AGENT_HEALTH_MODEL_BASE,
                agent=AGENT_HEALTH_AGENT, skip_probe=not deep)
        finally:
            # ★ 一定还原：CLI 与将来的其它调用者仍用它们自己的宽超时
            agent_health.HTTP_TIMEOUT = old_http
            agent_health.PROBE_TIMEOUT = old_probe
    except Exception as exc:                                   # noqa: BLE001
        # 体检函数自己承诺不抛；这里再兜一层，保证页面永远拿到一个 JSON
        out["checks"] = [{"name": "体检", "ok": False,
                          "detail": f"{type(exc).__name__}: {exc}"}]
        out["failed"] = ["体检"]
        return out
    finally:
        HEALTH_LOCK.release()

    # `--skip-probe` 会留一条 `ok: None, skipped: true` —— 不是失败，也不是通过，
    # 不放进 checks（否则页面/脚本会把它当成一项结果）。
    checks = [c for c in (res.get("checks") or []) if c.get("ok") is not None]
    if not checks:
        # 体检没给任何一项 = 它的契约变了/坏了 —— 不能因为"没有失败项"就说正常
        out["checks"] = [{"name": "体检", "ok": False,
                          "detail": "体检没有返回任何检查项"}]
        out["failed"] = ["体检"]
        return out
    out["checks"] = [{"name": c.get("name") or "?", "ok": bool(c.get("ok")),
                      "detail": c.get("detail") or ""} for c in checks]
    out["failed"] = [c["name"] for c in out["checks"] if not c["ok"]]
    out["ok"] = not out["failed"]
    # 「不可达」= 连 /api/version 都拿不到（QwenPaw 整个没起来/端口不通）。
    # 页面据此说「助手不可达」，而不是把四项配置错误一口气列出来吓人。
    ver = next((c for c in out["checks"]
                if c["name"] == agent_health.T_VERSION), None)
    out["unreachable"] = bool(ver and not ver["ok"]
                              and "连不上" in (ver.get("detail") or ""))
    out["generated_at"] = _now()
    return out

def serve_asr(h):
    """POST /ai/asr：一段 WAV → 文字（**只读动作**：不写数据、不动设备）。

    状态码是契约（前端只认这几种）：415 不是 audio/wav｜413 太长｜422 WAV 不合规｜
    503 没安装/忙｜504 超时｜502 识别进程失败｜200 {"text","elapsed_s"}。
    """
    ctype = (h.headers.get("Content-Type") or "").split(";")[0].strip().lower()
    if ctype != "audio/wav":
        h._json({"error": "只收 audio/wav"}, 415)
        return
    try:
        n = int(h.headers.get("Content-Length") or 0)
    except ValueError:
        n = -1
    # ★ 先看**声明的**长度再读 body：超限时一个字节都不读
    #   （先读进来再拒绝，等于白扛一份几十 MB 的内存）
    if n < 0 or n > ASR_MAX_BYTES:
        h._json({"error": "录音太长了（最多约 60 秒）"}, 413)
        return
    body = h.rfile.read(n)
    why = _asr_check_wav(body)
    if why:
        h._json({"error": why}, 422)
        return
    if not ASR_LOCK.acquire(timeout=ASR_WAIT_S):
        h._json({"error": "语音识别忙，请稍后再试"}, 503)
        return
    try:
        h._json(_asr_transcribe(body), 200)
    except RuntimeError as exc:
        # RuntimeError(消息, 状态码) —— 两个参数是我们自己的约定，缺了就按 502
        msg, code = exc.args if len(exc.args) == 2 else (str(exc), 502)
        h._json({"error": msg}, code)
    finally:
        ASR_LOCK.release()

def chat_store(h) -> "chat_sessions.ChatStore":
    """会话目录 = `runtime/chat_sessions/`（data_dir 是 `runtime/data`）。

    单独一个目录，不写进 `data/` —— 那里是桶 + manifest + grid_live 的契约。
    """
    return chat_sessions.ChatStore(Path(h.data_dir).parent / "chat_sessions")

def read_json_object(h, limit: int = CHAT_BODY_LIMIT) -> dict:
    """读 POST 的 JSON 对象；坏 JSON / 空 body / 超限都抛 ValueError（路由回 400）。"""
    try:
        n = int(h.headers.get("Content-Length") or 0)
    except ValueError:
        n = 0
    if n <= 0:
        raise ValueError("请求体是空的")
    # ★ 先看声明的长度再读：超限时一个字节都不读
    if n > limit:
        raise ValueError(f"请求体太大（最多 {limit // 1024}KB）")
    try:
        obj = json.loads(h.rfile.read(n).decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ValueError("请求不是合法 JSON") from None
    if not isinstance(obj, dict):
        raise ValueError("请求体必须是 JSON 对象")
    return obj

def validate_ask_input(q: str, device: str = "") -> str:
    """`/ai/ask` 输入长度校验；合法返回空串，不合法返回固定人话原因。"""
    if len(str(q or "")) > ASK_MAX_Q:
        return f"问题太长（最多 {ASK_MAX_Q} 字符）"
    if len(str(device or "")) > ASK_MAX_DEVICE:
        return f"设备标识太长（最多 {ASK_MAX_DEVICE} 字符）"
    return ""


def serve_sessions_create(h):
    """POST /ai/sessions：建会话（sid 由服务端发，标题 = 首问截断）。"""
    try:
        body = read_json_object(h)
        question = str(body.get("question") or "")
        device = str(body.get("device") or "")
        if len(question) > SESSION_MAX_Q:
            raise ValueError(f"问题太长（最多 {SESSION_MAX_Q} 字符）")
        if len(device) > SESSION_MAX_DEVICE:
            raise ValueError(f"设备标识太长（最多 {SESSION_MAX_DEVICE} 字符）")
        meta = chat_store(h).create(question, device)
    except ValueError as exc:
        h._json({"ok": False, "error": str(exc)}, 400)
        return
    except OSError as exc:
        h._json({"ok": False, "error": f"会话存不下来：{exc}"}, 500)
        return
    h._json({"ok": True, "sid": meta["sid"], "title": meta["title"],
                "device": meta["device"], "created_at": meta["created_at"]})

def serve_sessions_list(h, q=None):
    """GET /ai/sessions：历史会话（updated_at 倒序）。

    `q` 按 title / sid 子串过滤（大小写不敏感）；`limit` 缺省 500，
    非法值交给 `ChatStore.list()` 的 clamp（回退 500，不 500）。
    """
    if isinstance(q, dict):
        search = q.get("q")
        raw_limit = q.get("limit")
    else:
        search = q
        raw_limit = None
    limit = 500 if raw_limit is None or str(raw_limit).strip() == "" else raw_limit
    try:
        sessions = chat_store(h).list(q=search, limit=limit)
    except OSError as exc:
        h._json({"ok": False, "error": f"读不了会话目录：{exc}"}, 500)
        return
    h._json({"ok": True, "sessions": sessions})

def serve_sessions_rename(h):
    """POST /ai/sessions/rename：改标题（只重写第一行）。"""
    try:
        body = read_json_object(h)
        title = str(body.get("title") or "")
        if len(title) > SESSION_MAX_TITLE:
            raise ValueError(f"标题太长（最多 {SESSION_MAX_TITLE} 字符）")
        sess = chat_store(h).rename(str(body.get("sid") or ""), title)
    except ValueError as exc:
        h._json({"ok": False, "error": str(exc)}, 400)
        return
    except OSError as exc:
        h._json({"ok": False, "error": f"改名失败：{exc}"}, 500)
        return
    if sess is None:
        h._json({"ok": False, "error": "没有这个会话"}, 404)
        return
    h._json({"ok": True, "session": sess})

def serve_sessions_delete(h):
    """POST /ai/sessions/delete：删会话（unlink）。"""
    try:
        body = read_json_object(h)
        ok = chat_store(h).delete(str(body.get("sid") or ""))
    except ValueError as exc:
        h._json({"ok": False, "error": str(exc)}, 400)
        return
    except OSError as exc:
        h._json({"ok": False, "error": f"删除失败：{exc}"}, 500)
        return
    h._json({"ok": bool(ok)})

def serve_sessions_messages(h, q: dict):
    """GET /ai/sessions/messages?sid=：该会话全部消息。"""
    sid = (q.get("sid") or "").strip()
    if not sid:
        h._json({"ok": False, "error": "缺少 sid"}, 400)
        return
    try:
        msgs = chat_store(h).messages(sid)
    except ValueError as exc:
        h._json({"ok": False, "error": str(exc)}, 400)
        return
    except OSError as exc:
        h._json({"ok": False, "error": f"读不了会话：{exc}"}, 500)
        return
    h._json({"ok": True, "messages": msgs})

def serve_ai_figure(h, name: str):
    """只发图目录底下的 .svg（白名单 / 防穿越全在 figure_rel 里）。

    ★ 越权名字一律 404 —— 这里**绝不**自己去拼路径，只认 figure_rel 解析出来的那个文件。
    """
    p = figure_rel(h.share_dir, name)
    if p is None:
        h._send(page("没找到", "<h1>没有这张图</h1>"), 404)
        return
    try:
        data = p.read_bytes()
    except OSError:
        h._send(page("读不了", "<h1>读不了这张图</h1>"), 404)
        return
    # ★ 直接用浏览器导航到本路由时，SVG 会拿到**顶层上下文、且与控制台同源**。
    #   今天这些 SVG 都是 figures.py 生成的（文本过了 esc），但共享目录可写 ——
    #   nosniff + 关掉脚本/外链，让"将来某个生产者写了裸 SVG"没有立足点。
    h._send(data, 200, "image/svg+xml; charset=utf-8",
               {"X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'"})


