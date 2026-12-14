-- Smart Public Infrastructure Management Platform
-- Idempotent MySQL migration script (safe to run multiple times)

USE smart_infrastructure;

-- 1. Create poles table
CREATE TABLE IF NOT EXISTS poles (
    id INT AUTO_INCREMENT PRIMARY KEY,
    pole_code VARCHAR(50) NOT NULL UNIQUE,
    location VARCHAR(255) NOT NULL,
    latitude DECIMAL(10, 7) NULL,
    longitude DECIMAL(10, 7) NULL,
    status ENUM('OK', 'Faulty', 'Offline') NOT NULL DEFAULT 'OK',
    last_heartbeat TIMESTAMP NULL DEFAULT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 2. Ensure technicians.is_active exists
SET @col_exists = (
    SELECT COUNT(*)
    FROM INFORMATION_SCHEMA.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'technicians'
      AND COLUMN_NAME = 'is_active'
);
SET @sql = IF(
    @col_exists = 0,
    'ALTER TABLE technicians ADD COLUMN is_active BOOLEAN NOT NULL DEFAULT TRUE',
    'SELECT 1'
);
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- 3. Safely migrate complaints.status to Detected / Assigned / In Progress / Repaired / Verified
ALTER TABLE complaints
    MODIFY COLUMN status ENUM(
        'Detected', 'Assigned', 'In Progress', 'Repaired', 'Verified', 'Pending', 'Resolved'
    ) NOT NULL DEFAULT 'Detected';

UPDATE complaints SET status = 'Detected' WHERE status = 'Pending';
UPDATE complaints SET status = 'Verified' WHERE status = 'Resolved';

ALTER TABLE complaints
    MODIFY COLUMN status ENUM(
        'Detected', 'Assigned', 'In Progress', 'Repaired', 'Verified'
    ) NOT NULL DEFAULT 'Detected';

-- 4. Add repair_image_path, assigned_to, tech_note, pole_id, fault_type to complaints if missing
SET @col_exists = (
    SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'complaints' AND COLUMN_NAME = 'assigned_to'
);
SET @sql = IF(@col_exists = 0, 'ALTER TABLE complaints ADD COLUMN assigned_to INT NULL', 'SELECT 1');
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @col_exists = (
    SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'complaints' AND COLUMN_NAME = 'tech_note'
);
SET @sql = IF(@col_exists = 0, 'ALTER TABLE complaints ADD COLUMN tech_note TEXT NULL', 'SELECT 1');
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @col_exists = (
    SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'complaints' AND COLUMN_NAME = 'repair_image_path'
);
SET @sql = IF(@col_exists = 0, 'ALTER TABLE complaints ADD COLUMN repair_image_path VARCHAR(255) NULL', 'SELECT 1');
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @col_exists = (
    SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'complaints' AND COLUMN_NAME = 'pole_id'
);
SET @sql = IF(@col_exists = 0, 'ALTER TABLE complaints ADD COLUMN pole_id INT NULL', 'SELECT 1');
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @col_exists = (
    SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'complaints' AND COLUMN_NAME = 'fault_type'
);
SET @sql = IF(@col_exists = 0, 'ALTER TABLE complaints ADD COLUMN fault_type VARCHAR(50) NULL', 'SELECT 1');
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

-- 5. Add FK constraint for complaints.pole_id if missing
SET @fk_exists = (
    SELECT COUNT(*)
    FROM INFORMATION_SCHEMA.TABLE_CONSTRAINTS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'complaints'
      AND CONSTRAINT_NAME = 'fk_complaints_pole'
);
SET @sql = IF(
    @fk_exists = 0,
    'ALTER TABLE complaints ADD CONSTRAINT fk_complaints_pole FOREIGN KEY (pole_id) REFERENCES poles(id) ON DELETE SET NULL',
    'SELECT 1'
);
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

-- 6. Create ticket_history table
CREATE TABLE IF NOT EXISTS ticket_history (
    id INT AUTO_INCREMENT PRIMARY KEY,
    complaint_id INT NOT NULL,
    old_status VARCHAR(30) NULL,
    new_status VARCHAR(30) NOT NULL,
    changed_by_role VARCHAR(30) NOT NULL,
    changed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_ticket_history_complaint
        FOREIGN KEY (complaint_id) REFERENCES complaints(id)
        ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 7. Create or upgrade sensor_readings table for pole fault engine
CREATE TABLE IF NOT EXISTS sensor_readings (
    id INT AUTO_INCREMENT PRIMARY KEY,
    pole_id INT NULL,
    lamp_cmd TINYINT(1) NULL,
    lux FLOAT NULL,
    current FLOAT NULL,
    fault_type VARCHAR(50) NULL,
    light_id VARCHAR(50) NULL,
    ldr_value INT NULL,
    status VARCHAR(20) NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_sensor_readings_pole
        FOREIGN KEY (pole_id) REFERENCES poles(id)
        ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

SET @col_exists = (
    SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'sensor_readings' AND COLUMN_NAME = 'pole_id'
);
SET @sql = IF(@col_exists = 0, 'ALTER TABLE sensor_readings ADD COLUMN pole_id INT NULL', 'SELECT 1');
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @col_exists = (
    SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'sensor_readings' AND COLUMN_NAME = 'lamp_cmd'
);
SET @sql = IF(@col_exists = 0, 'ALTER TABLE sensor_readings ADD COLUMN lamp_cmd TINYINT(1) NULL', 'SELECT 1');
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @col_exists = (
    SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'sensor_readings' AND COLUMN_NAME = 'lux'
);
SET @sql = IF(@col_exists = 0, 'ALTER TABLE sensor_readings ADD COLUMN lux FLOAT NULL', 'SELECT 1');
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @col_exists = (
    SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'sensor_readings' AND COLUMN_NAME = 'current'
);
SET @sql = IF(@col_exists = 0, 'ALTER TABLE sensor_readings ADD COLUMN current FLOAT NULL', 'SELECT 1');
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @col_exists = (
    SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'sensor_readings' AND COLUMN_NAME = 'fault_type'
);
SET @sql = IF(@col_exists = 0, 'ALTER TABLE sensor_readings ADD COLUMN fault_type VARCHAR(50) NULL', 'SELECT 1');
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

ALTER TABLE sensor_readings
    MODIFY COLUMN light_id VARCHAR(50) NULL,
    MODIFY COLUMN ldr_value INT NULL,
    MODIFY COLUMN status VARCHAR(20) NULL;

SET @fk_exists = (
    SELECT COUNT(*)
    FROM INFORMATION_SCHEMA.TABLE_CONSTRAINTS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'sensor_readings'
      AND CONSTRAINT_NAME = 'fk_sensor_readings_pole'
);
SET @sql = IF(
    @fk_exists = 0,
    'ALTER TABLE sensor_readings ADD CONSTRAINT fk_sensor_readings_pole FOREIGN KEY (pole_id) REFERENCES poles(id) ON DELETE SET NULL',
    'SELECT 1'
);
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

-- 8. Create rejected_reports table for failed AI pothole validation logs
CREATE TABLE IF NOT EXISTS rejected_reports (
    id INT AUTO_INCREMENT PRIMARY KEY,
    phone VARCHAR(20),
    reason VARCHAR(255) NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 9. Add repaired_at, verified_at on complaints, healthy_streak on poles, and admin_notifications
SET @col_exists = (
    SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'complaints' AND COLUMN_NAME = 'repaired_at'
);
SET @sql = IF(@col_exists = 0, 'ALTER TABLE complaints ADD COLUMN repaired_at TIMESTAMP NULL DEFAULT NULL', 'SELECT 1');
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @col_exists = (
    SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'complaints' AND COLUMN_NAME = 'verified_at'
);
SET @sql = IF(@col_exists = 0, 'ALTER TABLE complaints ADD COLUMN verified_at TIMESTAMP NULL DEFAULT NULL', 'SELECT 1');
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @col_exists = (
    SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'poles' AND COLUMN_NAME = 'healthy_streak'
);
SET @sql = IF(@col_exists = 0, 'ALTER TABLE poles ADD COLUMN healthy_streak INT NOT NULL DEFAULT 0', 'SELECT 1');
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

CREATE TABLE IF NOT EXISTS admin_notifications (
    id INT AUTO_INCREMENT PRIMARY KEY,
    complaint_id INT NULL,
    pole_id INT NULL,
    message TEXT NOT NULL,
    is_read BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_admin_notif_complaint
        FOREIGN KEY (complaint_id) REFERENCES complaints(id)
        ON DELETE CASCADE,
    CONSTRAINT fk_admin_notif_pole
        FOREIGN KEY (pole_id) REFERENCES poles(id)
        ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
