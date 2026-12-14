-- Smart Public Infrastructure Management Platform
-- MySQL database schema (InnoDB, utf8mb4)

CREATE DATABASE IF NOT EXISTS smart_infrastructure
  CHARACTER SET utf8mb4
  COLLATE utf8mb4_unicode_ci;

USE smart_infrastructure;

-- Admin accounts for dashboard login
CREATE TABLE IF NOT EXISTS admins (
    id INT AUTO_INCREMENT PRIMARY KEY,
    username VARCHAR(50) NOT NULL UNIQUE,
    password_hash VARCHAR(255) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Technician accounts for field repair tasks
CREATE TABLE IF NOT EXISTS technicians (
    id INT AUTO_INCREMENT PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    username VARCHAR(50) NOT NULL UNIQUE,
    phone VARCHAR(20),
    password_hash VARCHAR(255) NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Streetlight poles monitored by hardware / citizens
CREATE TABLE IF NOT EXISTS poles (
    id INT AUTO_INCREMENT PRIMARY KEY,
    pole_code VARCHAR(50) NOT NULL UNIQUE,
    location VARCHAR(255) NOT NULL,
    latitude DECIMAL(10, 7) NULL,
    longitude DECIMAL(10, 7) NULL,
    status ENUM('OK', 'Faulty', 'Offline') NOT NULL DEFAULT 'OK',
    healthy_streak INT NOT NULL DEFAULT 0,
    last_heartbeat TIMESTAMP NULL DEFAULT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Citizen, AI, and sensor-generated complaints
CREATE TABLE IF NOT EXISTS complaints (
    id INT AUTO_INCREMENT PRIMARY KEY,
    name VARCHAR(100),
    phone VARCHAR(20),
    category ENUM('pothole', 'streetlight', 'other') NOT NULL DEFAULT 'other',
    fault_type VARCHAR(50) NULL,
    description TEXT,
    location VARCHAR(255),
    latitude DECIMAL(10, 7),
    longitude DECIMAL(10, 7),
    image_path VARCHAR(255),
    repair_image_path VARCHAR(255) NULL,
    status ENUM('Detected', 'Assigned', 'In Progress', 'Repaired', 'Verified') NOT NULL DEFAULT 'Detected',
    source ENUM('citizen', 'AI', 'sensor') NOT NULL DEFAULT 'citizen',
    detected BOOLEAN DEFAULT FALSE,
    confidence FLOAT NULL,
    assigned_to INT NULL,
    pole_id INT NULL,
    tech_note TEXT NULL,
    repaired_at TIMESTAMP NULL DEFAULT NULL,
    verified_at TIMESTAMP NULL DEFAULT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_complaints_technician
        FOREIGN KEY (assigned_to) REFERENCES technicians(id)
        ON DELETE SET NULL,
    CONSTRAINT fk_complaints_pole
        FOREIGN KEY (pole_id) REFERENCES poles(id)
        ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Pole & Arduino LDR streetlight sensor readings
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

-- Notifications sent to technicians when tasks are assigned
CREATE TABLE IF NOT EXISTS notifications (
    id INT AUTO_INCREMENT PRIMARY KEY,
    technician_id INT NOT NULL,
    complaint_id INT NOT NULL,
    message TEXT NOT NULL,
    is_read BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_notifications_technician
        FOREIGN KEY (technician_id) REFERENCES technicians(id)
        ON DELETE CASCADE,
    CONSTRAINT fk_notifications_complaint
        FOREIGN KEY (complaint_id) REFERENCES complaints(id)
        ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Audit timeline of every complaint status change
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

-- Log of pothole reports rejected by YOLOv8 validation
CREATE TABLE IF NOT EXISTS rejected_reports (
    id INT AUTO_INCREMENT PRIMARY KEY,
    phone VARCHAR(20),
    reason VARCHAR(255) NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Alerts sent to admin when repair verification fails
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
