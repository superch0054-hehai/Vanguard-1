\set ON_ERROR_STOP on

CREATE SCHEMA IF NOT EXISTS cycle AUTHORIZATION cycle_admin;

SET ROLE cycle_admin;

CREATE TABLE IF NOT EXISTS cycle.dataset_registry (
    dataset_id          TEXT PRIMARY KEY
                        CHECK (dataset_id <> '' AND char_length(dataset_id) <= 64),
    display_name        TEXT NOT NULL,
    identity_status     TEXT NOT NULL
                        CHECK (identity_status IN ('provisional', 'confirmed', 'conflict')),
    source_system       TEXT,
    source_device_id    TEXT,
    channel_id          TEXT,
    test_run_id         TEXT,
    detail_database     TEXT NOT NULL DEFAULT 'cycle_data',
    detail_stable       TEXT NOT NULL DEFAULT 'detail_point_v1',
    detail_table        TEXT
                        CHECK (detail_table IS NULL OR detail_table ~ '^detail_[0-9a-f]{24}$'),
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT dataset_confirmed_identity_ck CHECK (
        identity_status <> 'confirmed'
        OR (
            source_system IS NOT NULL
            AND source_device_id IS NOT NULL
            AND channel_id IS NOT NULL
            AND test_run_id IS NOT NULL
        )
    )
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_dataset_registry_detail_target
    ON cycle.dataset_registry (detail_database, detail_stable, detail_table)
    WHERE detail_table IS NOT NULL;

CREATE TABLE IF NOT EXISTS cycle.import_batch (
    batch_id             BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    dataset_id           TEXT NOT NULL
                         REFERENCES cycle.dataset_registry(dataset_id)
                         ON DELETE RESTRICT,
    materialization_type TEXT NOT NULL
                         CHECK (
                             materialization_type IN (
                                 'source_statis',
                                 'source_cycle',
                                 'derived_from_detail'
                             )
                         ),
    source_file_name     TEXT,
    source_file_sha256   VARCHAR(64)
                         CHECK (
                             source_file_sha256 IS NULL
                             OR source_file_sha256 ~ '^[0-9a-f]{64}$'
                         ),
    sheet_name           TEXT,
    schema_version       TEXT NOT NULL DEFAULT 'cycle-pg-v1',
    aggregation_version  TEXT,
    status               TEXT NOT NULL DEFAULT 'pending'
                         CHECK (
                             status IN (
                                 'pending',
                                 'processing',
                                 'done',
                                 'failed',
                                 'needs_review'
                             )
                         ),
    row_count            INTEGER NOT NULL DEFAULT 0
                         CHECK (row_count >= 0),
    error_message        TEXT,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at           TIMESTAMPTZ,
    finished_at          TIMESTAMPTZ,
    CONSTRAINT source_batch_fields_ck CHECK (
        materialization_type = 'derived_from_detail'
        OR (
            source_file_name IS NOT NULL
            AND source_file_sha256 IS NOT NULL
            AND sheet_name IS NOT NULL
        )
    ),
    UNIQUE (
        dataset_id,
        materialization_type,
        source_file_sha256,
        sheet_name
    )
);

CREATE INDEX IF NOT EXISTS idx_import_batch_dataset
    ON cycle.import_batch (dataset_id, materialization_type, created_at DESC);

CREATE TABLE IF NOT EXISTS cycle.cycle_series (
    dataset_id                     TEXT NOT NULL
                                   REFERENCES cycle.dataset_registry(dataset_id)
                                   ON DELETE RESTRICT,
    series_no                      INTEGER NOT NULL CHECK (series_no >= 1),
    baseline_cycle_no              INTEGER NOT NULL DEFAULT 1
                                   CHECK (baseline_cycle_no >= 1),
    baseline_discharge_capacity_ah NUMERIC(24,15),
    baseline_batch_id              BIGINT
                                   REFERENCES cycle.import_batch(batch_id)
                                   ON DELETE RESTRICT,
    created_at                     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at                     TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (dataset_id, series_no),
    CONSTRAINT baseline_capacity_ck CHECK (
        baseline_discharge_capacity_ah IS NULL
        OR baseline_discharge_capacity_ah > 0
    )
);

CREATE TABLE IF NOT EXISTS cycle.cycle_summary (
    cycle_summary_id       BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    dataset_id             TEXT NOT NULL,
    series_no              INTEGER NOT NULL,
    batch_id               BIGINT NOT NULL
                           REFERENCES cycle.import_batch(batch_id)
                           ON DELETE RESTRICT,
    cycle_no               INTEGER NOT NULL CHECK (cycle_no >= 1),
    charge_capacity_ah     NUMERIC(24,15) NOT NULL
                           CHECK (charge_capacity_ah >= 0),
    discharge_capacity_ah  NUMERIC(24,15) NOT NULL
                           CHECK (discharge_capacity_ah >= 0),
    source_retention_pct   NUMERIC(20,12)
                           CHECK (
                               source_retention_pct IS NULL
                               OR source_retention_pct >= 0
                           ),
    start_ts               TIMESTAMPTZ,
    end_ts                 TIMESTAMPTZ,
    duration_ms            BIGINT CHECK (duration_ms IS NULL OR duration_ms >= 0),
    step_count             INTEGER CHECK (step_count IS NULL OR step_count > 0),
    point_count            INTEGER CHECK (point_count IS NULL OR point_count >= 0),
    qc_point_count         INTEGER NOT NULL DEFAULT 0
                           CHECK (qc_point_count >= 0),
    source_row_no          INTEGER CHECK (source_row_no IS NULL OR source_row_no >= 1),
    source_payload         JSONB,
    computed_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    FOREIGN KEY (dataset_id, series_no)
        REFERENCES cycle.cycle_series(dataset_id, series_no)
        ON DELETE RESTRICT,
    UNIQUE (dataset_id, series_no, cycle_no)
);

CREATE INDEX IF NOT EXISTS idx_cycle_summary_batch
    ON cycle.cycle_summary (batch_id);

CREATE TABLE IF NOT EXISTS cycle.step_summary (
    step_summary_id             BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    dataset_id                  TEXT NOT NULL,
    series_no                   INTEGER NOT NULL,
    batch_id                    BIGINT NOT NULL
                                REFERENCES cycle.import_batch(batch_id)
                                ON DELETE RESTRICT,
    cycle_no                    INTEGER NOT NULL CHECK (cycle_no >= 1),
    step_no                     INTEGER NOT NULL CHECK (step_no >= 1),
    original_step_no            INTEGER NOT NULL CHECK (original_step_no >= 1),
    work_state                  VARCHAR(32) NOT NULL CHECK (work_state <> ''),
    start_ts                    TIMESTAMPTZ,
    end_ts                      TIMESTAMPTZ NOT NULL,
    duration_ms                 BIGINT NOT NULL CHECK (duration_ms >= 0),
    relative_ms                 BIGINT NOT NULL CHECK (relative_ms >= 0),
    start_voltage_v             NUMERIC(24,15),
    end_voltage_v               NUMERIC(24,15),
    start_current_ma            NUMERIC(24,15),
    end_current_ma              NUMERIC(24,15),
    step_capacity_ah            NUMERIC(24,15) NOT NULL CHECK (step_capacity_ah >= 0),
    net_discharge_capacity_ah   NUMERIC(24,15) NOT NULL,
    charge_capacity_ah          NUMERIC(24,15) NOT NULL CHECK (charge_capacity_ah >= 0),
    discharge_capacity_ah       NUMERIC(24,15) NOT NULL CHECK (discharge_capacity_ah >= 0),
    net_discharge_energy_wh     NUMERIC(24,15) NOT NULL,
    charge_energy_wh            NUMERIC(24,15) NOT NULL CHECK (charge_energy_wh >= 0),
    discharge_energy_wh         NUMERIC(24,15) NOT NULL CHECK (discharge_energy_wh >= 0),
    first_source_seq            BIGINT CHECK (first_source_seq IS NULL OR first_source_seq >= 1),
    last_source_seq             BIGINT CHECK (last_source_seq IS NULL OR last_source_seq >= 1),
    point_count                 INTEGER CHECK (point_count IS NULL OR point_count >= 0),
    qc_point_count              INTEGER NOT NULL DEFAULT 0 CHECK (qc_point_count >= 0),
    source_row_no               INTEGER CHECK (source_row_no IS NULL OR source_row_no >= 1),
    source_payload              JSONB,
    computed_at                 TIMESTAMPTZ NOT NULL DEFAULT now(),
    FOREIGN KEY (dataset_id, series_no)
        REFERENCES cycle.cycle_series(dataset_id, series_no)
        ON DELETE RESTRICT,
    FOREIGN KEY (dataset_id, series_no, cycle_no)
        REFERENCES cycle.cycle_summary(dataset_id, series_no, cycle_no)
        ON DELETE RESTRICT,
    UNIQUE (dataset_id, series_no, cycle_no, step_no),
    CONSTRAINT step_source_seq_order_ck CHECK (
        first_source_seq IS NULL
        OR last_source_seq IS NULL
        OR first_source_seq <= last_source_seq
    ),
    CONSTRAINT net_capacity_ck CHECK (
        ABS(net_discharge_capacity_ah - (discharge_capacity_ah - charge_capacity_ah))
        <= 0.000000001
    ),
    CONSTRAINT net_energy_ck CHECK (
        ABS(net_discharge_energy_wh - (discharge_energy_wh - charge_energy_wh))
        <= 0.000000001
    )
);

CREATE INDEX IF NOT EXISTS idx_step_summary_batch
    ON cycle.step_summary (batch_id);

CREATE INDEX IF NOT EXISTS idx_step_summary_state
    ON cycle.step_summary (dataset_id, series_no, work_state);

CREATE TABLE IF NOT EXISTS cycle.import_issue (
    issue_id        BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    batch_id        BIGINT NOT NULL
                    REFERENCES cycle.import_batch(batch_id)
                    ON DELETE CASCADE,
    severity        TEXT NOT NULL CHECK (severity IN ('info', 'warning', 'error')),
    issue_code      TEXT NOT NULL,
    cycle_no        INTEGER,
    step_no         INTEGER,
    source_row_from INTEGER,
    source_row_to   INTEGER,
    message         TEXT NOT NULL,
    details         JSONB,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_import_issue_batch
    ON cycle.import_issue (batch_id, severity, created_at);

CREATE OR REPLACE VIEW cycle.cycle_summary_with_retention AS
SELECT
    cs.dataset_id,
    cs.series_no,
    cs.cycle_no,
    cs.batch_id,
    cs.charge_capacity_ah,
    cs.discharge_capacity_ah,
    se.baseline_cycle_no,
    se.baseline_discharge_capacity_ah,
    CASE
        WHEN se.baseline_discharge_capacity_ah IS NULL
          OR se.baseline_discharge_capacity_ah = 0
        THEN NULL
        ELSE cs.discharge_capacity_ah
             / se.baseline_discharge_capacity_ah * 100
    END AS calculated_retention_pct,
    cs.source_retention_pct,
    cs.start_ts,
    cs.end_ts,
    cs.duration_ms,
    cs.step_count,
    cs.point_count,
    cs.qc_point_count
FROM cycle.cycle_summary AS cs
JOIN cycle.cycle_series AS se
  ON se.dataset_id = cs.dataset_id
 AND se.series_no = cs.series_no;

RESET ROLE;

GRANT CONNECT ON DATABASE battery_summary TO cycle_importer, cycle_reader, cycle_auditor;
GRANT USAGE ON SCHEMA cycle TO cycle_importer, cycle_reader, cycle_auditor;
GRANT SELECT ON ALL TABLES IN SCHEMA cycle TO cycle_reader, cycle_auditor;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA cycle TO cycle_importer;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA cycle TO cycle_importer;
ALTER DEFAULT PRIVILEGES FOR ROLE cycle_admin IN SCHEMA cycle
    GRANT SELECT ON TABLES TO cycle_reader, cycle_auditor;
ALTER DEFAULT PRIVILEGES FOR ROLE cycle_admin IN SCHEMA cycle
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO cycle_importer;
ALTER DEFAULT PRIVILEGES FOR ROLE cycle_admin IN SCHEMA cycle
    GRANT USAGE, SELECT ON SEQUENCES TO cycle_importer;
REVOKE CREATE ON SCHEMA cycle FROM PUBLIC;
