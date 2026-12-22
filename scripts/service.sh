#!/usr/bin/env bash
# 采集服务的启停脚本
#
# ★ 设计原则：只动本目录（~/batterylab）里的东西。
#   不用 sudo、不装系统包、不写 systemd、不碰其他目录。
#   想彻底清理就 rm -rf 整个 ~/batterylab。
#
# 用法：
#   ./service.sh start     后台启动
#   ./service.sh stop      停止
#   ./service.sh status    看状态
#   ./service.sh log       跟着看日志（Ctrl+C 退出）
#   ./service.sh tail      看最后 40 行日志
#   ./service.sh web       打开网页控制台（本机浏览器）
#
# ★ 一次 start 会同时起两个东西：
#     ① 采集服务（collector.py）—— 从测试机取数
#     ② 网页控制台（console.py）—— 给人看的界面
#   所以「起来之后就不用再敲任何命令了」—— 打开浏览器就行。
#
# 可通过环境变量覆盖：
#   BTS_HOST=10.201.47.169 CHANNELS=27-188-10-1 ./service.sh start
#   CONSOLE_HOST=127.0.0.1 CONSOLE_PORT=8090 ./service.sh start

set -u

HERE="$(cd "$(dirname "$0")" && pwd)"
# 正常在 scripts/service.sh（ROOT=上一级）；测试会把脚本单独拷到临时目录，
# 那种情况 app/ 就在脚本旁边，也认。
if [ -d "$HERE/app" ]; then ROOT="$HERE"; else ROOT="$(cd "$HERE/.." && pwd)"; fi
APP="$ROOT/app"
RUNTIME="$ROOT/runtime"
CONFIG="$ROOT/config"
MODEL_OPS="$ROOT/model_ops"
PIDFILE="$RUNTIME/run/collector.pid"
LOGFILE="$RUNTIME/logs/collector.log"
DATADIR="$RUNTIME/data"

CONSOLE_PIDFILE="$RUNTIME/run/console.pid"
CONSOLE_LOG="$RUNTIME/logs/console.log"
CONSOLE_PORT="${CONSOLE_PORT:-8090}"
# 默认绑 0.0.0.0 —— 否则同网段的电脑打不开，这个界面就没用了。
# ⚠️ 它**没有登录**，同网段的人都能看（只读，不会操作设备）。
#    要收紧就 CONSOLE_HOST=127.0.0.1 ./service.sh restart
CONSOLE_HOST="${CONSOLE_HOST:-0.0.0.0}"

# ---- 可配置项 ----
HOST="${BTS_HOST:-10.201.47.169}"
# 只看本项目 8 路：1~4 是老化和倍率数据（1/2 长循环、3/4 倍率）、5~8 专属/控制通道
CHANNELS="${CHANNELS:-27-188-10-1,27-188-10-2,27-188-10-3,27-188-10-4,27-188-10-5,27-188-10-6,27-188-10-7,27-188-10-8}"
INTERVAL="${POLL_INTERVAL:-30}"

PY="${PY:-python3}"

# ---- 启动收敛（后台，best-effort）----
# 三条硬约束：① 后台跑，不阻塞 start；② 失败只写日志，不影响采集/控制台；
# ③ pidfile 防重，restart 时上一个收敛没跑完就跳过。
STARTUP_SYNC_PIDFILE="$RUNTIME/run/startup_sync.pid"
STARTUP_SYNC_LOG="$RUNTIME/logs/startup_sync.log"
STARTUP_SYNC_WAIT="${STARTUP_SYNC_WAIT:-60}"      # 等待/重试窗口（秒）
case "$STARTUP_SYNC_WAIT" in ''|*[!0-9]*) STARTUP_SYNC_WAIT=60 ;; esac

is_running() {
    [ -f "$PIDFILE" ] || return 1
    local pid
    pid="$(cat "$PIDFILE" 2>/dev/null)"
    [ -n "$pid" ] || return 1
    kill -0 "$pid" 2>/dev/null
}

console_running() {
    [ -f "$CONSOLE_PIDFILE" ] || return 1
    local pid
    pid="$(cat "$CONSOLE_PIDFILE" 2>/dev/null)"
    [ -n "$pid" ] || return 1
    kill -0 "$pid" 2>/dev/null
}

