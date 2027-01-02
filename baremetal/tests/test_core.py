from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import threading
import types
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

from metal_importer.config import (
    AppConfig,
    PathSettings,
    ServerSettings,
    TDengineSettings,
    WorkerSettings,
)
from metal_importer.engine import (
    SecondOrdinalCounter,
    import_dataset,
    preflight_dataset,
)
from metal_importer.ledger import Ledger, LedgerConflict
from metal_importer.manifest import (
    expected_detail_filename,
    subtable_name,
    validate_manifest,
)
from metal_importer.server import ImportHTTPServer
from metal_importer.tdengine import (
    InsertRow,
    TDengineClient,
    TDengineError,
    build_insert_sql,
    sql_string,
    tdengine_timestamp_ms,
)
from metal_importer.workbook import (
    EXPECTED_HEADER,
    EXPECTED_HEADER_V2,
    iter_detail_rows,
    parse_absolute_time_utc8,
)


def _col(index: int) -> str:
    value = ""
    while index:
        index, remainder = divmod(index - 1, 26)
        value = chr(65 + remainder) + value
    return value


def _cell(value: object, row: int, column: int) -> str:
    reference = f"{_col(column)}{row}"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return f'<c r="{reference}"><v>{value}</v></c>'
    text = str(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return f'<c r="{reference}" t="inlineStr"><is><t>{text}</t></is></c>'


def make_xlsx(path: Path, rows: list[list[object]], sheet_name: str = "Detail_001") -> None:
    workbook = (
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="'
        + sheet_name
        + '" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    rels = (
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        'Target="worksheets/sheet1.xml"/></Relationships>'
    )
    row_xml = []
    for row_no, row in enumerate(rows, 1):
        cells = "".join(_cell(value, row_no, col_no) for col_no, value in enumerate(row, 1))
        row_xml.append(f'<row r="{row_no}">{cells}</row>')
    sheet = (
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        "<sheetData>" + "".join(row_xml) + "</sheetData></worksheet>"
    )
    with ZipFile(path, "w", ZIP_DEFLATED) as archive:
        archive.writestr("xl/workbook.xml", workbook)
        archive.writestr("xl/_rels/workbook.xml.rels", rels)
        archive.writestr("xl/worksheets/sheet1.xml", sheet)


def file_record(part_no: int, filename: str, path: Path) -> dict[str, object]:
    raw = path.read_bytes()
    return {
        "part_no": part_no,
        "filename": filename,
        "file_size": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "stored_path": str(path),
    }


class FakeWriter:
    def __init__(self) -> None:
        self.rows: list[InsertRow] = []

    def insert_rows(self, _table: str, rows: list[InsertRow]) -> None:
        self.rows.extend(rows)


class CoreTests(unittest.TestCase):
    def test_subtable_name_uses_full_dataset_id(self) -> None:
        self.assertEqual(
            subtable_name("Data_Original_1000mAh/Dongzhen_Lyu_001"),
            "detail_e5a24912d5154fe7ce7005d3",
        )
        self.assertEqual(
            expected_detail_filename("Dongzhen_001", 1),
            "Dongzhen_001_Detail.xlsx",
        )
        self.assertEqual(
            expected_detail_filename("Dongzhen_001", 16),
            "Dongzhen_001_Detail_016.xlsx",
        )

    def test_manifest_rejects_filename_mismatch(self) -> None:
        payload = {
            "dataset_id": "Data_Original_1000mAh/Dongzhen_Lyu_001",
            "source_group": "Data_Original_1000mAh",
            "dataset_directory": "Dongzhen_Lyu_001",
            "source_file_prefix": "Dongzhen_001",
            "importer_schema_version": "1.0",
            "expected_part_count": 1,
            "files": [
                {
                    "part_no": 1,
                    "filename": "Dongzhen_001_Cycle.xlsx",
                    "file_size": 100,
                    "mtime_utc8": "2026-12-25T00:00:00+08:00",
                    "sha256": "a" * 64,
                }
            ],
        }
        with self.assertRaises(ValueError):
            validate_manifest(payload, ["Data_Original_1000mAh"], 1000)

    def test_preflight_and_import_timestamps_and_qc(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            p1 = directory / "Dongzhen_001_Detail.xlsx"
            p2 = directory / "Dongzhen_001_Detail_002.xlsx"
            base = [
                1,
                "Suspending",
                1,
                1,
                1,
                0,
                3.9,
                0,
                0,
                "00:00:00.000",
                "2021-01-01 00:00:00",
            ]
            row1 = base
            row2 = [2, "Suspending", 1, 1, 1, 0, 3.9, 0, 0, "00:00:01.000", "2021-01-01 00:00:01"]
            duplicate = list(row2)
            forward = [3, "Suspending", 1, 1, 1, 0, 3.9, 0, 0, "00:00:05.000", "2021-01-01 00:00:05"]
            rollback = [4, "Suspending", 1, 1, 1, 0, 3.9, 0, 0, "00:00:04.000", "2021-01-01 00:00:04"]
            next_step = [5, "Suspending", 1, 1, 2, 0, 3.9, 0, 0, "00:00:00.000", "2021-01-01 00:00:02"]
            cross_volume = [6, "Suspending", 1, 2, 3, 0, 3.9, 0, 0, "00:00:00.000", "2021-01-01 00:00:01"]
            make_xlsx(p1, [list(EXPECTED_HEADER), row1, row2, duplicate, forward, rollback, next_step])
            make_xlsx(p2, [list(EXPECTED_HEADER), cross_volume])
            parts = [
                file_record(1, p1.name, p1),
                file_record(2, p2.name, p2),
            ]
            stats, counter = preflight_dataset(parts, max_time_span_days=10)
            self.assertEqual(stats.total_rows, 7)
            self.assertEqual(stats.unique_source_seq_count, 6)
            self.assertEqual(stats.duplicate_row_count, 1)
            self.assertEqual(stats.qc_counts, {0: 4, 4: 1, 1: 1, 2: 1})
            self.assertEqual(stats.seq_min, 1)
            self.assertEqual(stats.seq_max, 6)

            writer = FakeWriter()
            imported = import_dataset(
                parts,
                stats,
                counter,
                writer,
                "cycle_data.detail_test",
                batch_size=3,
            )
            self.assertEqual(len(writer.rows), 7)
            self.assertEqual(writer.rows[2].qc_flags, 4)
            self.assertEqual(writer.rows[3].qc_flags, 1)
            self.assertEqual(writer.rows[4].qc_flags, 2)
            self.assertEqual(writer.rows[2].ts_ms - writer.rows[1].ts_ms, 1)
            first_second = parse_absolute_time_utc8("2021-01-01 00:00:01", 1)
            self.assertEqual(writer.rows[-1].ts_ms, first_second * 1000 + 2)
            self.assertEqual(sum(item.data_rows for item in imported), 7)

    def test_second_supported_detail_header_dialect(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "Dongzhen_002_Detail.xlsx"
            make_xlsx(
                path,
                [
                    list(EXPECTED_HEADER_V2),
                    [
                        1,
                        "Suspending",
                        1,
                        1,
                        1,
                        0,
                        3.953,
                        0,
                        0,
                        "0:00:00.000",
                        "2021-06-19 11:54:29",
                    ],
                ],
                sheet_name="Detail",
            )
            rows = list(iter_detail_rows(path))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0][0], 2)
            self.assertEqual(rows[0][1][0], "1")
            self.assertEqual(rows[0][1][9], "0:00:00.000")

    def test_second_counter_rejects_more_than_1000(self) -> None:
        counter = SecondOrdinalCounter(10)
        for _ in range(1000):
            counter.observe(100)
        with self.assertRaises(ValueError):
            counter.observe(100)

    def test_sql_escaping_and_batch(self) -> None:
        self.assertEqual(
            tdengine_timestamp_ms("2021-04-30 20:48:30 CST"),
            1619786910000,
        )
        self.assertEqual(
            tdengine_timestamp_ms("2021-05-02 15:14:44.001 CST"),
            tdengine_timestamp_ms("2021-05-02 15:14:44.001"),
        )
        self.assertEqual(sql_string("a'b\\c\n"), "'a\\'b\\\\c\\n'")
        row = InsertRow(
            1,
            1,
            1,
            1,
            1,
            "A'B",
            0,
            0.0,
            3.5,
            0.0,
            0.0,
            0,
        )
        sql = build_insert_sql("cycle_data.t", [row])
        self.assertIn("INSERT INTO cycle_data.t VALUES (1,1,1,1,1,'A\\'B'", sql)

    def test_tdengine_client_uses_official_websocket_connector(self) -> None:
        captured: dict[str, object] = {}

        class FakeResult:
            def __iter__(self):
                return iter([(1, "ready"), (2, "ready")])

        class FakeConnection:
            def __init__(self) -> None:
                self.executed: list[str] = []
                self.queries: list[str] = []
                self.closed = False

            def execute(self, sql: str) -> int:
                self.executed.append(sql)
                return 1

            def query(self, sql: str) -> FakeResult:
                self.queries.append(sql)
                return FakeResult()

            def close(self) -> None:
                self.closed = True

        fake_connection = FakeConnection()

        def fake_connect(dsn: str) -> FakeConnection:
            captured["dsn"] = dsn
            return fake_connection

        fake_module = types.ModuleType("taosws")
        fake_module.connect = fake_connect
        settings = TDengineSettings(
            "ws://127.0.0.1:6041",
            "cycle_data",
            "detail_point_v1",
            "root",
            "p@ss:/?",
            2,
            3,
            30,
            10,
        )
        row = InsertRow(1, 2, 3, 4, 5, "Suspending", 6, 7.0, 8.0, 9.0, 10.0, 0)
        with patch.dict(sys.modules, {"taosws": fake_module}):
            client = TDengineClient(settings)
            client.insert_rows("cycle_data.detail_test", [row])
            rows = client.query("SELECT 1")
            with self.assertRaises(TDengineError):
                client.insert_rows(
                    "cycle_data.detail_test",
                    [row] * 11,
                )
            client.close()

        dsn = str(captured["dsn"])
        self.assertTrue(dsn.startswith("ws://root:p%40ss%3A%2F%3F@127.0.0.1:6041/cycle_data?"))
        self.assertIn("timezone=Asia%2FShanghai", dsn)
        self.assertEqual(rows, [[1, "ready"], [2, "ready"]])
        self.assertEqual(len(fake_connection.executed), 1)
        self.assertIn("INSERT INTO cycle_data.detail_test VALUES", fake_connection.executed[0])
        self.assertEqual(fake_connection.queries, ["SELECT 1"])
        self.assertTrue(fake_connection.closed)

    def test_ledger_is_idempotent_and_detects_changed_manifest(self) -> None:
        payload = {
            "dataset_id": "Data_Original_1000mAh/Dongzhen_Lyu_001",
            "source_group": "Data_Original_1000mAh",
            "dataset_directory": "Dongzhen_Lyu_001",
            "source_file_prefix": "Dongzhen_001",
            "importer_schema_version": "1.0",
            "expected_part_count": 1,
            "files": [
                {
                    "part_no": 1,
                    "filename": "Dongzhen_001_Detail.xlsx",
                    "file_size": 100,
                    "mtime_utc8": "2026-12-25T00:00:00+08:00",
                    "sha256": "a" * 64,
                }
            ],
        }
        manifest = validate_manifest(payload, ["Data_Original_1000mAh"], 1000)
        with tempfile.TemporaryDirectory() as temp:
            ledger = Ledger(Path(temp) / "ledger.sqlite3")
            first, created = ledger.create_or_get_dataset(manifest)
            self.assertTrue(created)
            second, created_again = ledger.create_or_get_dataset(manifest)
            self.assertFalse(created_again)
            self.assertEqual(first["dataset"]["upload_id"], second["dataset"]["upload_id"])

            changed = dict(payload)
            changed["files"] = [dict(payload["files"][0], sha256="b" * 64)]
            changed_manifest = validate_manifest(
                changed, ["Data_Original_1000mAh"], 1000
            )
            with self.assertRaises(LedgerConflict):
                ledger.create_or_get_dataset(changed_manifest)

    def test_receiver_accepts_manifest_and_idempotent_upload(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "Dongzhen_001_Detail.xlsx"
            make_xlsx(
                source,
                [
                    list(EXPECTED_HEADER),
                    [
                        1,
                        "Suspending",
                        1,
                        1,
                        1,
                        0,
                        3.9,
                        0,
                        0,
                        "00:00:00.000",
                        "2021-01-01 00:00:00",
                    ],
                ],
            )
            state = root / "state"
            config = AppConfig(
                server=ServerSettings(
                    "127.0.0.1",
                    0,
                    "",
                    "",
                    10 * 1024 * 1024,
                    ("Data_Original_1000mAh",),
                ),
                paths=PathSettings(
                    state,
                    state / "staging",
                    state / "archive",
                    state / "ledger.sqlite3",
                    state / "worker.lock",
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
                auth_token="test-token",
                log_level="ERROR",
            )
            server = ImportHTTPServer(("127.0.0.1", 0), config, "test-token")
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{server.server_address[1]}"
            raw = source.read_bytes()
            digest = hashlib.sha256(raw).hexdigest()
            payload = {
                "dataset_id": "Data_Original_1000mAh/Dongzhen_Lyu_001",
                "source_group": "Data_Original_1000mAh",
                "dataset_directory": "Dongzhen_Lyu_001",
                "source_file_prefix": "Dongzhen_001",
                "importer_schema_version": "1.0",
                "expected_part_count": 1,
                "files": [
                    {
                        "part_no": 1,
                        "filename": source.name,
                        "file_size": len(raw),
                        "mtime_utc8": "2026-12-25T00:00:00+08:00",
                        "sha256": digest,
                    }
                ],
            }
            try:
                request = urllib.request.Request(
                    base + "/api/v1/import-datasets",
                    data=json.dumps(payload).encode("utf-8"),
                    method="POST",
                    headers={
                        "Authorization": "Bearer test-token",
                        "Content-Type": "application/json",
                    },
                )
                with urllib.request.urlopen(request, timeout=5) as response:
                    self.assertEqual(response.status, 201)
                    created = json.loads(response.read())
                upload_id = created["upload_id"]
                part_url = (
                    base
                    + f"/api/v1/import-datasets/{upload_id}/parts/1"
                )
                headers = {
                    "Authorization": "Bearer test-token",
                    "X-File-SHA256": digest,
                    "X-File-Size": str(len(raw)),
                    "X-Idempotency-Key": "test:1:" + digest,
                    "Content-Type": "application/octet-stream",
                }
                upload = urllib.request.Request(
                    part_url, data=raw, method="PUT", headers=headers
                )
                with urllib.request.urlopen(upload, timeout=5) as response:
                    self.assertEqual(response.status, 201)
                upload_again = urllib.request.Request(
                    part_url, data=raw, method="PUT", headers=headers
                )
                with urllib.request.urlopen(upload_again, timeout=5) as response:
                    self.assertEqual(response.status, 200)
                status_request = urllib.request.Request(
                    base + f"/api/v1/import-datasets/{upload_id}",
                    headers={"Authorization": "Bearer test-token"},
                )
                with urllib.request.urlopen(status_request, timeout=5) as response:
                    status = json.loads(response.read())
                self.assertEqual(status["status"], "ready_for_import")
                self.assertEqual(status["parts"][0]["import_status"], "pending")
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()

