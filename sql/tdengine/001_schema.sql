CREATE DATABASE IF NOT EXISTS huahai_telemetry PRECISION 'ms' KEEP 730 DURATION 10 BUFFER 64;
USE huahai_telemetry;
CREATE STABLE IF NOT EXISTS telemetry_numeric (ts TIMESTAMP, `value` DOUBLE, received_at TIMESTAMP, quality TINYINT, source_type TINYINT, time_source TINYINT, sequence_no BIGINT, raw_value VARCHAR(64), calibration_version VARCHAR(32), trace_id VARCHAR(64)) TAGS (station_code VARCHAR(64), gateway_code VARCHAR(64), sensor_code VARCHAR(64), metric_code INT, unit VARCHAR(24), station_type VARCHAR(24));