# ---- MCP 共享 token（可选鉴权）---------------------------------------------
# ★ 为什么必须在 start_console **之前**：token 文件在不在，决定 /mcp 接不接受
#   不带 X-Lab-Token 的请求。先确保文件就位，再让后台收敛（mcp_sync --apply）把
#   这个头同步到 QwenPaw；顺序反了会出现"先开放、后收紧"的一段窗口。
# ★ fail-closed：token 没准备好就不启动控制台（缺 mcp_auth.py 或 ensure 失败都
#   返回非零），否则 /mcp 会以错误的安全口径开放。诊断信息只说状态，不打印 token。
ensure_mcp_token() {
    if [ ! -f "$APP/mcp_auth.py" ]; then
        echo "  ❌ 缺少 mcp_auth.py：无法确保 MCP token，拒绝启动控制台（fail-closed）" >&2
        return 1
    fi
    # 在 $APP 下跑：`python -c` 的 sys.path[0] 是当前目录，import mcp_auth 才找得到。
    # 只打印"已启用/不可用"，**不打印 token 本身**。
    if ( cd "$APP" && "$PY" -c 'import mcp_auth; mcp_auth.ensure_token(); print("  " + mcp_auth.describe())' ); then
        return 0
    fi
    echo "  ❌ MCP token 没准备好：拒绝启动控制台（fail-closed）" >&2
    echo "        手工补：cd $APP && $PY mcp_auth.py --ensure" >&2
    return 1
}

# ---- 写操作 token（批次7：写接口认证）---------------------------------------
# ★ 与 mcp token 同一套 fail-closed 口径：必须在 start_console **之前**就位；
#   缺 write_auth.py 或 ensure 失败都非零退出，不启动控制台。
# ★ 独立 token（`.console_write_token`），不复用 `.mcp_token`；只打印状态，不打印 token。
ensure_write_token() {
    if [ ! -f "$APP/write_auth.py" ]; then
        echo "  ❌ 缺少 write_auth.py：无法确保写操作 token，拒绝启动控制台（fail-closed）" >&2
        return 1
    fi
    if ( cd "$APP" && "$PY" -c 'import write_auth; write_auth.ensure_token(); print("  " + write_auth.describe())' ); then
        return 0
    fi
    echo "  ❌ 写操作 token 没准备好：拒绝启动控制台（fail-closed）" >&2
    echo "        手工补：cd $APP && $PY write_auth.py --ensure" >&2
    return 1
}

start_console() {
    if console_running; then
        echo "网页控制台已经在跑了（PID $(cat "$CONSOLE_PIDFILE")）"
        return 0
    fi
    if [ ! -f "$APP/console.py" ]; then
        echo "（没有 console.py，跳过控制台）"
        return 0
    fi
    echo "启动网页控制台…"
    _scheme="http"
    if [ -s "${CONSOLE_TLS_CERT:-$CONFIG/console.crt}" ] && [ -s "${CONSOLE_TLS_KEY:-$CONFIG/console.key}" ]; then _scheme="https"; fi
    echo "  访问地址  : $_scheme://$(hostname -I 2>/dev/null | awk '{print $1}'):$CONSOLE_PORT"
    cd "$ROOT"
    # ★ 2026-10-09 修：默认原来是 $ROOT/../batterylab-data = /home/admin/batterylab-data，
    #   那是**另一个 9/29 之后就没动过的旧目录**；真正的共享目录是
    #   /home/admin/jerry/batterylab-data。控制台指错地方 → "刷新共享数据"一直在往
    #   旧目录写、生成报告也找不到入口脚本（当天实测抓到）。
    CERT="${CONSOLE_TLS_CERT:-$CONFIG/console.crt}"
    KEY="${CONSOLE_TLS_KEY:-$CONFIG/console.key}"
    export ASR_DEBUG_DIR="${ASR_DEBUG_DIR:-$RUNTIME/logs/asr_debug}"
    # 8091 明文口始终开：它是 QwenPaw / MCP 的固定注册地址。
    # 有证书时 8090=HTTPS（语音需要安全上下文）、8091=HTTP；无证书时两个都是 HTTP。
    TLS_ARGS=(--http-port "${CONSOLE_HTTP_PORT:-8091}")
    if [ -s "$CERT" ] && [ -s "$KEY" ]; then
        TLS_ARGS=(--tls-cert "$CERT" --tls-key "$KEY" --http-port "${CONSOLE_HTTP_PORT:-8091}")
    fi
    setsid nohup "$PY" "$APP/console.py" \
        --data-dir "$DATADIR" \
        --host "$CONSOLE_HOST" \
        --port "$CONSOLE_PORT" \
        "${TLS_ARGS[@]}" \
        --share-dir "${SHARE_DIR:-/home/admin/jerry/batterylab-data}" \
        > "$CONSOLE_LOG" 2>&1 < /dev/null &
    echo $! > "$CONSOLE_PIDFILE"
    sleep 3
    if console_running; then
        echo "  ✅ 控制台已启动，PID $(cat "$CONSOLE_PIDFILE")"
    else
        echo "  ⚠️ 控制台没起来，看日志：$CONSOLE_LOG"
        tail -n 10 "$CONSOLE_LOG" 2>/dev/null | sed 's/^/     /'
        rm -f "$CONSOLE_PIDFILE"
    fi
}

