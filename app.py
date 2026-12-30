import json
import logging
import os
import re
import sqlite3
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from flask import Flask, current_app, g, jsonify, redirect, request, send_from_directory, session
from werkzeug.security import check_password_hash, generate_password_hash


ROOT = Path(__file__).resolve().parent


def load_local_env(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text or text.startswith("#") or "=" not in text:
            continue
        key, value = text.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        os.environ.setdefault(key, value)


load_local_env(ROOT / ".env")
DATABASE_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    role TEXT NOT NULL CHECK (role IN ('student', 'admin')),
    name TEXT NOT NULL,
    identifier TEXT NOT NULL UNIQUE,
    phone TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    department TEXT,
    level TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS student_courses (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    code TEXT NOT NULL,
    PRIMARY KEY (user_id, code)
);
CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    type TEXT NOT NULL CHECK (type IN ('academic', 'emergency')),
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    target_type TEXT NOT NULL,
    target_details TEXT NOT NULL,
    announcement_date TEXT,
    created_by INTEGER NOT NULL REFERENCES users(id),
    created_at TEXT NOT NULL,
    sms_status TEXT NOT NULL,
    recipient_count INTEGER NOT NULL DEFAULT 0,
    accepted_count INTEGER NOT NULL DEFAULT 0,
    failed_count INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS notification_courses (
    notification_id INTEGER NOT NULL REFERENCES notifications(id) ON DELETE CASCADE,
    code TEXT NOT NULL,
    schedule TEXT NOT NULL,
    PRIMARY KEY (notification_id, code)
);
CREATE TABLE IF NOT EXISTS notification_recipients (
    notification_id INTEGER NOT NULL REFERENCES notifications(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    delivery_status TEXT NOT NULL,
    provider_message_id TEXT,
    error TEXT,
    PRIMARY KEY (notification_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_notifications_type_created
    ON notifications(type, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_recipient_user
    ON notification_recipients(user_id, notification_id);
"""

COURSE_CATALOG = {
    "CSC301": "Data Structures",
    "CSC305": "Database Systems",
    "CSC309": "Web Development",
    "CSC315": "Software Engineering",
}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        db_path = Path(current_app.config["DATABASE_PATH"])
        if not db_path.is_absolute():
            db_path = ROOT / db_path
        db_path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(db_path, timeout=15)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 15000")
        g.db = connection
    return g.db


def close_db(_error: BaseException | None = None) -> None:
    connection = g.pop("db", None)
    if connection is not None:
        connection.close()


def init_db(app: Flask) -> None:
    with app.app_context():
        db = get_db()
        db.executescript(DATABASE_SCHEMA)
        db.commit()
        seed_admin(db, app.config)


def seed_admin(db: sqlite3.Connection, config: dict[str, Any]) -> None:
    serial = config.get("ADMIN_SERIAL_NUMBER", "").strip()
    password = config.get("ADMIN_PASSWORD", "")
    name = config.get("ADMIN_NAME", "").strip()
    raw_phone = config.get("ADMIN_PHONE_NUMBER", "").strip()
    phone = normalize_phone(raw_phone) if raw_phone else ""
    if not any((serial, password, name, phone)):
        return
    if not all((serial, password, name, phone)):
        raise RuntimeError(
            "Set ADMIN_NAME, ADMIN_SERIAL_NUMBER, ADMIN_PHONE_NUMBER, and "
            "ADMIN_PASSWORD together to create the initial admin."
        )
    db.execute(
        """
        INSERT OR IGNORE INTO users
            (role, name, identifier, phone, password_hash, created_at)
        VALUES ('admin', ?, ?, ?, ?, ?)
        """,
        (name, serial, phone, generate_password_hash(password), utc_now()),
    )
    db.commit()


def json_error(message: str, status: int) -> tuple[Any, int]:
    return jsonify({"error": message}), status


def payload() -> dict[str, Any]:
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def normalize_phone(value: str) -> str:
    phone = re.sub(r"[\s().-]", "", value.strip())
    if phone.startswith("+"):
        phone = phone[1:]
    if phone.startswith("0"):
        phone = "234" + phone[1:]
    if not re.fullmatch(r"\d{10,15}", phone):
        raise ValueError("Enter a valid phone number, including its country code.")
    return phone


def normalize_course(value: str) -> str:
    return re.sub(r"\s+", "", value).upper()


def normalize_department(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.strip().lower()).strip("-")


def require_role(role: str):
    def decorator(function):
        from functools import wraps

        @wraps(function)
        def wrapped(*args, **kwargs):
            if session.get("role") != role or not session.get("user_id"):
                return json_error("Please sign in to continue.", 401)
            return function(*args, **kwargs)

        return wrapped

    return decorator


def send_termii_batch(recipients: list[str], message: str) -> tuple[str, str | None]:
    api_key = os.environ.get("TERMII_API_KEY", "").strip()
    sender_id = os.environ.get("TERMII_SENDER_ID", "").strip()
    if not api_key or not sender_id:
        return "not_configured", None

    base_url = os.environ.get("TERMII_BASE_URL", "https://api.ng.termii.com").rstrip("/")
    channel = os.environ.get("TERMII_CHANNEL", "generic").strip().lower()
    if channel not in {"generic", "dnd"}:
        raise RuntimeError("TERMII_CHANNEL must be either 'generic' or 'dnd'.")

    body = json.dumps(
        {
            "api_key": api_key,
            "to": recipients,
            "from": sender_id,
            "sms": message,
            "type": "plain",
            "channel": channel,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        f"{base_url}/api/sms/send",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        response_body = error.read().decode("utf-8", errors="replace")
        logging.warning("Termii request failed with HTTP %s: %s", error.code, response_body[:500])
        return "failed", None
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as error:
        logging.warning("Termii request failed: %s", error)
        return "failed", None

    if not isinstance(result, dict) or result.get("code") != "ok":
        logging.warning("Termii did not accept SMS batch: %s", str(result)[:500])
        return "failed", None
    return "accepted", str(result.get("message_id") or result.get("message_id_str") or "") or None


def create_notification(
    db: sqlite3.Connection,
    *,
    kind: str,
    title: str,
    message: str,
    target_type: str,
    target_details: str,
    announcement_date: str | None,
    admin_id: int,
    recipients: list[sqlite3.Row],
    courses: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    now = utc_now()
    sms_status = "not_configured"
    accepted_count = 0
    failed_count = 0
    recipient_statuses: dict[int, tuple[str, str | None, str | None]] = {}
    if os.environ.get("TERMII_API_KEY", "").strip() and os.environ.get("TERMII_SENDER_ID", "").strip():
        for offset in range(0, len(recipients), 100):
            batch = recipients[offset : offset + 100]
            try:
                status, provider_id = send_termii_batch(
                    [student["phone"] for student in batch], message
                )
            except RuntimeError as error:
                return {"error": str(error)}
            for student in batch:
                recipient_statuses[student["id"]] = (
                    status,
                    provider_id if status == "accepted" else None,
                    None if status == "accepted" else "Termii did not accept this message batch.",
                )
            if status == "accepted":
                accepted_count += len(batch)
            else:
                failed_count += len(batch)
        if accepted_count and failed_count:
            sms_status = "partial"
        elif accepted_count:
            sms_status = "accepted"
        elif recipients:
            sms_status = "failed"
        else:
            sms_status = "no_recipients"

    cursor = db.execute(
        """
        INSERT INTO notifications
            (type, title, body, target_type, target_details, announcement_date,
             created_by, created_at, sms_status, recipient_count, accepted_count, failed_count)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            kind,
            title,
            message,
            target_type,
            target_details,
            announcement_date,
            admin_id,
            now,
            sms_status,
            len(recipients),
            accepted_count,
            failed_count,
        ),
    )
    notification_id = cursor.lastrowid
    for course in courses or []:
        db.execute(
            "INSERT INTO notification_courses (notification_id, code, schedule) VALUES (?, ?, ?)",
            (notification_id, course["code"], course["schedule"]),
        )
    for student in recipients:
        status, provider_id, error = recipient_statuses.get(
            student["id"], (sms_status, None, None)
        )
        db.execute(
            """
            INSERT INTO notification_recipients
                (notification_id, user_id, delivery_status, provider_message_id, error)
            VALUES (?, ?, ?, ?, ?)
            """,
            (notification_id, student["id"], status, provider_id, error),
        )
    db.commit()
    return {
        "id": notification_id,
        "type": kind,
        "title": title,
        "sms_status": sms_status,
        "recipient_count": len(recipients),
        "accepted_count": accepted_count,
        "failed_count": failed_count,
        "created_at": now,
    }


def notification_record(row: sqlite3.Row, db: sqlite3.Connection) -> dict[str, Any]:
    courses = db.execute(
        "SELECT code, schedule FROM notification_courses WHERE notification_id = ? ORDER BY code",
        (row["id"],),
    ).fetchall()
    return {
        "id": row["id"],
        "type": row["type"],
        "title": row["title"],
        "body": row["body"],
        "target_type": row["target_type"],
        "target_details": row["target_details"],
        "announcement_date": row["announcement_date"],
        "created_at": row["created_at"],
        "sms_status": row["sms_status"],
        "recipient_count": row["recipient_count"],
        "accepted_count": row["accepted_count"],
        "failed_count": row["failed_count"],
        "courses": [dict(course) for course in courses],
    }


def create_app(test_config: dict[str, Any] | None = None) -> Flask:
    app = Flask(__name__, static_folder=None)
    app.config.update(
        SECRET_KEY=os.environ.get("SECRET_KEY") or os.urandom(32),
        DATABASE_PATH=os.environ.get(
            "DATABASE_PATH", str(ROOT / "instance" / "campus-alert.sqlite3")
        ),
        ADMIN_NAME=os.environ.get("ADMIN_NAME", ""),
        ADMIN_SERIAL_NUMBER=os.environ.get("ADMIN_SERIAL_NUMBER", ""),
        ADMIN_PHONE_NUMBER=os.environ.get("ADMIN_PHONE_NUMBER", ""),
        ADMIN_PASSWORD=os.environ.get("ADMIN_PASSWORD", ""),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=bool(os.environ.get("RENDER")),
        PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
        MAX_CONTENT_LENGTH=64 * 1024,
    )
    if test_config:
        app.config.update(test_config)
    if os.environ.get("RENDER") and not os.environ.get("SECRET_KEY"):
        raise RuntimeError("Set SECRET_KEY in the Render environment before deployment.")
    if app.config.get("TESTING") and "SECRET_KEY" not in (test_config or {}):
        app.config["SECRET_KEY"] = "test-only-secret"

    app.teardown_appcontext(close_db)
    app.json.sort_keys = False

    protected_pages = {
        "student-dashboard.html": "student",
        "notifications.html": "student",
        "admin-dashboard.html": "admin",
        "academic-announcement.html": "admin",
        "academic-history.html": "admin",
        "emergency-alert.html": "admin",
        "emergency-history.html": "admin",
    }

    @app.get("/api/health")
    def health():
        get_db().execute("SELECT 1")
        return jsonify({"status": "ok"})

    @app.post("/api/auth/register")
    def register():
        data = payload()
        name = str(data.get("name", "")).strip()
        matric = str(data.get("matric_number", "")).strip().upper()
        department = str(data.get("department", "")).strip()
        level = str(data.get("level", "")).strip()
        password = str(data.get("password", ""))
        raw_courses = data.get("courses")
        try:
            phone = normalize_phone(str(data.get("phone", "")))
        except ValueError as error:
            return json_error(str(error), 400)
        if not name or len(name) > 120 or not matric or len(matric) > 40:
            return json_error("Enter your full name and a valid matriculation number.", 400)
        if not department or len(department) > 120 or level not in {"100", "200", "300", "400", "500"}:
            return json_error("Enter a department and select a valid academic level.", 400)
        if len(password) < 8:
            return json_error("Password must contain at least 8 characters.", 400)
        if not isinstance(raw_courses, list):
            return json_error("Enter your registered course codes.", 400)
        courses = list(dict.fromkeys(normalize_course(str(code)) for code in raw_courses if str(code).strip()))
        if not courses or len(courses) > 30 or len(courses) != len(raw_courses):
            return json_error("Enter 1 to 30 unique course codes.", 400)
        if any(not re.fullmatch(r"[A-Z0-9]{2,12}", code) for code in courses):
            return json_error("Course codes can contain only letters and numbers.", 400)
        try:
            course_count = int(data.get("course_count", len(courses)))
        except (TypeError, ValueError):
            return json_error("Enter a valid number of courses.", 400)
        if course_count != len(courses):
            return json_error("Number of courses must match the course codes you entered.", 400)

        db = get_db()
        try:
            cursor = db.execute(
                """
                INSERT INTO users
                    (role, name, identifier, phone, password_hash, department, level, created_at)
                VALUES ('student', ?, ?, ?, ?, ?, ?, ?)
                """,
                (name, matric, phone, generate_password_hash(password), department, level, utc_now()),
            )
        except sqlite3.IntegrityError:
            return json_error("An account already exists for that matriculation number.", 409)
        student_id = cursor.lastrowid
        db.executemany(
            "INSERT INTO student_courses (user_id, code) VALUES (?, ?)",
            [(student_id, code) for code in courses],
        )
        db.commit()
        return jsonify({"message": "Account created. You can now sign in."}), 201

    @app.post("/api/auth/login")
    def student_login():
        data = payload()
        matric = str(data.get("matric_number", "")).strip().upper()
        name = str(data.get("name", "")).strip().casefold()
        password = str(data.get("password", ""))
        student = get_db().execute(
            "SELECT * FROM users WHERE role = 'student' AND identifier = ?", (matric,)
        ).fetchone()
        if (
            student is None
            or student["name"].casefold() != name
            or not check_password_hash(student["password_hash"], password)
        ):
            return json_error("The name, matriculation number, or password is incorrect.", 401)
        session.clear()
        session.permanent = True
        session["user_id"] = student["id"]
        session["role"] = "student"
        return jsonify({"message": "Signed in.", "redirect": "student-dashboard.html"})

    @app.post("/api/auth/admin/login")
    def admin_login():
        data = payload()
        serial = str(data.get("serial_number", "")).strip()
        name = str(data.get("name", "")).strip().casefold()
        password = str(data.get("password", ""))
        try:
            phone = normalize_phone(str(data.get("phone", "")))
        except ValueError:
            phone = ""
        admin = get_db().execute(
            "SELECT * FROM users WHERE role = 'admin' AND identifier = ?", (serial,)
        ).fetchone()
        if (
            admin is None
            or admin["name"].casefold() != name
            or admin["phone"] != phone
            or not check_password_hash(admin["password_hash"], password)
        ):
            return json_error("The admin details are incorrect or the admin account is not configured.", 401)
        session.clear()
        session.permanent = True
        session["user_id"] = admin["id"]
        session["role"] = "admin"
        return jsonify({"message": "Signed in.", "redirect": "admin-dashboard.html"})

    @app.post("/api/auth/logout")
    def logout():
        session.clear()
        return jsonify({"message": "Signed out."})

    @app.get("/api/me")
    def me():
        if not session.get("user_id"):
            return json_error("Please sign in to continue.", 401)
        user = get_db().execute(
            """
            SELECT id, role, name, identifier, phone, department, level
            FROM users WHERE id = ?
            """,
            (session["user_id"],),
        ).fetchone()
        if user is None:
            session.clear()
            return json_error("Please sign in to continue.", 401)
        return jsonify(dict(user))

    @app.get("/api/student/dashboard")
    @require_role("student")
    def student_dashboard():
        db = get_db()
        user_id = session["user_id"]
        student = db.execute(
            """
            SELECT id, name, identifier, phone, department, level
            FROM users WHERE id = ?
            """,
            (user_id,),
        ).fetchone()
        courses = db.execute(
            "SELECT code FROM student_courses WHERE user_id = ? ORDER BY code", (user_id,)
        ).fetchall()
        return jsonify({"student": dict(student), "courses": [row["code"] for row in courses]})

    @app.get("/api/student/notifications")
    @require_role("student")
    def student_notifications():
        db = get_db()
        rows = db.execute(
            """
            SELECT n.*, r.delivery_status
            FROM notifications n
            JOIN notification_recipients r ON r.notification_id = n.id
            WHERE r.user_id = ?
            ORDER BY n.created_at DESC
            """,
            (session["user_id"],),
        ).fetchall()
        notifications = []
        for row in rows:
            item = notification_record(row, db)
            item["delivery_status"] = row["delivery_status"]
            notifications.append(item)
        return jsonify({"notifications": notifications})

    @app.get("/api/admin/dashboard")
    @require_role("admin")
    def admin_dashboard():
        db = get_db()
        admin = db.execute(
            "SELECT name, identifier, phone, department FROM users WHERE id = ?",
            (session["user_id"],),
        ).fetchone()
        counts = db.execute(
            """
            SELECT
                (SELECT COUNT(*) FROM users WHERE role = 'student') AS students,
                (SELECT COUNT(*) FROM notifications WHERE type = 'academic') AS academic,
                (SELECT COUNT(*) FROM notifications WHERE type = 'emergency') AS emergency
            """
        ).fetchone()
        return jsonify({"admin": dict(admin), "counts": dict(counts)})

    @app.get("/api/admin/notifications")
    @require_role("admin")
    def admin_notifications():
        kind = request.args.get("type")
        if kind not in {"academic", "emergency"}:
            return json_error("Choose academic or emergency history.", 400)
        db = get_db()
        rows = db.execute(
            "SELECT * FROM notifications WHERE type = ? ORDER BY created_at DESC",
            (kind,),
        ).fetchall()
        return jsonify(
            {"notifications": [notification_record(row, db) for row in rows]}
        )

    @app.get("/api/admin/courses")
    @require_role("admin")
    def admin_courses():
        rows = get_db().execute(
            """
            SELECT DISTINCT c.code
            FROM student_courses c
            JOIN users u ON u.id = c.user_id
            WHERE u.role = 'student'
            ORDER BY c.code
            """
        ).fetchall()
        return jsonify(
            {
                "courses": [
                    {"code": row["code"], "title": COURSE_CATALOG.get(row["code"], row["code"])}
                    for row in rows
                ]
            }
        )

    @app.post("/api/admin/announcements")
    @require_role("admin")
    def create_academic_announcement():
        data = payload()
        selected = data.get("courses")
        schedules = data.get("schedules")
        announcement_date = str(data.get("announcement_date", "")).strip()
        if not isinstance(selected, list) or not selected or not isinstance(schedules, dict):
            return json_error("Select at least one course and provide its schedule.", 400)
        selected_codes = [normalize_course(str(code)) for code in selected]
        if len(set(selected_codes)) != len(selected_codes) or any(
            not re.fullmatch(r"[A-Z0-9]{2,12}", code) for code in selected_codes
        ):
            return json_error("Select valid, unique course codes.", 400)
        try:
            datetime.strptime(announcement_date, "%Y-%m-%d")
        except ValueError:
            return json_error("Enter a valid announcement date.", 400)
        courses = []
        schedule_lines = []
        for code in selected_codes:
            schedule = schedules.get(code)
            if not isinstance(schedule, dict):
                return json_error("The selected course or schedule is invalid.", 400)
            class_date = str(schedule.get("date", "")).strip()
            class_time = str(schedule.get("time", "")).strip()
            venue = str(schedule.get("venue", "")).strip()
            if not class_date or not class_time or not venue or len(venue) > 120:
                return json_error(f"Complete the date, time, and venue for {code}.", 400)
            try:
                datetime.strptime(class_date, "%Y-%m-%d")
                datetime.strptime(class_time, "%H:%M")
            except ValueError:
                return json_error(f"Enter a valid date and time for {code}.", 400)
            schedule_text = f"{class_date} | {class_time} | {venue}"
            courses.append({"code": code, "schedule": schedule_text})
            schedule_lines.append(f"{code}: {class_date} at {class_time}, {venue}")

        db = get_db()
        placeholders = ",".join("?" for _ in courses)
        recipients = db.execute(
            f"""
            SELECT DISTINCT u.id, u.phone
            FROM users u
            JOIN student_courses c ON c.user_id = u.id
            WHERE u.role = 'student' AND c.code IN ({placeholders})
            ORDER BY u.id
            """,
            [course["code"] for course in courses],
        ).fetchall()
        if not recipients:
            return json_error("No registered students match the selected courses.", 422)
        message = "Campus Alert - Class Schedule: " + "; ".join(schedule_lines)
        result = create_notification(
            db,
            kind="academic",
            title="Class Schedule",
            message=message,
            target_type="courses",
            target_details=", ".join(course["code"] for course in courses),
            announcement_date=announcement_date,
            admin_id=session["user_id"],
            recipients=recipients,
            courses=courses,
        )
        if "error" in result:
            return json_error(result["error"], 400)
        return jsonify(result), 201

    @app.get("/api/admin/academic-recipients")
    @require_role("admin")
    def academic_recipient_options():
        rows = get_db().execute(
            """
            SELECT id, title, announcement_date, target_details, recipient_count
            FROM notifications
            WHERE type = 'academic'
            ORDER BY created_at DESC
            """
        ).fetchall()
        return jsonify({"notifications": [dict(row) for row in rows]})

    @app.post("/api/admin/emergency-alerts")
    @require_role("admin")
    def create_emergency_alert():
        data = payload()
        title = str(data.get("title", "")).strip()
        message = str(data.get("message", "")).strip()
        target_type = str(data.get("target_type", "")).strip()
        target_detail = str(data.get("target_detail", "")).strip()
        if not title or len(title) > 120 or not message or len(message) > 1000:
            return json_error("Enter an alert title (max 120 characters) and message (max 1000).", 400)
        db = get_db()
        if target_type == "entire-institution":
            recipients = db.execute(
                "SELECT id, phone FROM users WHERE role = 'student' ORDER BY id"
            ).fetchall()
            details = "Entire institution"
        elif target_type == "department":
            if not target_detail:
                return json_error("Select a department.", 400)
            students = db.execute(
                "SELECT id, phone, department FROM users WHERE role = 'student' ORDER BY id"
            ).fetchall()
            recipients = [
                student for student in students
                if normalize_department(student["department"] or "") == normalize_department(target_detail)
            ]
            details = target_detail
        elif target_type == "previous-recipients":
            try:
                notification_id = int(target_detail)
            except ValueError:
                return json_error("Select a previous academic notification.", 400)
            previous = db.execute(
                "SELECT id, title FROM notifications WHERE id = ? AND type = 'academic'",
                (notification_id,),
            ).fetchone()
            if previous is None:
                return json_error("The selected academic notification does not exist.", 404)
            recipients = db.execute(
                """
                SELECT u.id, u.phone
                FROM notification_recipients r
                JOIN users u ON u.id = r.user_id
                WHERE r.notification_id = ? AND u.role = 'student'
                ORDER BY u.id
                """,
                (notification_id,),
            ).fetchall()
            details = f"{previous['title']} (notification {notification_id})"
        else:
            return json_error("Choose a valid emergency-alert audience.", 400)
        if not recipients:
            return json_error("No students match the selected audience.", 422)
        result = create_notification(
            db,
            kind="emergency",
            title=title,
            message=f"Campus Alert - {title}: {message}",
            target_type=target_type,
            target_details=details,
            announcement_date=None,
            admin_id=session["user_id"],
            recipients=recipients,
        )
        if "error" in result:
            return json_error(result["error"], 400)
        return jsonify(result), 201

    @app.route("/", defaults={"filename": "index.html"})
    @app.route("/<path:filename>")
    def static_pages(filename: str):
        role = protected_pages.get(filename)
        if role and session.get("role") != role:
            destination = "admin-login.html" if role == "admin" else "login.html"
            return redirect(f"/{destination}")
        if filename.startswith("api/") or filename.startswith("."):
            return json_error("Not found.", 404)
        return send_from_directory(ROOT, filename)

    init_db(app)
    return app


app = create_app()


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "5000")), debug=False)
