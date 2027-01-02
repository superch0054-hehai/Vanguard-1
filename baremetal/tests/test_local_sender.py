from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path

from test_core import make_xlsx

from local_sender.completion import DatasetNotReady, wait_until_ready
from local_sender.config import (
    AppConfig,
    DataSettings,
    ServerSettings,
    StateSettings,
)
from local_sender.manifest import build_manifest
from local_sender.scanner import scan_dataset_directory, scan_root
from local_sender.service import SenderService
from metal_importer.config import (
    AppConfig as ReceiverConfig,
    PathSettings,
    ServerSettings as ReceiverServerSettings,
    TDengineSettings,
    WorkerSettings,
)
from metal_importer.server import ImportHTTPServer


HEADER = [
    "Data_Sequence",
    "State",
    "Jump",
    "Cycle_Number",
    "Steps",
    "Current_(mA)",
    "Voltage_(V)",
    "Capacity_(Ah)",
    "Energy_(Wh)",
    "Relative_Time",
    "Absolute_Time",
]


def make_dataset(root: Path, group: str, directory: str, parts: int) -> Path:
    dataset_dir = root / group / directory
    dataset_dir.mkdir(parents=True)
    prefix = "Dongzhen_003"
    for part_no in range(1, parts + 1):
        name = (
            f"{prefix}_Detail.xlsx"
            if part_no == 1
            else f"{prefix}_Detail_{part_no:03d}.xlsx"
        )
        make_xlsx(
            dataset_dir / name,
            [
                HEADER,
                [
                    part_no,
                    "Suspending",
                    part_no,
                    1,
                    part_no,
                    0,
                    3.9,
                    0,
                    0,
                    "00:00:00.000",
                    "2021-01-01 00:00:00",
                ],
            ],
        )
    (dataset_dir / f"{prefix}_Cycle.xlsx").write_bytes(b"ignored")
    (dataset_dir / f"{prefix}_Statis.xlsx").write_bytes(b"ignored")
    (dataset_dir / f"~${prefix}_Detail.xlsx").write_bytes(b"temporary")
    return dataset_dir


def marker(dataset_dir: Path, prefix: str, parts: int) -> None:
    names = [
        f"{prefix}_Detail.xlsx" if part == 1 else f"{prefix}_Detail_{part:03d}.xlsx"
        for part in range(1, parts + 1)
    ]
    (dataset_dir / "_READY.json").write_text(
        json.dumps({"expected_part_count": parts, "files": names}),
        encoding="utf-8",
    )


class LocalSenderTests(unittest.TestCase):
    def test_scanner_uses_actual_part_count_and_ignores_other_workbooks(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            dataset_dir = make_dataset(
                root, "Data_Original_1000mAh", "Dongzhen_Lyu_003", 3
            )
            candidate = scan_dataset_directory(
                "Data_Original_1000mAh", "Dongzhen_Lyu_003", dataset_dir
            )
            self.assertEqual(candidate.expected_part_count, 3)
            self.assertEqual(
                [item.path.name for item in candidate.files],
                [
                    "Dongzhen_003_Detail.xlsx",
                    "Dongzhen_003_Detail_002.xlsx",
                    "Dongzhen_003_Detail_003.xlsx",
                ],
            )
            manifest = build_manifest(candidate)
            self.assertEqual(manifest.expected_part_count, 3)
            self.assertEqual(manifest.dataset_id, "Data_Original_1000mAh/Dongzhen_Lyu_003")
            self.assertEqual(len(manifest.files), 3)

    def test_scan_reports_missing_part_numbers(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            dataset_dir = make_dataset(
                root, "Data_Original_1000mAh", "Dongzhen_Lyu_003", 2
            )
            (dataset_dir / "Dongzhen_003_Detail_002.xlsx").rename(
                dataset_dir / "Dongzhen_003_Detail_003.xlsx"
            )
            candidates, errors = scan_root(root, ["Data_Original_1000mAh"])
            self.assertEqual(candidates, [])
            self.assertEqual(len(errors), 1)
            self.assertIn("contiguous", errors[0]["error"])

    def test_ready_marker_detects_file_list_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            dataset_dir = make_dataset(
                root, "Data_Original_1000mAh", "Dongzhen_Lyu_003", 3
            )
            marker(dataset_dir, "Dongzhen_003", 2)
            candidate = scan_dataset_directory(
                "Data_Original_1000mAh", "Dongzhen_Lyu_003", dataset_dir
            )
            settings = DataSettings(
                root=root,
                source_groups=("Data_Original_1000mAh",),
                use_ready_marker=True,
                stability_checks=2,
                stability_interval_seconds=0,
                min_stable_seconds=0,
                verify_zip=True,
            )
            with self.assertRaises(DatasetNotReady):
                wait_until_ready(candidate, settings)

    def test_three_part_dataset_uploads_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            dataset_dir = make_dataset(
                root, "Data_Original_1000mAh", "Dongzhen_Lyu_003", 3
            )
            marker(dataset_dir, "Dongzhen_003", 3)
            receiver_state = root / "receiver-state"
            receiver_config = ReceiverConfig(
                server=ReceiverServerSettings(
                    "127.0.0.1",
                    0,
                    "",
                    "",
                    10 * 1024 * 1024,
                    ("Data_Original_1000mAh",),
                ),
                paths=PathSettings(
                    receiver_state,
                    receiver_state / "staging",
                    receiver_state / "archive",
                    receiver_state / "ledger.sqlite3",
                    receiver_state / "worker.lock",
                ),
                tdengine=TDengineSettings(
                    "ws://127.0.0.1:6041",
                    "cycle_data",
                    "detail_point_v1",
                    "root",
                    "unused",
                    5,
                    0,
                    100,
                    100,
                ),
                worker=WorkerSettings(1, 10),
                auth_token="t" * 40,
                log_level="ERROR",
            )
            server = ImportHTTPServer(
                ("127.0.0.1", 0), receiver_config, "t" * 40
            )
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                local_config = AppConfig(
                    data=DataSettings(
                        root=root,
                        source_groups=("Data_Original_1000mAh",),
                        use_ready_marker=True,
                        stability_checks=2,
                        stability_interval_seconds=0,
                        min_stable_seconds=0,
                        verify_zip=True,
                    ),
                    server=ServerSettings(
                        base_url=f"http://127.0.0.1:{server.server_address[1]}",
                        token="t" * 40,
                        verify_tls=True,
                        ca_cert="",
                        client_cert="",
                        client_key="",
                        timeout_seconds=5,
                        max_retries=2,
                        retry_base_seconds=0,
                        poll_interval_seconds=0.05,
                    ),
                    state=StateSettings(
                        db_path=root / "sender.sqlite3",
                        lock_path=root / "sender.lock",
                        scan_interval_seconds=1,
                    ),
                    log_level="ERROR",
                )
                service = SenderService(local_config)
                candidate = service.candidate_for(
                    "Data_Original_1000mAh", "Dongzhen_Lyu_003"
                )
                result = service.send_dataset(candidate, wait_import=False)
                self.assertEqual(result["expected_part_count"], 3)
                self.assertEqual(result["received_part_count"], 3)
                self.assertEqual(result["status"], "ready_for_import")
                self.assertEqual(
                    [part["part_no"] for part in result["parts"]], [1, 2, 3]
                )
                task = service.store.get_task(
                    "Data_Original_1000mAh/Dongzhen_Lyu_003"
                )
                self.assertIsNotNone(task)
                assert task is not None
                self.assertTrue(
                    all(part["status"] == "received" for part in task["parts"])
                )
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()