# ---- 启动收敛：QwenPaw 的运行时配置（工具注册 + 模型参数）--------------------
# 已经在跑就别再起一个（restart 时上一个可能还没跑完：mcp_sync 最多重试 60 秒，
# 模型参数同步再等 60 秒，合计约 2 分钟）。
startup_sync_running() {
    [ -f "$STARTUP_SYNC_PIDFILE" ] || return 1
    local pid
    pid="$(cat "$STARTUP_SYNC_PIDFILE" 2>/dev/null)"
    [ -n "$pid" ] || return 1
    kill -0 "$pid" 2>/dev/null
}

# 真正的收敛动作。★ 它跑在**另一个 service.sh 进程**里（_startup_sync 分支），
# 所以这里的任何失败都只写日志：采集与控制台已经起来了，绝不能被它拖累。
startup_sync_body() {
    cd "$ROOT" 2>/dev/null || true
    echo "── $(date '+%F %T') 启动收敛开始（mcp_sync → 模型参数同步）──"

    # ① 工具注册/白名单/策略：QwenPaw 可能比我们起得晚，重试到 STARTUP_SYNC_WAIT 秒
    local tries=0 waited=0
    while :; do
        tries=$((tries + 1))
        if "$PY" "$APP/mcp_sync.py" --apply; then
            echo "[$(date '+%F %T')] ✅ mcp_sync --apply 第 ${tries} 次成功"
            break
        fi
        if [ "$waited" -ge "$STARTUP_SYNC_WAIT" ]; then
            echo "[$(date '+%F %T')] ⚠️ mcp_sync --apply 在 ${waited}s 内没成功（试了 ${tries} 次）"
            echo "        影响：Agent 可能看不到我们的工具；不影响采集/控制台。"
            echo "        手工补：cd $APP && $PY mcp_sync.py --apply"
            break
        fi
        sleep 2
        waited=$((waited + 2))
    done

    # ② 模型级 generate_kwargs（思考参数 + max_tokens 熔断）
    if [ -f "$MODEL_OPS/模型参数同步.py" ]; then
        local rc=0
        "$PY" "$MODEL_OPS/模型参数同步.py" --apply \
            --wait-seconds "$STARTUP_SYNC_WAIT" || rc=$?
        if [ "$rc" = "0" ]; then
            echo "[$(date '+%F %T')] ✅ 模型参数同步：回读一致（思考参数 + max_tokens 熔断在位）"
        else
            echo "[$(date '+%F %T')] ⚠️ 模型参数同步 rc=$rc（上面有逐项漂移/错误）"
            echo "        影响：对话可能退化或占满模型执行槽、报告 AI 段可能变慢；不影响采集。"
            echo "        手工补：$PY $MODEL_OPS/模型参数同步.py --apply"
        fi
    else
        echo "[$(date '+%F %T')] （没有 $MODEL_OPS/模型参数同步.py，跳过模型参数收敛）"
    fi

    echo "── $(date '+%F %T') 启动收敛结束 ──"
    # 只删"自己的" pidfile：期间别人重写过就别动
    if [ -f "$STARTUP_SYNC_PIDFILE" ] \
        && [ "$(cat "$STARTUP_SYNC_PIDFILE" 2>/dev/null)" = "$$" ]; then
        rm -f "$STARTUP_SYNC_PIDFILE"
    fi
}

