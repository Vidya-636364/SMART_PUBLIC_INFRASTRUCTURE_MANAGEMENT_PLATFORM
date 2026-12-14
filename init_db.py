"""
Database initialization script.
Reads MySQL and initial admin settings from .env, runs database/schema.sql,
and creates a default admin user with a hashed password.

Usage:
  python init_db.py
"""

import os
import secrets

from dotenv import load_dotenv
import mysql.connector
from werkzeug.security import generate_password_hash

# Load settings from .env
load_dotenv()

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SCHEMA_PATH = os.path.join(BASE_DIR, "database", "schema.sql")

DB_HOST = os.getenv("DB_HOST", "localhost")
DB_USER = os.getenv("DB_USER", "root")
DB_PASSWORD = os.getenv("DB_PASSWORD", "")


def run_schema(cursor, schema_path):
    """Read schema.sql and execute each SQL statement in order."""
    with open(schema_path, "r", encoding="utf-8") as f:
        lines = [line for line in f if not line.strip().startswith("--")]

    sql_text = "".join(lines)
    for statement in sql_text.split(";"):
        stmt = statement.strip()
        if stmt:
            cursor.execute(stmt)


def init_db():
    """Create database tables and seed the default admin account."""
    admin_user = (os.getenv("ADMIN_USERNAME") or "admin").strip()
    admin_pass = os.getenv("ADMIN_PASSWORD") or ""
    generated_pass = False
    if not admin_pass:
        admin_pass = secrets.token_urlsafe(12)
        generated_pass = True

    conn = mysql.connector.connect(
        host=DB_HOST,
        user=DB_USER,
        password=DB_PASSWORD,
    )
    cursor = conn.cursor(dictionary=True)
    try:
        run_schema(cursor, SCHEMA_PATH)

        # Create default admin user if it does not already exist
        password_hash = generate_password_hash(admin_pass)
        cursor.execute(
            "INSERT IGNORE INTO admins (username, password_hash) VALUES (%s, %s)",
            (admin_user, password_hash),
        )

        conn.commit()
        if generated_pass and cursor.rowcount > 0:
            print(f"Database initialized. Created admin '{admin_user}' with generated password: {admin_pass}")
        else:
            print(f"Database initialized and admin '{admin_user}' ensured.")
    finally:
        cursor.close()
        if conn.is_connected():
            conn.close()


if __name__ == "__main__":
    init_db()
