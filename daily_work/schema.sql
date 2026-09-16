-- Sidecar tables only: daily_work and its manually maintained columns are unchanged.
CREATE TABLE IF NOT EXISTS wecom_daily_report (
    id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    account_id VARCHAR(64) NOT NULL,
    report_date DATE NOT NULL,
    coverage_end VARCHAR(40) NOT NULL,
    snapshot_id CHAR(64) NOT NULL,
    message_count INT NOT NULL,
    report_json JSON NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uq_account_day (account_id, report_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Stable evidence keys make a repeated save idempotent. Account ID scopes every lookup.
CREATE TABLE IF NOT EXISTS wecom_work_link (
    id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    account_id VARCHAR(64) NOT NULL,
    work_key CHAR(64) NOT NULL,
    daily_work_id INT NOT NULL,
    report_date DATE NOT NULL,
    evidence_json JSON NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uq_account_work (account_id, work_key),
    KEY idx_daily_work (daily_work_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