start_agent_config_sync() {
    # 两个收敛脚本都不在（例如只部署了 service.sh、或在临时目录里跑自检）→ 不启动，
    # 免得白白留一个后台进程。盒子上两个都在。
    if [ ! -f "$APP/mcp_sync.py" ] && [ ! -f "$MODEL_OPS/模型参数同步.py" ]; then
        echo "（没有 mcp_sync.py / 模型参数同步.py，跳过启动收敛）"
        return 0
    fi
    if startup_sync_running; then
        echo "（启动收敛已经在跑，PID $(cat "$STARTUP_SYNC_PIDFILE")，跳过）"
        return 0
    fi
    mkdir -p "$RUNTIME/logs"
    # 日志别无限长：超过 256KB 轮转一份（只留上一份）
    if [ -f "$STARTUP_SYNC_LOG" ]; then
        local sz
        sz=$(wc -c < "$STARTUP_SYNC_LOG" 2>/dev/null | tr -dc '0-9')
        if [ -n "$sz" ] && [ "$sz" -gt 262144 ]; then
            mv -f "$STARTUP_SYNC_LOG" "$STARTUP_SYNC_LOG.1"
        fi
    fi
    echo "启动收敛（后台）：工具注册 + 模型参数（日志 $STARTUP_SYNC_LOG）"
    # ★ setsid + nohup + 重定向 + & ：完全脱离终端，**不阻塞 start**。
    #   用 `service.sh _startup_sync` 重新进来 —— 循环就留在本文件里（不必塞一段
    #   bash -c 字符串，省掉引号转义那类只在运行时才炸的坑）。
    PY="$PY" STARTUP_SYNC_WAIT="$STARTUP_SYNC_WAIT" setsid nohup bash "$ROOT/scripts/service.sh" _startup_sync >> "$STARTUP_SYNC_LOG" 2>&1 < /dev/null &
    local pid=$!
    echo "$pid" > "$STARTUP_SYNC_PIDFILE"
    if kill -0 "$pid" 2>/dev/null; then
        echo "  ✅ 已在后台开始，PID $pid"
    else
        echo "  ⚠️ 启动收敛没起来 —— 看 $STARTUP_SYNC_LOG"
        tail -n 10 "$STARTUP_SYNC_LOG" 2>/dev/null | sed 's/^/     /'
        rm -f "$STARTUP_SYNC_PIDFILE"
    fi
}

stop_console() {
    if ! console_running; then
        rm -f "$CONSOLE_PIDFILE"
        return 0
    fi
    local pid
    pid="$(cat "$CONSOLE_PIDFILE")"
    echo "停止控制台 PID $pid …"
    kill "$pid" 2>/dev/null
    for _ in $(seq 1 8); do
        kill -0 "$pid" 2>/dev/null || break
        sleep 1
    done
    kill -9 "$pid" 2>/dev/null
    rm -f "$CONSOLE_PIDFILE"
}

restart_console() {
    # 只重载网页控制台进程（页面样式/模板改动用），绝不碰采集服务
    if ! ensure_mcp_token; then
        echo "❌ MCP token 未就绪，不重启控制台（fail-closed）" >&2
        return 1
    fi
    if ! ensure_write_token; then
        echo "❌ 写操作 token 未就绪，不重启控制台（fail-closed）" >&2
        return 1
    fi
    stop_console
    start_console
    if console_running; then
        return 0
    fi
    echo "❌ 控制台重启失败，看日志：$CONSOLE_LOG" >&2
    return 1
}

start() {
    mkdir -p "$RUNTIME/logs" "$DATADIR"

    # ⚠️ 这里**不能**因为采集器在跑就整个 return —— 否则控制台永远起不来。
    #    采集器是常驻的（演示当天它一直在跑），而控制台会被人关掉/盒子重启后消失，
    #    于是"双击桌面图标"这条最容易走的路会静默失败：什么都不报，网页就是打不开。
    if is_running; then
        echo "采集服务已经在跑了（PID $(cat "$PIDFILE")），不动它"
    else
        echo "启动采集服务…"
        echo "  测试机    : $HOST:502"
        echo "  盯的通道  : $CHANNELS"
        echo "  轮询间隔  : ${INTERVAL}s"
        echo "  数据目录  : $DATADIR"
        echo "  日志      : $LOGFILE"

        # setsid + nohup：完全脱离终端，SSH 断开也不受影响
        cd "$ROOT"
        setsid nohup "$PY" "$APP/collector.py" \
            --host "$HOST" \
            --channels "$CHANNELS" \
            --data-dir "$DATADIR" \
            --interval "$INTERVAL" \
            --backfill \
            > "$LOGFILE" 2>&1 < /dev/null &
        echo $! > "$PIDFILE"

        sleep 4
        if is_running; then
            echo "✅ 采集服务已启动，PID $(cat "$PIDFILE")"
            echo
            echo "--- 启动日志 ---"
            tail -n 15 "$LOGFILE"
        else
            echo "❌ 采集服务启动失败，日志如下："
            tail -n 25 "$LOGFILE"
            rm -f "$PIDFILE"
            return 1
        fi
    fi
    echo
    # ★ 先有 token 文件，再起控制台（/mcp 的鉴权口径由它决定；顺序说明见上面的函数）
    if ! ensure_mcp_token; then
        echo "❌ MCP token 未就绪，不启动控制台（fail-closed）" >&2
        return 1
    fi
    # ★ 写操作 token：同样先就位再起控制台（所有写接口 fail-closed 的依据）
    if ! ensure_write_token; then
        echo "❌ 写操作 token 未就绪，不启动控制台（fail-closed）" >&2
        return 1
    fi
    if start_console; then
        # ★ start_console 之后才收敛：控制台要先能开（它是人看数据的入口），
        #   收敛是锦上添花，而且它在后台，不会拖慢这一句之后的所有输出。
        start_agent_config_sync
    fi
}

