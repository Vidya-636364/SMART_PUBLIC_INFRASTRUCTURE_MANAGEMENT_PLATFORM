-- Smart Public Infrastructure Management Platform
-- MySQL database schema (InnoDB, utf8mb4)

CREATE DATABASE IF NOT EXISTS smart_infrastructure
  CHARACTER SET utf8mb4
  COLLATE utf8mb4_unicode_ci;

USE smart_infrastructure;

-- Citizen, AI, and sensor-generated complaints
CREATE TABLE IF NOT EXISTS complaints (
    id INT AUTO_INCREMENT PRIMARY KEY,
    name VARCHAR(100),
    phone VARCHAR(20),
    category ENUM('pothole', 'streetlight', 'other') NOT NULL DEFAULT 'other',
    description TEXT,
    location VARCHAR(255),
    latitude DECIMAL(10, 7),
    longitude DECIMAL(10, 7),
    image_path VARCHAR(255),
    status ENUM('Pending', 'In Progress', 'Resolved') NOT NULL DEFAULT 'Pending',
    source ENUM('citizen', 'AI', 'sensor') NOT NULL DEFAULT 'citizen',
    detected BOOLEAN DEFAULT FALSE,
    confidence FLOAT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ESP32 LDR streetlight sensor readings
CREATE TABLE IF NOT EXISTS sensor_readings (
    id INT AUTO_INCREMENT PRIMARY KEY,
    light_id VARCHAR(50) NOT NULL,
    ldr_value INT NOT NULL,
    status VARCHAR(20) NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Admin accounts for dashboard login
CREATE TABLE IF NOT EXISTS admins (
    id INT AUTO_INCREMENT PRIMARY KEY,
    username VARCHAR(50) NOT NULL UNIQUE,
    password_hash VARCHAR(255) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
