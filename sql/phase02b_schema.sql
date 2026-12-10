CREATE DATABASE IF NOT EXISTS taobao_behavior_v2
    CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
USE taobao_behavior_v2;

CREATE TABLE IF NOT EXISTS snapshot_load (
    snapshot_id VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin PRIMARY KEY,
    parquet_sha256 CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    content_sha256 CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    expected_rows INT UNSIGNED NOT NULL,
    committed_rows INT UNSIGNED NOT NULL DEFAULT 0,
    status ENUM('loading', 'complete') NOT NULL DEFAULT 'loading',
    created_at_utc DATETIME(6) NOT NULL DEFAULT (UTC_TIMESTAMP(6)),
    completed_at_utc DATETIME(6),
    CONSTRAINT chk_snapshot_progress
        CHECK (committed_rows <= expected_rows
               AND (status <> 'complete' OR committed_rows = expected_rows))
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS sample_event (
    snapshot_id VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    user_id BIGINT UNSIGNED NOT NULL,
    item_id BIGINT UNSIGNED NOT NULL,
    category_id BIGINT UNSIGNED NOT NULL,
    behavior_type ENUM('pv', 'fav', 'cart', 'buy') CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    event_time_utc DATETIME NOT NULL,
    event_date_bj DATE NOT NULL,
    event_hour_bj TINYINT UNSIGNED NOT NULL,
    PRIMARY KEY (snapshot_id, user_id, event_time_utc, item_id, category_id, behavior_type),
    KEY ix_sample_date_behavior (snapshot_id, event_date_bj, behavior_type),
    CONSTRAINT fk_event_snapshot FOREIGN KEY (snapshot_id) REFERENCES snapshot_load (snapshot_id),
    CONSTRAINT chk_event_ids CHECK (user_id > 0 AND item_id > 0 AND category_id > 0),
    CONSTRAINT chk_event_beijing CHECK (
        event_date_bj = DATE(DATE_ADD(event_time_utc, INTERVAL 8 HOUR))
        AND event_hour_bj = HOUR(DATE_ADD(event_time_utc, INTERVAL 8 HOUR))
    )
) ENGINE=InnoDB;