stop() {
    # 同理不能提前 return：采集器可能已经没了，但控制台还活着。
    # 那样 stop 会"成功"却留下一个孤儿进程继续占着端口。
    if ! is_running; then
        echo "采集服务没有在跑"
        rm -f "$PIDFILE"
    else
        local pid
        pid="$(cat "$PIDFILE")"
        echo "停止采集服务 PID $pid …"
        kill "$pid" 2>/dev/null
        for _ in $(seq 1 10); do
            kill -0 "$pid" 2>/dev/null || break
            sleep 1
        done
        if kill -0 "$pid" 2>/dev/null; then
            echo "还没退出，强制杀"
            kill -9 "$pid" 2>/dev/null
        fi
        rm -f "$PIDFILE"
    fi
    stop_console
    echo "✅ 已停止（采集 + 控制台）"
}

status() {
    if is_running; then
        local pid
        pid="$(cat "$PIDFILE")"
        echo "✅ 运行中，PID $pid"
        echo
        echo "--- 进程信息 ---"
        ps -o pid,etime,rss,cmd -p "$pid" 2>/dev/null | sed 's/^/  /'
        echo
        echo "--- 心跳（$DATADIR/status.json）---"
        if [ -f "$DATADIR/status.json" ]; then
            cat "$DATADIR/status.json" | sed 's/^/  /'
        else
            echo "  （还没有心跳文件）"
        fi
        echo
        echo "--- 已采数据集 ---"
        if [ -f "$DATADIR/manifest.jsonl" ]; then
            local n
            n="$(wc -l < "$DATADIR/manifest.jsonl")"
            echo "  共 $n 份"
            tail -n 3 "$DATADIR/manifest.jsonl" \
                | "$PY" -c 'import sys,json
for line in sys.stdin:
    line=line.strip()
    if not line: continue
    r=json.loads(line)
    print(f"    {r[\"channel\"]}  测试{r[\"testid\"]}  条码 {r[\"barcode\"] or \"（空）\"}  "
          f"{r[\"detail_count\"]} 条  {r[\"collected_at\"]}")' 2>/dev/null
        else
            echo "  （还没有采集记录）"
        fi
    else
        echo "❌ 采集服务没有在跑"
        [ -f "$PIDFILE" ] && echo "   （PID 文件还在，可能是异常退出）"
    fi
    echo
    echo "--- 网页控制台 ---"
    if console_running; then
        echo "✅ 运行中，PID $(cat "$CONSOLE_PIDFILE")"
        echo "   本机    http://127.0.0.1:$CONSOLE_PORT"
        echo "   同网段  http://$(hostname -I 2>/dev/null | awk '{print $1}'):$CONSOLE_PORT"
    else
        echo "❌ 没有在跑"
    fi
}

web() {
    local url="http://127.0.0.1:$CONSOLE_PORT"
    if ! console_running; then
        echo "控制台没在跑，先 ./service.sh start"
        return 1
    fi
    if command -v xdg-open >/dev/null 2>&1; then
        xdg-open "$url" >/dev/null 2>&1 &
        echo "已在浏览器打开 $url"
    else
        echo "没有 xdg-open。请手动打开：$url"
    fi
}

case "${1:-}" in
    start)  start ;;
    stop)   stop ;;
    restart) stop; sleep 2; start ;;
    restart-console) restart_console ;;
    status) status ;;
    log)    tail -f "$LOGFILE" ;;
    tail)   tail -n 40 "$LOGFILE" ;;
    web)    web ;;
    # ★ 内部命令（别手敲）：start 在后台用 `service.sh _startup_sync` 重新进来跑收敛，
    #   这样循环逻辑留在本文件里，pidfile 记的就是这个进程自己的 pid。
    _startup_sync) startup_sync_body ;;
    *)
        echo "用法：$0 {start|stop|restart|restart-console|status|log|tail|web}"
        echo
        echo "只动本目录（$ROOT），不用 sudo、不碰系统"
        exit 2
        ;;
esac
