"""既有新威 CSV 桶的只读入口；不建立 BTS 连接、不改 CSV。"""
from __future__ import annotations

import data_contract
from adapters.mapping import MappingAdapter


class NewareCSVAdapter(MappingAdapter):
    adapter_id = "neware_csv"
    adapter_version = "1.0"

    def identity(self) -> dict:
        if not self.root.name.startswith("testid=") or not self.root.parent.name.startswith("channel="):
            return {}
        channel = self.root.parent.name.removeprefix("channel=")
        testid = self.root.name.removeprefix("testid=")
        parts = channel.split("-")
        rec = {"channel": channel, "testid": testid}
        if len(parts) == 4:
            rec.update(devtype=parts[0], devid=parts[1])
        dataset_id = data_contract.dataset_id_for_record(rec)
        return {"dataset_id": dataset_id, "instrument_id": data_contract.instrument_for_channel(
                    channel, devtype=rec.get("devtype"), devid=rec.get("devid")),
                "channel": channel, "testid": testid}
