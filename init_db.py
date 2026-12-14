"""
Database initialization & migration script.

- Creates the database and tables (database/schema.sql)
- Applies safe-to-repeat migrations (database/migration.sql)
- Seeds the admin, technicians and sample poles

Usage:
  python init_db.py                    # first-time setup / safe to re-run
  python init_db.py --reset-passwords  # set admin + technician passwords from .env
"""

import os
import sys
import secrets

from dotenv import load_dotenv
import mysql.connector
from mysql.connector import errors
from werkzeug.security import generate_password_hash

load_dotenv()

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SCHEMA_PATH = os.path.join(BASE_DIR, "database", "schema.sql")
MIGRATION_PATH = os.path.join(BASE_DIR, "database", "migration.sql")

DB_HOST = os.getenv("DB_HOST", "localhost")
DB_USER = os.getenv("DB_USER", "root")
DB_PASSWORD = os.getenv("DB_PASSWORD", "")
DB_NAME = os.getenv("DB_NAME", "smart_infrastructure")

SEED_TECHNICIANS = [
    ("Ramesh Kumar", "tech1", "9876543211"),
    ("Santosh Naik", "tech2", "9876543212"),
]

SEED_POLES = [
    ("POLE-001", "Main Gate Road", 13.2145000, 74.7421000, "OK"),
    ("POLE-002", "Library Junction", 13.2152000, 74.7434000, "OK"),
    ("POLE-003", "Bus Stand Cross", 13.2160000, 74.7448000, "OK"),
]

# MySQL error numbers that just mean "this was already done" -> safe to skip
SKIPPABLE_ERRORS = {
    1050,  # table already exists
    1060,  # duplicate column name
    1061,  # duplicate key name
    1022,  # duplicate key
    1826,  # duplicate foreign key constraint name
}

def run_sql_file(conn, file_path):
    """Run every statement in a .sql file, skipping 'already exists' errors."""
    if not os.path.exists(file_path):
        print(f"[skip] {file_path} not found")
        return

    with open(file_path, "r", encoding="utf-8") as file:
        # Remove full-line "--" comments so they don't break statement splitting
        lines = [ln for ln in file if not ln.strip().startswith("--")]
    sql_text = "".join(lines)

    for statement in sql_text.split(";"):
        stmt = statement.strip()
        if not stmt:
            continue

        # A fresh cursor for every statement avoids "Unread result found"
        cur = conn.cursor(buffered=True)
        try:
            cur.execute(stmt)
            try:
                cur.fetchall()          # read and discard any rows returned
            except errors.InterfaceError:
                pass                    # statement returned no rows, that's fine
        except errors.Error as err:
            if err.errno in SKIPPABLE_ERRORS:
                print(f"[skip] already applied: {stmt[:60]}...")
            else:
                print(f"[error] {err}\n        in statement: {stmt[:120]}...")
                raise
        finally:
            try:
                cur.close()
            except errors.Error:
                pass

def get_password(env_name, label):
    """Use the password from .env, or generate one (and say so)."""
    value = os.getenv(env_name) or ""
    if value:
        return value, False
    return secrets.token_urlsafe(12), True


def init_db():
    reset = "--reset-passwords" in sys.argv

    admin_user = (os.getenv("ADMIN_USERNAME") or "admin").strip()
    admin_pass, admin_generated = get_password("ADMIN_PASSWORD", "admin")
    tech_pass, tech_generated = get_password("TECH_PASSWORD", "technician")

    conn = mysql.connector.connect(host=DB_HOST, user=DB_USER, password=DB_PASSWORD)
    cursor = conn.cursor(dictionary=True, buffered=True)

    try:
        # 1. Make sure the database exists and is selected
        cursor.execute(
            f"CREATE DATABASE IF NOT EXISTS `{DB_NAME}` "
            "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
        )
        cursor.execute(f"USE `{DB_NAME}`")

        # 2. Tables and migrations
        run_sql_file(conn, SCHEMA_PATH)
        run_sql_file(conn, MIGRATION_PATH)
        
        # 3. Admin account
        admin_hash = generate_password_hash(admin_pass)
        cursor.execute(
            "INSERT IGNORE INTO admins (username, password_hash) VALUES (%s, %s)",
            (admin_user, admin_hash),
        )
        admin_created = cursor.rowcount > 0
        if reset and not admin_created:
            cursor.execute(
                "UPDATE admins SET password_hash = %s WHERE username = %s",
                (admin_hash, admin_user),
            )

        # 4. Technician accounts
        tech_hash = generate_password_hash(tech_pass)
        created_techs = []
        for name, username, phone in SEED_TECHNICIANS:
            cursor.execute(
                """
                INSERT IGNORE INTO technicians
                    (name, username, phone, password_hash, is_active)
                VALUES (%s, %s, %s, %s, TRUE)
                """,
                (name, username, phone, tech_hash),
            )
            if cursor.rowcount > 0:
                created_techs.append(username)
            elif reset:
                cursor.execute(
                    "UPDATE technicians SET password_hash = %s, is_active = TRUE "
                    "WHERE username = %s",
                    (tech_hash, username),
                )

        # 5. Sample poles
        for pole_code, location, lat, lng, status in SEED_POLES:
            cursor.execute(
                """
                INSERT IGNORE INTO poles
                    (pole_code, location, latitude, longitude, status)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (pole_code, location, lat, lng, status),
            )

        conn.commit()

        # 6. Tell the user the logins that now work
        print("\n=== Setup complete ===")
        if admin_created or reset:
            print(f"Admin       -> username: {admin_user}   password: {admin_pass}")
        else:
            print(f"Admin '{admin_user}' already existed (password unchanged).")
        if created_techs or reset:
            print(f"Technicians -> usernames: tech1, tech2   password: {tech_pass}")
        else:
            print("Technicians already existed (passwords unchanged).")
        if (admin_generated or tech_generated) and (admin_created or created_techs or reset):
            print("\nPasswords above were randomly generated. To choose your own, "
                  "add ADMIN_PASSWORD and TECH_PASSWORD to .env and run:\n"
                  "  python init_db.py --reset-passwords")
        print("Sample poles POLE-001, POLE-002, POLE-003 ensured.")
    
    finally:
        try:
            cursor.close()
        except errors.Error:
            pass
        if conn.is_connected():
            conn.close()
        cursor.close()
        if conn.is_connected():
            conn.close()


if __name__ == "__main__":
    init_db()