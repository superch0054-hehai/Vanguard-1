from __future__ import annotations

from collector_base import (
    CONN_DEGRADED, CONN_READY, CONN_RECONNECTING, CONN_STATES, log,
)


class ConnectionStateMixin:
    @staticmethod
    def _why_brief(text: str, limit: int = 80) -> str:
        """状态原因只留一句话：折掉换行、超长截断。

        状态日志会被反复读，也可能被贴进工单；协议帧里可能带几百字节原始报文，
        不许整段塞进来（本项目本来也不打印任何凭证）。
        """
        one = " ".join(str(text).split())
        return one if len(one) <= limit else one[:limit - 1] + "…"

    def _set_state(self, new: str, why: str) -> bool:
        """切连接状态，**只在真的变化时**打一行日志。返回是否发生了转换。

        稳态不打印是刻意的：轮询 30 秒一次、快照 10 秒一次，每轮都打一句会把日志
        淹掉，反而看不出“哪一刻开始不对劲”。
        """
        if new not in CONN_STATES:
            raise ValueError(f"未知连接状态：{new!r}")
        if new == self.conn_state:
            return False
        old = self.conn_state
        self.conn_state = new
        log(f"[连接状态] {old} -> {new}（{self._why_brief(why)}）")
        return True

    def _mark_healthy(self, kind: str) -> None:
        """这一路证据（poll / live）本轮正常：清掉它的连续异常计数。

        DEGRADED 只有在**两本账都清零**时才回 READY：只清一本的话，30 秒一次的
        健康轮询会周期性把 10 秒一次的故障刷成“正常”，日志上就再也看不出
        “其实一直没好”。
        """
        if kind == "poll":
            self._poll_anomalies = 0
        elif kind == "live":
            self._live_anomalies = 0
        else:
            raise ValueError(f"未知的异常来源：{kind!r}")
        if (self.conn_state == CONN_DEGRADED
                and not (self._poll_anomalies or self._live_anomalies)):
            self._set_state(CONN_READY, "设备回答恢复正常")

    def _note_anomaly(self, kind: str, why: str) -> bool:
        """记一轮“设备没有正常回答”，到阈值就主动断开。返回是否已断开。

        ★ 计数单位是**轮**，不是“每条失败的命令”：同一轮里 8 路全空也只算一次。
          否则一次半死连接会在同一轮里瞬间凑够阈值，把“两轮确认”变成“立刻断开”。
        """
        if kind == "poll":
            self._poll_anomalies += 1
            count = self._poll_anomalies
        elif kind == "live":
            self._live_anomalies += 1
            count = self._live_anomalies
        else:
            raise ValueError(f"未知的异常来源：{kind!r}")
        brief = self._why_brief(why)
        self._set_state(CONN_DEGRADED, f"{brief}（连续第 {count} 轮）")
        if count >= self.ANOMALY_LIMIT:
            self._reconnect(f"连续 {count} 轮异常：{brief}")
            return True
        return False

    def _degrade(self, why: str) -> None:
        """标 DEGRADED，但**不计入**断开重连的连续轮数。

        用在“某一条命令 / 某一个通道出错、本轮其余部分仍然正常”的地方
        （例如每日增量里某个通道 inquiredf 报错）：状态要如实变差，
        但不能因为一次局部失败就把大家共用的那条连接拆掉 —— 那会改业务结果。
        """
        self._set_state(CONN_DEGRADED, why)

    def _reconnect(self, why: str) -> None:
        """主动断开，交给主循环下一轮 `connect()`。

        只关传输层，**不动桶 / 水位 / 锁**：恢复连接不该让已经落盘的数据有任何变化
        （下一轮增量按水位续拉，不会重复）。
        """
        changed = self._set_state(CONN_RECONNECTING, why)
        if changed:
            log(f"主动断开连接，准备重连：{self._why_brief(why)}", "WARN")
        self.disconnect()
        # 新连接从零开始数：不清零的话，重连后的第一轮异常会立刻二次断开。
        self._poll_anomalies = 0
        self._live_anomalies = 0
