-- TDengine Detail-data schema
-- Scope: Data_Original_1000mAh/Dongzhen_Lyu_001
-- File prefix Dongzhen_001 is source-file metadata and is not the dataset ID.
--
-- The dataset ID includes its source group because Dongzhen_Lyu_001 also
-- exists under Data_Original_800mAh.
-- Subtable name = 'detail_' + first 24 hex characters of SHA-256(dataset_id).

CREATE DATABASE IF NOT EXISTS cycle_data
    PRECISION 'ms';

USE cycle_data;

CREATE STABLE IF NOT EXISTS detail_point_v1 (
    ts               TIMESTAMP,
    source_seq       BIGINT,
    cycle_no         INT,
    step_no          INT,
    jump_no          INT,
    work_state       VARCHAR(32),
    step_elapsed_ms  BIGINT,
    current_ma       DOUBLE,
    voltage_v        DOUBLE,
    step_capacity_ah DOUBLE,
    step_energy_wh   DOUBLE,
    qc_flags         TINYINT UNSIGNED
) TAGS (
    dataset_id      NCHAR(64),
    identity_status VARCHAR(16)
);

-- dataset_id: Data_Original_1000mAh/Dongzhen_Lyu_001
-- SHA-256 prefix: e5a24912d5154fe7ce7005d3
CREATE TABLE IF NOT EXISTS detail_e5a24912d5154fe7ce7005d3
    USING detail_point_v1
    TAGS (
        'Data_Original_1000mAh/Dongzhen_Lyu_001',
        'provisional'
    );

-- The 16 Detail workbooks contain 4,192,227 data rows.
-- Three rows repeat the preceding row completely, including source_seq:
--   Dongzhen_001_Detail_004.xlsx, Excel row 262129
--   Dongzhen_001_Detail_008.xlsx, Excel row 262114
--   Dongzhen_001_Detail_012.xlsx, Excel row 262099
-- Preserve them as source records and mark qc_flags during import; do not
-- silently discard them. The timestamp generator must still assign a unique
-- millisecond timestamp to every physical row.
