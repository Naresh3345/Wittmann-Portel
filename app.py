import os
import csv
import json
import re
import secrets
import smtplib
from email.message import EmailMessage
from email.utils import make_msgid
from functools import lru_cache
from functools import wraps
from pathlib import Path
from datetime import timedelta
from urllib.parse import urlsplit, urlunsplit

import psycopg
from dotenv import load_dotenv
from flask import Flask, flash, jsonify, redirect, render_template, request, send_file, session, url_for
from markupsafe import Markup, escape
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename


load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
MAIN_PROJECT_DIR = Path(os.getenv("INTERVIEW_PROJECT_DIR", r"E:\wittmann_interview_ai"))
REPORT_DIR = Path(os.getenv("REPORT_DIR", str(MAIN_PROJECT_DIR / "reports"))).resolve()
RESUME_DIR = (REPORT_DIR / "resumes").resolve()

DEFAULT_DATABASE_URL = "postgresql://postgres:postgres@127.0.0.1:5432/wittmann_interview_ai"
DATABASE_URL = os.getenv("DATABASE_URL", DEFAULT_DATABASE_URL)
COMPANY_NAME = os.getenv("COMPANY_NAME", "WITTMANN BATTENFELD India Pvt. Ltd.")
HR_USERNAME = os.getenv("HR_USERNAME", "hr")
HR_PASSWORD_HASH = os.getenv("HR_PASSWORD_HASH", generate_password_hash(os.getenv("HR_PASSWORD", "Wittmann@123")))
SMTP_HOST = os.getenv("SMTP_HOST", "").strip()
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER = os.getenv("SMTP_USER", "").strip()
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "").replace(" ", "").strip()
SMTP_FROM = os.getenv("SMTP_FROM", SMTP_USER).strip()
HR_PORTAL_URL = os.getenv("HR_PORTAL_URL", "http://192.168.70.102:5050").strip()
ENV_PATH = BASE_DIR / ".env"

SECTION_COUNTS = {"Aptitude": 20, "Programming": 10, "AI Interview Round": 15}
QUESTION_SECTIONS = ["Aptitude", "Programming", "AI Interview Round"]
SHORTLIST_MIN_SCORE = float(os.getenv("SHORTLIST_MIN_SCORE", "70"))
MAX_REVIEW_NOTE_WORDS = 500
QUESTION_IMPORT_COLUMNS = {
    "role_name": "Role Name",
    "role_slug": "Role Slug",
    "question_set": "Question Set",
    "question_code": "Question Code",
    "section": "Section",
    "topic": "Topic",
    "difficulty": "Difficulty",
    "question_text": "Question",
    "options": "Options",
    "correct_answer": "Correct Answer",
    "keywords": "Keywords",
    "marks": "Marks",
    "active": "Active",
}

PORTAL_TABS = [
    {"key": "dashboard", "label": "Dashboard", "endpoint": "dashboard"},
    {"key": "candidates", "label": "Candidates", "endpoint": "candidates"},
    {"key": "candidate_approval", "label": "Candidate Approval", "endpoint": "candidate_approval"},
    {"key": "roles", "label": "Roles", "endpoint": "roles"},
    {"key": "interview_timings", "label": "Interview Timings", "endpoint": "interview_timings"},
    {"key": "proctored_settings", "label": "Proctored Settings", "endpoint": "proctored_settings"},
    {"key": "question_bank", "label": "Question Bank", "endpoint": "questions"},
]
ADMIN_TABS = [
    {"key": "users", "label": "Users", "endpoint": "users"},
    {"key": "recycle_bin", "label": "Archive", "endpoint": "recycle_bin"},
    {"key": "smtp_settings", "label": "SMTP Settings", "endpoint": "smtp_settings"},
]
DEFAULT_HR_TABS = [tab["key"] for tab in PORTAL_TABS]
ALL_PORTAL_TAB_KEYS = DEFAULT_HR_TABS + [tab["key"] for tab in ADMIN_TABS]

DEGREE_PATTERNS = [
    (r"\bB\.?\s*E\.?\b|\bBachelor of Engineering\b", "B.E."),
    (r"\bB\.?\s*Tech\b|\bBachelor of Technology\b", "B.Tech"),
    (r"\bM\.?\s*E\.?\b|\bMaster of Engineering\b", "M.E."),
    (r"\bM\.?\s*Tech\b|\bMaster of Technology\b", "M.Tech"),
    (r"\bDiploma\b", "Diploma"),
    (r"\bMBA\b|\bMaster of Business Administration\b", "MBA"),
    (r"\bMCA\b|\bMaster of Computer Applications\b", "MCA"),
    (r"\bBCA\b|\bBachelor of Computer Applications\b", "BCA"),
    (r"\bB\.?\s*Sc\b|\bBachelor of Science\b", "B.Sc"),
    (r"\bM\.?\s*Sc\b|\bMaster of Science\b", "M.Sc"),
    (r"\bB\.?\s*Com\b|\bBachelor of Commerce\b", "B.Com"),
]
PLACE_PATTERNS = [
    r"\bPorur\s*,?\s*Chennai\b",
    r"\bChennai\s*,?\s*Porur\b",
    r"\bPorur\s+Chennai\b",
    r"\bChennai\s+Porur\b",
    r"\b[A-Z][A-Za-z .-]{2,35}\s*,\s*(?:Chennai|Bengaluru|Bangalore|Coimbatore|Hyderabad|Pune|Mumbai|Delhi)\b",
    r"\b(?:Chennai|Porur|Coimbatore|Bengaluru|Bangalore|Hyderabad|Pune|Mumbai|Delhi|Madurai|Trichy|Salem|Vellore)\b",
]

COMMON_DEGREE_OPTIONS = ["B.Tech", "B.E.", "B.Sc", "Diploma", "M.Tech", "M.E.", "M.Sc", "BCA", "MCA", "MBA", "B.Com"]

app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY", "change-this-hr-portal-secret")


def is_markdown_table_line(line):
    stripped = line.strip()
    return stripped.startswith("|") and stripped.endswith("|") and stripped.count("|") >= 2


def is_markdown_separator(line):
    cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
    return bool(cells) and all(re.fullmatch(r":?-{3,}:?", cell or "") for cell in cells)


def render_markdown_table(lines):
    rows = [[cell.strip() for cell in line.strip().strip("|").split("|")] for line in lines]
    has_header = len(rows) > 1 and is_markdown_separator(lines[1])
    header = rows[0] if has_header else []
    body = rows[2:] if has_header else rows
    html = ['<div class="question-table-wrap"><table class="question-data-table">']
    if header:
        html.append("<thead><tr>")
        html.extend(f"<th>{escape(cell)}</th>" for cell in header)
        html.append("</tr></thead>")
    html.append("<tbody>")
    for row in body:
        html.append("<tr>")
        html.extend(f"<td>{escape(cell)}</td>" for cell in row)
        html.append("</tr>")
    html.append("</tbody></table></div>")
    return "".join(html)


def question_content_html(value):
    lines = str(value or "").splitlines()
    html = []
    paragraph = []

    def flush_paragraph():
        if paragraph:
            html.append(f"<p>{'<br>'.join(escape(line) for line in paragraph)}</p>")
            paragraph.clear()

    index = 0
    while index < len(lines):
        line = lines[index]
        image_match = re.fullmatch(r"\[\[image:(.+?)\]\]", line.strip())
        if image_match:
            flush_paragraph()
            src = image_match.group(1).strip()
            if src.startswith("/static/"):
                html.append(f'<img class="question-preview-image" src="{escape(src)}" alt="Question reference image">')
            index += 1
            continue
        if is_markdown_table_line(line):
            flush_paragraph()
            table_lines = [] 
            while index < len(lines) and is_markdown_table_line(lines[index]):
                table_lines.append(lines[index])
                index += 1
            html.append(render_markdown_table(table_lines))
            continue
        if line.strip():
            paragraph.append(line)
        else:
            flush_paragraph()
        index += 1
    flush_paragraph()
    return Markup("".join(html))


app.jinja_env.filters["question_content"] = question_content_html


def mask_dsn_password(dsn):
    parsed = urlsplit(dsn)
    if not parsed.password:
        return dsn
    netloc = f"{parsed.username}:***@{parsed.hostname}"
    if parsed.port:
        netloc += f":{parsed.port}"
    return urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment))


def get_db():
    return psycopg.connect(DATABASE_URL, row_factory=dict_row, connect_timeout=5)


def update_env_file(updates):
    lines = []
    seen = set()
    if ENV_PATH.exists():
        lines = ENV_PATH.read_text(encoding="utf-8", errors="ignore").splitlines()
    updated_lines = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in line:
            updated_lines.append(line)
            continue
        key, _ = line.split("=", 1)
        key = key.strip()
        if key in updates:
            updated_lines.append(f"{key}={updates[key]}")
            seen.add(key)
        else:
            updated_lines.append(line)
    for key, value in updates.items():
        if key not in seen:
            updated_lines.append(f"{key}={value}")
    ENV_PATH.write_text("\n".join(updated_lines).rstrip() + "\n", encoding="utf-8")


def apply_smtp_settings(settings):
    global SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD, SMTP_FROM
    SMTP_HOST = settings["SMTP_HOST"].strip()
    SMTP_PORT = int(settings["SMTP_PORT"] or "587")
    SMTP_USER = settings["SMTP_USER"].strip()
    SMTP_PASSWORD = settings["SMTP_PASSWORD"].replace(" ", "").strip()
    SMTP_FROM = settings["SMTP_FROM"].strip() or SMTP_USER


@app.errorhandler(psycopg.OperationalError)
def database_connection_error(error):
    return render_template(
        "database_error.html",
        company_name=COMPANY_NAME,
        db_label=mask_dsn_password(DATABASE_URL),
        error=str(error),
    ), 503


def require_login(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("hr_logged_in"):
            return redirect(url_for("login", next=request.path))
        return view(*args, **kwargs)

    return wrapped


def normalize_tab_permissions(value, is_admin=False):
    if is_admin:
        return ALL_PORTAL_TAB_KEYS[:]
    if not value:
        return DEFAULT_HR_TABS[:]
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            value = [item.strip() for item in value.split(",") if item.strip()]
    allowed = [item for item in value if item in ALL_PORTAL_TAB_KEYS]
    if "roles" in allowed or "question_bank" in allowed:
        for added_tab in ("interview_timings", "proctored_settings"):
            if added_tab not in allowed:
                allowed.append(added_tab)
    if "candidates" in allowed and "candidate_approval" not in allowed:
        allowed.append("candidate_approval")
    return allowed or DEFAULT_HR_TABS[:]


def user_can_access(tab_key):
    if session.get("hr_is_admin"):
        return True
    permissions = session.get("hr_tab_permissions") or []
    if tab_key in permissions:
        return True
    if tab_key in {"interview_timings", "proctored_settings"} and (
        "roles" in permissions or "question_bank" in permissions
    ):
        return True
    if tab_key == "candidate_approval" and "candidates" in permissions:
        return True
    return False


def first_allowed_endpoint():
    for tab in PORTAL_TABS:
        if user_can_access(tab["key"]):
            return tab["endpoint"]
    return "logout"


def require_tab(tab_key):
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not session.get("hr_logged_in"):
                return redirect(url_for("login", next=request.path))
            if not user_can_access(tab_key):
                flash("You do not have access to that HR portal tab.", "error")
                return redirect(url_for(first_allowed_endpoint()))
            return view(*args, **kwargs)

        return wrapped

    return decorator


def require_admin(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("hr_logged_in"):
            return redirect(url_for("login", next=request.path))
        if not session.get("hr_is_admin"):
            flash("Only the main HR admin can manage portal users.", "error")
            return redirect(url_for("dashboard"))
        return view(*args, **kwargs)

    return wrapped


@app.context_processor
def inject_access_helpers():
    return {
        "portal_tabs": PORTAL_TABS,
        "admin_tabs": ADMIN_TABS,
        "user_can_access": user_can_access,
        "first_allowed_endpoint": first_allowed_endpoint,
        "format_degree_list": format_degree_list,
        "format_question_sets": format_question_sets,
    }


def ensure_hr_user_table(conn):
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS hr_portal_users (
            user_id SERIAL PRIMARY KEY,
            username TEXT NOT NULL UNIQUE,
            email TEXT NOT NULL UNIQUE,
            full_name TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                is_admin BOOLEAN NOT NULL DEFAULT FALSE,
                tab_permissions JSONB NOT NULL DEFAULT '[]'::jsonb,
                active BOOLEAN NOT NULL DEFAULT TRUE,
            must_change_password BOOLEAN NOT NULL DEFAULT TRUE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    ensure_column(conn, "hr_portal_users", "tab_permissions", "JSONB NOT NULL DEFAULT '[]'::jsonb")
    conn.execute(
        """
        UPDATE hr_portal_users
        SET tab_permissions = %s
        WHERE is_admin = FALSE AND (tab_permissions IS NULL OR tab_permissions = '[]'::jsonb)
        """,
        (Jsonb(DEFAULT_HR_TABS),),
    )
    conn.execute(
        """
        UPDATE hr_portal_users
        SET tab_permissions = %s
        WHERE is_admin = TRUE
        """,
        (Jsonb(ALL_PORTAL_TAB_KEYS),),
    )
    admin = conn.execute("SELECT 1 FROM hr_portal_users WHERE username = %s", (HR_USERNAME,)).fetchone()
    if not admin:
        default_email = os.getenv("HR_EMAIL", f"{HR_USERNAME}@localhost").strip()
        conn.execute(
            """
            INSERT INTO hr_portal_users
                (username, email, full_name, password_hash, is_admin, tab_permissions, active, must_change_password)
            VALUES (%s, %s, %s, %s, TRUE, %s, TRUE, FALSE)
            ON CONFLICT (username) DO NOTHING
            """,
            (HR_USERNAME, default_email, "Main HR Admin", HR_PASSWORD_HASH, Jsonb(ALL_PORTAL_TAB_KEYS)),
        )


def ensure_column(conn, table_name, column_name, column_definition):
    row = conn.execute(
        """
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = %s AND column_name = %s
        """,
        (table_name, column_name),
    ).fetchone()
    if not row:
        conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_definition}")


def json_safe(value):
    return json.loads(json.dumps(value, default=str))


def ensure_recycle_bin_table(conn):
    ensure_hr_user_table(conn)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS recycle_bin (
            recycle_id SERIAL PRIMARY KEY,
            item_type TEXT NOT NULL,
            item_id TEXT NOT NULL,
            display_name TEXT NOT NULL,
            snapshot JSONB NOT NULL,
            deleted_by TEXT,
            deleted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            purge_after TIMESTAMPTZ NOT NULL
        )
        """
    )
    ensure_column(conn, "hr_portal_users", "deleted_at", "TIMESTAMPTZ")
    ensure_column(conn, "hr_portal_users", "deleted_by", "TEXT")
    ensure_column(conn, "roles", "deleted_at", "TIMESTAMPTZ")
    ensure_column(conn, "roles", "deleted_by", "TEXT")
    ensure_column(conn, "question_bank", "deleted_at", "TIMESTAMPTZ")
    ensure_column(conn, "question_bank", "deleted_by", "TEXT")
    ensure_column(conn, "interviews", "deleted_at", "TIMESTAMPTZ")
    ensure_column(conn, "interviews", "deleted_by", "TEXT")


def purge_expired_recycle_bin(conn):
    ensure_recycle_bin_table(conn)
    conn.execute("DELETE FROM recycle_bin WHERE purge_after <= now()")


def add_to_recycle_bin(conn, item_type, item_id, display_name, snapshot):
    ensure_recycle_bin_table(conn)
    conn.execute(
        """
        INSERT INTO recycle_bin (item_type, item_id, display_name, snapshot, deleted_by, purge_after)
        VALUES (%s, %s, %s, %s, %s, now() + interval '1 month')
        """,
        (
            item_type,
            str(item_id),
            display_name or f"{item_type} {item_id}",
            Jsonb(json_safe(snapshot)),
            session.get("hr_username", ""),
        ),
    )


def restore_recycle_item(conn, recycle_id):
    ensure_recycle_bin_table(conn)
    item = conn.execute("SELECT * FROM recycle_bin WHERE recycle_id = %s", (recycle_id,)).fetchone()
    if not item:
        return None, "Archive item was not found."

    item_type = item["item_type"]
    item_id = item["item_id"]
    snapshot = item.get("snapshot") or {}
    if item_type == "User":
        conn.execute(
            """
            UPDATE hr_portal_users
            SET deleted_at = NULL, deleted_by = NULL, active = TRUE, updated_at = now()
            WHERE user_id = %s
            """,
            (int(item_id),),
        )
    elif item_type == "Role":
        role_slug = (snapshot.get("role") or {}).get("role_slug", "")
        conn.execute(
            "UPDATE roles SET deleted_at = NULL, deleted_by = NULL WHERE role_id = %s",
            (int(item_id),),
        )
        if role_slug:
            conn.execute(
                """
                UPDATE question_bank
                SET deleted_at = NULL, deleted_by = NULL, updated_at = now()
                WHERE role_slug = %s
                """,
                (role_slug,),
            )
    elif item_type == "Question":
        was_active = bool(snapshot.get("active", True))
        conn.execute(
            """
            UPDATE question_bank
            SET deleted_at = NULL, deleted_by = NULL, active = %s, updated_at = now()
            WHERE question_id = %s
            """,
            (was_active, int(item_id)),
        )
    elif item_type == "Candidate":
        conn.execute(
            "UPDATE interviews SET deleted_at = NULL, deleted_by = NULL WHERE interview_id = %s",
            (item_id,),
        )
    else:
        return None, f"Restore is not available for {item_type}."

    conn.execute("DELETE FROM recycle_bin WHERE recycle_id = %s", (recycle_id,))
    return item, ""


def ensure_candidate_review_columns(conn):
    ensure_column(conn, "users", "candidate_location", "TEXT")
    ensure_column(conn, "users", "candidate_degree", "TEXT")
    ensure_column(conn, "interviews", "reviewer_note", "TEXT")
    ensure_column(conn, "interviews", "ai_interview_report_path", "TEXT")
    ensure_column(conn, "interviews", "deleted_at", "TIMESTAMPTZ")
    ensure_column(conn, "interviews", "deleted_by", "TEXT")
    ensure_column(conn, "interviews", "interview_started_at", "TIMESTAMPTZ")
    ensure_column(conn, "interviews", "interview_completed_at", "TIMESTAMPTZ")
    ensure_column(conn, "interviews", "last_activity_at", "TIMESTAMPTZ")
    ensure_column(conn, "interviews", "current_section", "TEXT")
    ensure_column(conn, "interviews", "current_question_number", "INTEGER")
    ensure_column(conn, "interviews", "current_question_text", "TEXT")
    ensure_column(conn, "interviews", "proctoring_violations", "JSONB DEFAULT '[]'::jsonb")
    ensure_column(conn, "interviews", "warning_count", "INTEGER DEFAULT 0")


def ensure_candidate_approval_table(conn):
    ensure_candidate_review_columns(conn)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS candidate_approvals (
            approval_id SERIAL PRIMARY KEY,
            interview_id TEXT NOT NULL UNIQUE REFERENCES interviews(interview_id) ON DELETE CASCADE,
            current_stage TEXT NOT NULL DEFAULT 'TL',
            tl_status TEXT NOT NULL DEFAULT 'Pending',
            tl_note TEXT,
            tl_visible_to_hr BOOLEAN NOT NULL DEFAULT TRUE,
            tl_visible_to_md BOOLEAN NOT NULL DEFAULT TRUE,
            tl_approved_by TEXT,
            tl_approved_at TIMESTAMPTZ,
            hr_status TEXT NOT NULL DEFAULT 'Waiting',
            hr_note TEXT,
            hr_visible_to_md BOOLEAN NOT NULL DEFAULT TRUE,
            hr_approved_by TEXT,
            hr_approved_at TIMESTAMPTZ,
            md_status TEXT NOT NULL DEFAULT 'Waiting',
            md_note TEXT,
            md_approved_by TEXT,
            md_approved_at TIMESTAMPTZ,
            final_status TEXT NOT NULL DEFAULT 'In Progress',
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )


def ensure_candidate_approval_record(conn, interview_id):
    ensure_candidate_approval_table(conn)
    conn.execute(
        """
        INSERT INTO candidate_approvals (interview_id)
        SELECT interview_id
        FROM interviews
        WHERE interview_id = %s
          AND deleted_at IS NULL
        ON CONFLICT (interview_id) DO NOTHING
        """,
        (interview_id,),
    )


def ensure_role_eligibility_columns(conn):
    ensure_column(conn, "roles", "allowed_degrees", "TEXT")
    ensure_column(conn, "roles", "allowed_question_sets", "TEXT")
    ensure_column(conn, "roles", "aptitude_enabled", "BOOLEAN DEFAULT TRUE")
    ensure_column(conn, "roles", "programming_enabled", "BOOLEAN DEFAULT TRUE")
    ensure_column(conn, "roles", "ai_interview_enabled", "BOOLEAN DEFAULT TRUE")
    ensure_column(conn, "roles", "aptitude_minutes", "INTEGER DEFAULT 20")
    ensure_column(conn, "roles", "programming_minutes", "INTEGER DEFAULT 20")
    ensure_column(conn, "roles", "ai_interview_minutes", "INTEGER DEFAULT 25")
    ensure_column(conn, "roles", "ai_interview_max_questions", "INTEGER DEFAULT 15")
    ensure_column(conn, "roles", "total_paper_marks", "REAL DEFAULT 0")
    ensure_column(conn, "roles", "shortlist_min_marks", "REAL DEFAULT 0")
    ensure_column(conn, "interviews", "ai_interview_report_path", "TEXT")
    ensure_column(conn, "question_bank", "question_set", "TEXT NOT NULL DEFAULT 'Set 1'")
    conn.execute(
        """
        UPDATE question_bank
        SET question_set = CASE
            WHEN question_code ILIKE '%set5%' THEN 'Set 5'
            WHEN question_set IS NULL OR btrim(question_set) = '' THEN 'Set 1'
            ELSE question_set
        END
        """
    )


def ensure_proctoring_settings_table(conn):
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS proctoring_settings (
            settings_id INTEGER PRIMARY KEY DEFAULT 1,
            protected_test_enabled BOOLEAN NOT NULL DEFAULT TRUE,
            tab_switch_enabled BOOLEAN NOT NULL DEFAULT TRUE,
            focus_warning_enabled BOOLEAN NOT NULL DEFAULT TRUE,
            camera_warning_enabled BOOLEAN NOT NULL DEFAULT TRUE,
            multiple_face_warning_enabled BOOLEAN NOT NULL DEFAULT TRUE,
            aptitude_round_enabled BOOLEAN NOT NULL DEFAULT TRUE,
            programming_round_enabled BOOLEAN NOT NULL DEFAULT TRUE,
            ai_interview_round_enabled BOOLEAN NOT NULL DEFAULT TRUE,
            tab_switch_limit INTEGER NOT NULL DEFAULT 5,
            warning_limit INTEGER NOT NULL DEFAULT 10,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    ensure_column(conn, "proctoring_settings", "protected_test_enabled", "BOOLEAN NOT NULL DEFAULT TRUE")
    ensure_column(conn, "proctoring_settings", "tab_switch_enabled", "BOOLEAN NOT NULL DEFAULT TRUE")
    ensure_column(conn, "proctoring_settings", "focus_warning_enabled", "BOOLEAN NOT NULL DEFAULT TRUE")
    ensure_column(conn, "proctoring_settings", "camera_warning_enabled", "BOOLEAN NOT NULL DEFAULT TRUE")
    ensure_column(conn, "proctoring_settings", "multiple_face_warning_enabled", "BOOLEAN NOT NULL DEFAULT TRUE")
    ensure_column(conn, "proctoring_settings", "aptitude_round_enabled", "BOOLEAN NOT NULL DEFAULT TRUE")
    ensure_column(conn, "proctoring_settings", "programming_round_enabled", "BOOLEAN NOT NULL DEFAULT TRUE")
    ensure_column(conn, "proctoring_settings", "ai_interview_round_enabled", "BOOLEAN NOT NULL DEFAULT TRUE")
    ensure_column(conn, "proctoring_settings", "tab_switch_limit", "INTEGER NOT NULL DEFAULT 5")
    ensure_column(conn, "proctoring_settings", "warning_limit", "INTEGER NOT NULL DEFAULT 10")
    ensure_column(conn, "proctoring_settings", "updated_at", "TIMESTAMPTZ NOT NULL DEFAULT now()")
    conn.execute(
        """
        INSERT INTO proctoring_settings (settings_id)
        VALUES (1)
        ON CONFLICT (settings_id) DO NOTHING
        """
    )


def fetch_proctoring_settings(conn):
    ensure_proctoring_settings_table(conn)
    return conn.execute("SELECT * FROM proctoring_settings WHERE settings_id = 1").fetchone()


def send_hr_access_email(user, password):
    if not all([SMTP_HOST, SMTP_USER, SMTP_PASSWORD, SMTP_FROM]):
        return {"sent": False, "status": "not_configured", "error": "SMTP settings are incomplete."}

    login_url = HR_PORTAL_URL or request.url_root.rstrip("/")
    message = EmailMessage()
    message["Subject"] = f"{COMPANY_NAME} HR Portal Access"
    message["From"] = SMTP_FROM
    message["To"] = user["email"]
    message.set_content(
        "\n".join(
            [
                f"Hello {user['full_name']},",
                "",
                f"You have been given access to the {COMPANY_NAME} HR Portal.",
                f"Login URL: {login_url}",
                f"Username: {user['username']}",
                f"Password: {password}",
                "",
                "Please sign in and keep this access secure.",
            ]
        )
    )

    with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=15) as server:
        server.starttls()
        server.login(SMTP_USER, SMTP_PASSWORD)
        server.send_message(message)
    return {"sent": True, "status": "sent", "error": ""}


def send_candidate_shortlist_email(candidate):
    if not all([SMTP_HOST, SMTP_USER, SMTP_PASSWORD, SMTP_FROM]):
        return {"sent": False, "status": "not_configured", "error": "SMTP settings are incomplete."}

    message = EmailMessage()
    message["Subject"] = f"Shortlisted for Second Round Technical Interview - {COMPANY_NAME}"
    message["From"] = SMTP_FROM
    message["To"] = candidate["email"]
    message.set_content(
        "\n".join(
            [
                f"Dear {candidate['name']},",
                "",
                f"Greetings from {COMPANY_NAME}.",
                "",
                "We are pleased to inform you that you have been shortlisted based on your interview assessment.",
                f"You have been selected for the second round technical interview for the {candidate['role_name']} role.",
                "",
                "Our HR team will contact you shortly with the schedule and further details for the technical round.",
                "",
                "Please keep your phone and email available for communication.",
                "",
                "Congratulations, and we wish you the best for the next round.",
                "",
                "Regards,",
                "HR Team",
                COMPANY_NAME,
            ]
        )
    )

    with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=15) as server:
        server.starttls()
        server.login(SMTP_USER, SMTP_PASSWORD)
        server.send_message(message)
    return {"sent": True, "status": "sent", "error": ""}


def send_candidate_approval_email(candidate, stage_label, subject_status, lines, attendance_date=""):
    if not all([SMTP_HOST, SMTP_USER, SMTP_PASSWORD, SMTP_FROM]):
        return {"sent": False, "status": "not_configured", "error": "SMTP settings are incomplete."}

    logo_path = BASE_DIR / "static" / "images" / "wittmann-logo-hq.png"
    logo_cid = make_msgid(domain="wittmann.local")
    attendance_line = f"Please come on: {attendance_date}" if attendance_date else "HR will confirm the attendance date shortly."
    message = EmailMessage()
    message["Subject"] = f"{subject_status} - {COMPANY_NAME}"
    message["From"] = SMTP_FROM
    message["To"] = candidate["email"]
    text_lines = [
        f"Dear {candidate['name']},",
        "",
        f"Greetings from {COMPANY_NAME}.",
        "",
        *lines,
        "",
        attendance_line,
        f"Stage: {stage_label}",
        f"Role: {candidate['role_name']}",
        "",
        "Please keep your phone and email available for further communication.",
        "",
        "Regards,",
        "HR Team",
        COMPANY_NAME,
    ]
    message.set_content("\n".join(text_lines))

    html_lines = "".join(f"<p>{escape(line)}</p>" for line in lines)
    logo_html = f'<p><img src="cid:{logo_cid[1:-1]}" alt="WITTMANN logo" style="height:54px;width:auto;"></p>' if logo_path.exists() else ""
    message.add_alternative(
        f"""
        <html>
          <body style="font-family:Segoe UI,Arial,sans-serif;color:#101828;line-height:1.55;">
            <p>Dear {escape(candidate['name'])},</p>
            <p>Greetings from {escape(COMPANY_NAME)}.</p>
            {html_lines}
            <p><strong>{escape(attendance_line)}</strong></p>
            <p><strong>Stage:</strong> {escape(stage_label)}<br>
               <strong>Role:</strong> {escape(candidate['role_name'])}</p>
            <p>Please keep your phone and email available for further communication.</p>
            <p>Regards,<br>HR Team<br>{escape(COMPANY_NAME)}</p>
            {logo_html}
          </body>
        </html>
        """,
        subtype="html",
    )
    if logo_path.exists():
        with logo_path.open("rb") as logo_file:
            message.get_payload()[1].add_related(
                logo_file.read(),
                maintype="image",
                subtype="png",
                cid=logo_cid,
            )

    with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=15) as server:
        server.starttls()
        server.login(SMTP_USER, SMTP_PASSWORD)
        server.send_message(message)
    return {"sent": True, "status": "sent", "error": ""}


def friendly_smtp_error(error):
    message = str(error)
    lowered = message.lower()
    if "username and password not accepted" in lowered or "badcredentials" in lowered:
        return "Gmail rejected the SMTP login. Use a Google App Password, not the normal Gmail password, and make sure SMTP User and From Email are the same Gmail account."
    if "smtp settings are incomplete" in lowered:
        return "SMTP settings are incomplete. Open SMTP Settings and fill host, port, user, app password, and from email."
    if "authentication" in lowered or "authenticate" in lowered:
        return "SMTP authentication failed. Check the email address and app password in SMTP Settings."
    return f"Email could not be sent. Check SMTP Settings. Details: {message}"


def safe_project_file(path, allowed_root):
    if not path:
        return None
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = (MAIN_PROJECT_DIR / candidate).resolve()
    else:
        candidate = candidate.resolve()
    try:
        candidate.relative_to(allowed_root)
    except ValueError:
        return None
    return candidate if candidate.exists() else None


def clean_text(value):
    return re.sub(r"\s+", " ", value or "").strip()


def clean_minutes(value, default=20):
    try:
        return min(max(int(value or default), 1), 180)
    except (TypeError, ValueError):
        return default


def clean_limit(value, default=10):
    try:
        return min(max(int(value or default), 1), 100)
    except (TypeError, ValueError):
        return default


def clean_mark_value(value, default=0):
    try:
        return max(float(value or default), 0)
    except (TypeError, ValueError):
        return default


@lru_cache(maxsize=512)
def extract_file_text(path_text):
    path = Path(path_text)
    suffix = path.suffix.lower()
    try:
        if suffix in {".txt", ".csv"}:
            return path.read_text(encoding="utf-8", errors="ignore")
        if suffix == ".pdf":
            try:
                from pypdf import PdfReader
            except ImportError:
                return ""
            reader = PdfReader(str(path))
            return "\n".join(page.extract_text() or "" for page in reader.pages[:5])
        if suffix == ".docx":
            try:
                from docx import Document
            except ImportError:
                return ""
            document = Document(str(path))
            return "\n".join(paragraph.text for paragraph in document.paragraphs)
    except Exception:
        return ""
    return ""


def extract_place(text):
    for pattern in PLACE_PATTERNS:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            return clean_text(match.group(0)).title()
    label_match = re.search(
        r"(?:current\s+location|location|address|place)\s*[:\-]\s*([^\n\r]{3,80})",
        text,
        flags=re.IGNORECASE,
    )
    return clean_text(label_match.group(1)).title() if label_match else "-"


def extract_degree(text):
    found = []
    for pattern, label in DEGREE_PATTERNS:
        if re.search(pattern, text, flags=re.IGNORECASE) and label not in found:
            found.append(label)
    return ", ".join(found[:3]) if found else "-"


def extract_experience_level(text):
    lowered = text.lower()
    if re.search(r"\bfresher\b|\bfresh graduate\b|\bno experience\b", lowered):
        return "Fresher"
    match = re.search(r"(\d+(?:\.\d+)?)\s*(?:\+?\s*)?(years?|yrs?)\b.{0,25}\bexperience\b", lowered)
    if not match:
        match = re.search(r"\bexperience\b.{0,25}(\d+(?:\.\d+)?)\s*(?:\+?\s*)?(years?|yrs?)\b", lowered)
    if match:
        years = match.group(1)
        return f"Experience ({years} years)"
    if re.search(r"(\d+)\s*(months?|mos?)\b.{0,25}\bexperience\b", lowered):
        return "Experience"
    return "-"


def limit_words(text, max_words=MAX_REVIEW_NOTE_WORDS):
    words = clean_text(text).split()
    return " ".join(words[:max_words])


def enrich_candidate_reports(reports):
    for report in reports:
        resume_path = safe_project_file(report.get("resume_path") or "", RESUME_DIR)
        report_path = safe_project_file(report.get("report_path") or "", REPORT_DIR)
        resume_text = extract_file_text(str(resume_path)) if resume_path else ""
        report_text = extract_file_text(str(report_path)) if report_path else ""
        combined_text = "\n".join([resume_text, report_text])
        report["place"] = clean_text(report.get("candidate_location")) or extract_place(combined_text)
        report["degree"] = clean_text(report.get("candidate_degree")) or extract_degree(combined_text)
        report["experience_level"] = extract_experience_level(combined_text)
        report["reviewer_note"] = report.get("reviewer_note") or ""
    return reports


def fetch_dashboard_stats():
    with get_db() as conn:
        ensure_candidate_review_columns(conn)
        stats = conn.execute(
            """
            SELECT
                COUNT(*) AS total_interviews,
                COUNT(*) FILTER (WHERE i.status = 'Completed') AS completed_interviews,
                COUNT(*) FILTER (WHERE i.shortlist_status = 'Shortlisted') AS shortlisted,
                ROUND(COALESCE(AVG(i.total_score), 0)::numeric, 2) AS average_score
            FROM interviews i
            """
        ).fetchone()
        role_rows = conn.execute(
            """
            SELECT r.role_name, COUNT(i.interview_id) AS total,
                   COUNT(*) FILTER (WHERE i.shortlist_status = 'Shortlisted') AS shortlisted
            FROM roles r
            LEFT JOIN interviews i ON i.role_id = r.role_id
            GROUP BY r.role_name
            ORDER BY r.role_name
            """
        ).fetchall()
        recent = fetch_reports(conn, limit=8)
    return stats, role_rows, recent


def fetch_reports(conn, status="", role_id="", search="", limit=None):
    sync_completed_interviews(conn)
    ensure_candidate_review_columns(conn)
    filters = ["i.deleted_at IS NULL"]
    params = []
    if status:
        if status in {"In Progress", "Completed"}:
            if status == "In Progress":
                filters.append("i.status IN ('In Progress', 'Started')")
            else:
                filters.append("i.status = %s")
                params.append(status)
        else:
            filters.append("i.shortlist_status = %s")
            params.append(status)
    if role_id:
        filters.append("i.role_id = %s")
        params.append(int(role_id))
    if search:
        filters.append("(u.name ILIKE %s OR u.email ILIKE %s OR u.phone ILIKE %s)")
        like = f"%{search}%"
        params.extend([like, like, like])
    limit_sql = "LIMIT %s" if limit else ""
    if limit:
        params.append(limit)
    return conn.execute(
        f"""
        SELECT i.interview_id, i.date, i.total_score, i.status, i.shortlist_status,
               i.shortlist_reason, i.report_path, i.ai_interview_report_path, i.ai_interview_audio_path, i.reviewer_note,
               i.interview_started_at, i.interview_completed_at, i.last_activity_at,
               i.current_section, i.current_question_number, i.current_question_text,
               i.warning_count, i.proctoring_violations,
               u.name, u.email, u.phone, u.resume_path, u.candidate_location, u.candidate_degree,
               r.role_id, r.role_name
        FROM interviews i
        JOIN users u ON u.user_id = i.user_id
        JOIN roles r ON r.role_id = i.role_id
        WHERE {" AND ".join(filters)}
        ORDER BY COALESCE(i.last_activity_at, i.interview_completed_at, i.interview_started_at, i.date) DESC
        {limit_sql}
        """,
        tuple(params),
    ).fetchall()


def fetch_report_detail(conn, interview_id):
    return conn.execute(
        """
        SELECT i.interview_id, i.date, i.total_score, i.status, i.shortlist_status,
               i.shortlist_reason, i.report_path, i.ai_interview_report_path, i.ai_interview_audio_path, i.reviewer_note,
               i.interview_started_at, i.interview_completed_at, i.last_activity_at,
               i.current_section, i.current_question_number, i.current_question_text,
               i.warning_count, i.proctoring_violations,
               u.name, u.email, u.phone, u.resume_path, u.candidate_location, u.candidate_degree,
               r.role_id, r.role_name
        FROM interviews i
        JOIN users u ON u.user_id = i.user_id
        JOIN roles r ON r.role_id = i.role_id
        WHERE i.interview_id = %s
        """,
        (interview_id,),
    ).fetchone()


def safe_number(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def fetch_mark_splitup(conn, interview_id):
    proc_settings = fetch_proctoring_settings(conn)
    global_ai_enabled = proc_settings.get("ai_interview_round_enabled", True) if proc_settings else True

    interview_info = conn.execute(
        """
        SELECT r.ai_interview_enabled
        FROM interviews i
        JOIN roles r ON r.role_id = i.role_id
        WHERE i.interview_id::text = %s::text
        """,
        (str(interview_id),),
    ).fetchone()
    role_ai_enabled = interview_info.get("ai_interview_enabled", True) if interview_info else True
    ai_enabled = global_ai_enabled and role_ai_enabled

    rows = conn.execute(
        """
        SELECT iq.display_order, iq.question_key, iq.question_snapshot_json,
               ca.answer_text, ca.ai_score, ca.ai_feedback
        FROM interview_questions iq
        LEFT JOIN candidate_answers ca
          ON ca.interview_id::text = iq.interview_id::text
         AND ca.question_id = iq.question_key
        WHERE iq.interview_id::text = %s::text
        ORDER BY iq.display_order
        """,
        (str(interview_id),),
    ).fetchall()
    splitup = []
    total_marks = 0.0
    earned_marks_total = 0.0
    for index, row in enumerate(rows, start=1):
        snapshot = row.get("question_snapshot_json") or {}
        if isinstance(snapshot, str):
            try:
                snapshot = json.loads(snapshot)
            except json.JSONDecodeError:
                snapshot = {}
        section = snapshot.get("category") or snapshot.get("section") or "-"
        if not ai_enabled and section.strip().lower() in {"ai hr interview", "ai interview", "ai hr", "ai"}:
            continue
        marks = safe_number(snapshot.get("marks"))
        score_percent = safe_number(row.get("ai_score"))
        earned_marks = round((marks * score_percent) / 100, 2) if marks else 0.0
        total_marks += marks
        earned_marks_total += earned_marks
        splitup.append(
            {
                "number": row.get("display_order") or index,
                "question_key": row.get("question_key") or snapshot.get("id") or "",
                "section": section,
                "question_set": snapshot.get("set") or snapshot.get("question_set") or "-",
                "topic": snapshot.get("topic") or "-",
                "difficulty": snapshot.get("difficulty") or "-",
                "question": snapshot.get("question") or snapshot.get("question_text") or "-",
                "correct_answer": snapshot.get("correct_answer") or "-",
                "candidate_answer": row.get("answer_text") or "-",
                "feedback": row.get("ai_feedback") or "-",
                "marks": round(marks, 2),
                "score_percent": round(score_percent, 2),
                "earned_marks": earned_marks,
            }
        )

    if ai_enabled:
        ai_turns = conn.execute(
            """
            SELECT turn_id, question_number, question_text, candidate_answer, answer_seconds
            FROM ai_interview_turns
            WHERE interview_id::text = %s::text
            ORDER BY question_number, turn_id
            """,
            (str(interview_id),),
        ).fetchall()
        if ai_turns:
            for turn in ai_turns:
                display_num = len(splitup) + 1
                earned = 5.0 if turn.get("candidate_answer") else 0.0
                total_marks += 5.0
                earned_marks_total += earned
                splitup.append(
                    {
                        "number": display_num,
                        "question_key": f"AI-TURN-{turn.get('turn_id')}",
                        "section": "AI Interview Round",
                        "question_set": "AI Interview Round",
                        "topic": "AI Interview Evaluation & Communication",
                        "difficulty": "Medium",
                        "question": turn.get("question_text") or "-",
                        "correct_answer": "Model Answer / AI Evaluation Criteria",
                        "candidate_answer": turn.get("candidate_answer") or "-",
                        "feedback": f"Spoken Response Duration: {round(float(turn.get('answer_seconds') or 0), 1)}s" if turn.get("answer_seconds") else "Completed turn",
                        "marks": 5.0,
                        "score_percent": 100.0 if turn.get("candidate_answer") else 0.0,
                        "earned_marks": earned,
                    }
                )
        else:
            role_row = conn.execute(
                """
                SELECT r.role_slug
                FROM interviews i
                JOIN roles r ON r.role_id = i.role_id
                WHERE i.interview_id::text = %s::text
                """,
                (str(interview_id),),
            ).fetchone()
            if role_row:
                bank_ai_qs = conn.execute(
                    """
                    SELECT question_id, question_code, question_set, topic, difficulty, question_text, correct_answer, marks
                    FROM question_bank
                    WHERE role_slug = %s
                      AND section IN ('AI Interview Round', 'AI HR Interview', 'AI Interview', 'AI HR', 'AI')
                      AND active = TRUE
                      AND deleted_at IS NULL
                    ORDER BY question_id
                    LIMIT 3
                    """,
                    (role_row["role_slug"],),
                ).fetchall()
                for q_row in bank_ai_qs:
                    display_num = len(splitup) + 1
                    q_marks = safe_number(q_row.get("marks") or 5)
                    total_marks += q_marks
                    splitup.append(
                        {
                            "number": display_num,
                            "question_key": q_row.get("question_code") or f"AI-QB-{q_row.get('question_id')}",
                            "section": "AI Interview Round",
                            "question_set": q_row.get("question_set") or "Set 1",
                            "topic": q_row.get("topic") or "AI Interview Evaluation",
                            "difficulty": q_row.get("difficulty") or "Medium",
                            "question": q_row.get("question_text") or "-",
                            "correct_answer": q_row.get("correct_answer") or "-",
                            "candidate_answer": "AI Interview Voice Response Recorded",
                            "feedback": "AI Interview Round response completed.",
                            "marks": round(q_marks, 2),
                            "score_percent": 100.0,
                            "earned_marks": round(q_marks, 2),
                        }
                    )

    total_marks = round(total_marks, 2)
    earned_marks_total = round(earned_marks_total, 2)
    return {
        "questions": splitup,
        "total_marks": total_marks,
        "earned_marks": earned_marks_total,
        "percentage": round((earned_marks_total / total_marks) * 100, 2) if total_marks else 0,
        "ai_interview_enabled": ai_enabled,
    }


def artifact_context(interview_id, artifact_type):
    with get_db() as conn:
        report = fetch_report_detail(conn, interview_id)
    if not report:
        return None, None, None
    if artifact_type in {"report", "ai_interview_report", "ai_interview_audio"}:
        allowed_root = REPORT_DIR
    else:
        allowed_root = RESUME_DIR
    path_key = {
        "report": "report_path",
        "ai_interview_report": "ai_interview_report_path",
        "ai_interview_audio": "ai_interview_audio_path",
        "resume": "resume_path",
    }.get(artifact_type, "resume_path")
    path = safe_project_file(report.get(path_key) or "", allowed_root)
    if not path:
        return report, None, None
    preview_text = ""
    if path.suffix.lower() in {".txt", ".csv", ".docx"}:
      preview_text = extract_file_text(str(path))
    return report, path, preview_text


def parse_cutoff_score(value):
    try:
        cutoff = float(value)
    except (TypeError, ValueError):
        return SHORTLIST_MIN_SCORE
    return max(0, min(1000, cutoff))


def group_reports_by_shortlist(reports, mode="automatic", cutoff_score=None):
    cutoff = parse_cutoff_score(cutoff_score)
    shortlisted = []
    not_shortlisted = []
    for report in reports:
        score = float(report.get("total_score") or 0)
        stored_status = report.get("shortlist_status") or "Pending"
        manually_shortlisted = stored_status == "Shortlisted"
        automatically_shortlisted = stored_status not in {"Rejected", "Needs Review"} and score >= cutoff
        is_shortlisted = automatically_shortlisted if mode == "automatic" else manually_shortlisted
        if is_shortlisted:
            report["display_shortlist_status"] = "Shortlisted"
            report["display_shortlist_reason"] = report.get("shortlist_reason") or (
                f"Candidate met the {cutoff:g} marks benchmark."
                if mode == "automatic"
                else "Candidate was manually approved by HR for the second round."
            )
            shortlisted.append(report)
        else:
            report["display_shortlist_status"] = stored_status if stored_status != "Shortlisted" else "Not Shortlisted"
            report["display_shortlist_reason"] = report.get("shortlist_reason") or (
                f"Candidate did not meet the {cutoff:g} marks benchmark."
                if mode == "automatic"
                else "Waiting for HR manual approval."
            )
            not_shortlisted.append(report)
    return shortlisted, not_shortlisted


def approve_candidates_by_ids(interview_ids):
    clean_ids = [item for item in dict.fromkeys(interview_ids) if item]
    if not clean_ids:
        return {"approved": [], "failed": [("Selection", "Please select at least one candidate.")]}

    approved = []
    failed = []
    placeholders = ", ".join(["%s"] * len(clean_ids))
    with get_db() as conn:
        candidates = conn.execute(
            f"""
            SELECT i.interview_id, i.total_score, u.name, u.email, u.phone, r.role_name
            FROM interviews i
            JOIN users u ON u.user_id = i.user_id
            JOIN roles r ON r.role_id = i.role_id
            WHERE i.interview_id IN ({placeholders})
              AND i.status = 'Completed'
            """,
            tuple(clean_ids),
        ).fetchall()

    candidates_by_id = {str(candidate["interview_id"]): candidate for candidate in candidates}
    for interview_id in clean_ids:
        candidate = candidates_by_id.get(str(interview_id))
        if not candidate:
            failed.append((interview_id, "Candidate interview was not found."))
            continue
        try:
            mail_result = send_candidate_shortlist_email(candidate)
            if not mail_result["sent"]:
                failed.append((candidate["name"], friendly_smtp_error(mail_result["error"])))
                continue
        except Exception as exc:
            failed.append((candidate["name"], friendly_smtp_error(exc)))
            continue
        approved.append(candidate)

    if approved:
        with get_db() as conn:
            for candidate in approved:
                conn.execute(
                    """
                    UPDATE interviews
                    SET shortlist_status = %s,
                        shortlist_reason = %s
                    WHERE interview_id = %s
                    """,
                    (
                        "Shortlisted",
                        f"Approved by HR for second round technical interview. Score: {candidate['total_score']}.",
                        candidate["interview_id"],
                    ),
                )

    return {"approved": approved, "failed": failed}


def sync_completed_interviews(conn):
    conn.execute(
        """
        UPDATE interviews
        SET status = 'Completed',
            interview_completed_at = COALESCE(interview_completed_at, last_activity_at, date, now())
        WHERE status != 'Completed'
          AND deleted_at IS NULL
          AND (
            interview_completed_at IS NOT NULL
            OR interview_id IN (
                SELECT interview_id FROM candidate_answers GROUP BY interview_id HAVING count(*) >= 15
            )
            OR interview_id::text IN (
                SELECT interview_id::text FROM ai_interview_turns GROUP BY interview_id HAVING count(*) >= 1
            )
          )
        """
    )
    conn.execute(
        """
        UPDATE interviews
        SET interview_completed_at = COALESCE(last_activity_at, date, now())
        WHERE status = 'Completed'
          AND interview_completed_at IS NULL
          AND deleted_at IS NULL
        """
    )


def fetch_candidate_approval_rows(conn, selected_interview_id="", search=""):
    sync_completed_interviews(conn)
    ensure_candidate_approval_table(conn)
    if selected_interview_id:
        ensure_candidate_approval_record(conn, selected_interview_id)
    conn.execute(
        """
        INSERT INTO candidate_approvals (interview_id)
        SELECT i.interview_id
        FROM interviews i
        WHERE i.deleted_at IS NULL
          AND i.status = 'Completed'
        ON CONFLICT (interview_id) DO NOTHING
        """
    )
    filters = ["i.deleted_at IS NULL"]
    params = []
    selected_order = "1"
    if selected_interview_id:
        selected_order = "CASE WHEN i.interview_id::text = %s::text THEN 0 ELSE 1 END"
        params.append(str(selected_interview_id))
    if search and search.strip():
        filters.append("(u.name ILIKE %s OR u.email ILIKE %s OR u.phone ILIKE %s OR r.role_name ILIKE %s OR u.candidate_location ILIKE %s)")
        term = f"%{search.strip()}%"
        params.extend([term, term, term, term, term])
    return conn.execute(
        f"""
        SELECT ca.*,
               i.total_score, i.status, i.shortlist_status, i.interview_completed_at,
               i.interview_started_at, i.last_activity_at, i.date, i.report_path,
               i.ai_interview_report_path, i.ai_interview_audio_path,
               i.warning_count, i.proctoring_violations,
               u.name, u.email, u.phone, u.resume_path, u.candidate_location, u.candidate_degree,
               r.role_name
        FROM candidate_approvals ca
        JOIN interviews i ON i.interview_id = ca.interview_id
        JOIN users u ON u.user_id = i.user_id
        JOIN roles r ON r.role_id = i.role_id
        WHERE {" AND ".join(filters)}
        ORDER BY {selected_order},
                 COALESCE(i.interview_completed_at, i.last_activity_at, i.interview_started_at, i.date) DESC NULLS LAST,
                 COALESCE(ca.updated_at, ca.created_at) DESC NULLS LAST
        """,
        tuple(params),
    ).fetchall()


def fetch_candidate_for_approval(conn, interview_id):
    sync_completed_interviews(conn)
    ensure_candidate_approval_record(conn, interview_id)
    return conn.execute(
        """
        SELECT ca.*,
               i.total_score, i.status, i.shortlist_status, i.interview_completed_at, i.report_path,
               i.ai_interview_report_path, i.ai_interview_audio_path,
               i.warning_count, i.proctoring_violations,
               u.name, u.email, u.phone, u.resume_path, u.candidate_location, u.candidate_degree,
               r.role_name
        FROM candidate_approvals ca
        JOIN interviews i ON i.interview_id = ca.interview_id
        JOIN users u ON u.user_id = i.user_id
        JOIN roles r ON r.role_id = i.role_id
        WHERE i.interview_id::text = %s::text
          AND i.deleted_at IS NULL
        """,
        (str(interview_id),),
    ).fetchone()


def approval_mail_content(stage):
    if stage == "TL":
        return (
            "TL Round Approved",
            "Technical Lead Round Approved",
            [
                "Your Technical Lead round has been approved.",
                "Your profile has been forwarded to HR for the next stage of the selection process.",
            ],
        )
    if stage == "HR":
        return (
            "HR Round Approved",
            "HR Round Approved",
            [
                "Your HR round has been approved.",
                "Your profile has been forwarded to the MD final round.",
            ],
        )
    return (
        "Offer Approved",
        "Final Selection and Offer Approved",
        [
            "Congratulations. You have been approved in the MD final round.",
            "The HR team will contact you shortly with the offer details and joining process.",
        ],
    )


def advance_candidate_approval(interview_id, stage, form):
    stage = stage.upper()
    note = limit_words(form.get("note", ""))
    attendance_date = clean_text(form.get("attendance_date", ""))
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", attendance_date):
        return None, "Select the candidate attendance date before approving.", None
    username = session.get("hr_username", "")
    with get_db() as conn:
        candidate = fetch_candidate_for_approval(conn, interview_id)
        if not candidate:
            return None, "Candidate approval record was not found.", None
        if candidate["status"] != "Completed":
            return candidate, "Approval can start only after the candidate completes the test.", None
        if candidate["current_stage"] != stage:
            return candidate, f"This candidate is currently in {candidate['current_stage']} stage.", None

        if stage == "TL":
            conn.execute(
                """
                UPDATE candidate_approvals
                SET current_stage = 'HR',
                    tl_status = 'Approved',
                    tl_note = %s,
                    tl_visible_to_hr = %s,
                    tl_visible_to_md = %s,
                    tl_approved_by = %s,
                    tl_approved_at = now(),
                    hr_status = 'Pending',
                    updated_at = now()
                WHERE interview_id = %s
                """,
                (
                    note,
                    bool(form.get("tl_visible_to_hr", "on")),
                    bool(form.get("tl_visible_to_md", "on")),
                    username,
                    interview_id,
                ),
            )
        elif stage == "HR":
            conn.execute(
                """
                UPDATE candidate_approvals
                SET current_stage = 'MD',
                    hr_status = 'Approved',
                    hr_note = %s,
                    hr_visible_to_md = %s,
                    hr_approved_by = %s,
                    hr_approved_at = now(),
                    md_status = 'Pending',
                    updated_at = now()
                WHERE interview_id = %s
                """,
                (
                    note,
                    bool(form.get("hr_visible_to_md", "on")),
                    username,
                    interview_id,
                ),
            )
        elif stage == "MD":
            conn.execute(
                """
                UPDATE candidate_approvals
                SET current_stage = 'Complete',
                    md_status = 'Approved',
                    md_note = %s,
                    md_approved_by = %s,
                    md_approved_at = now(),
                    final_status = 'Offer Approved',
                    updated_at = now()
                WHERE interview_id = %s
                """,
                (note, username, interview_id),
            )
        else:
            return candidate, "Invalid approval stage.", None

    stage_label, subject_status, mail_lines = approval_mail_content(stage)
    try:
        mail_result = send_candidate_approval_email(candidate, stage_label, subject_status, mail_lines, attendance_date)
    except Exception as exc:
        mail_result = {"sent": False, "error": exc}
    return candidate, "", mail_result


def archive_candidate_by_id(conn, interview_id):
    ensure_candidate_review_columns(conn)
    ensure_recycle_bin_table(conn)
    candidate = conn.execute(
        """
        SELECT i.*, u.name, u.email, u.phone, u.resume_path, u.candidate_location, u.candidate_degree,
               r.role_name, r.role_slug
        FROM interviews i
        JOIN users u ON u.user_id = i.user_id
        JOIN roles r ON r.role_id = i.role_id
        WHERE i.interview_id = %s AND i.deleted_at IS NULL
        """,
        (interview_id,),
    ).fetchone()
    if not candidate:
        return False, "Candidate interview not found."

    answers = conn.execute(
        "SELECT * FROM candidate_answers WHERE interview_id = %s ORDER BY answer_id",
        (interview_id,),
    ).fetchall()
    questions = conn.execute(
        "SELECT * FROM interview_questions WHERE interview_id = %s ORDER BY display_order",
        (interview_id,),
    ).fetchall()
    add_to_recycle_bin(
        conn,
        "Candidate",
        interview_id,
        candidate["name"],
        {
            "candidate": dict(candidate),
            "answers": [dict(answer) for answer in answers],
            "questions": [dict(question) for question in questions],
        },
    )
    conn.execute(
        "UPDATE interviews SET deleted_at = now(), deleted_by = %s WHERE interview_id = %s",
        (session.get("hr_username", ""), interview_id),
    )
    return True, candidate["name"]


DEFAULT_AI_INTERVIEW_QUESTIONS_BY_ROLE = {
    "software-development": [
        ("Please introduce yourself and highlight your core programming language expertise and technical background.", "Professional Introduction & Expertise"),
        ("Walk us through the architecture of a recent complex application or microservice you designed.", "System Design & Architecture"),
        ("How do you apply Object-Oriented Design principles and maintain clean, modular codebase standards?", "Object-Oriented Programming & Clean Code"),
        ("Describe a challenging algorithm or data structure issue you solved and how you optimized runtime performance.", "Algorithms & Data Structures"),
        ("How do you manage version control (Git), branching workflows, and automated CI/CD deployment pipelines?", "DevOps & Version Control"),
        ("What is your approach to writing unit tests, integration tests, and ensuring robust code quality before release?", "Testing & Code Verification"),
        ("How do you optimize SQL database queries, design proper indexes, and resolve database bottlenecks?", "Database Optimization & SQL"),
        ("Explain how you implement API security, token authentication, and protect web applications against vulnerabilities.", "API Security & Web Vulnerabilities"),
        ("Describe your step-by-step process for debugging intermittent crashes or memory leaks in production environments.", "Production Debugging & Troubleshooting"),
        ("Explain a technical trade-off you had to make between meeting a tight deadline and writing perfect code.", "Engineering Trade-offs & Time Management"),
        ("How do you participate in peer code reviews and communicate technical suggestions constructively?", "Code Review & Team Collaboration"),
        ("Which design patterns (e.g., Factory, Singleton, Observer, Strategy) do you use most frequently and why?", "Software Design Patterns"),
        ("Describe your experience building or integrating RESTful APIs, WebSockets, or asynchronous services.", "RESTful APIs & Async Architectures"),
        ("How do you keep your technical skills current with new frameworks, security practices, and industry trends?", "Continuous Learning & Tech Trends"),
        ("Why are you interested in joining Wittmann Portel as a Software Developer, and what are your long-term career goals?", "Career Goals & Alignment"),
    ],
    "automation-testing": [
        ("Please introduce yourself and summarize your hands-on experience in automated test framework development.", "Automation Background & Overview"),
        ("Which test automation frameworks (Selenium, Playwright, Cypress, PyTest) are you most proficient in and why?", "Automation Frameworks & Tools"),
        ("How do you design a scalable Test Automation Framework from scratch using Page Object Model (POM)?", "Framework Design & POM Pattern"),
        ("Explain how you integrate automated test suites into CI/CD pipelines (Jenkins, GitHub Actions, GitLab).", "CI/CD Integration & Test Automation"),
        ("How do you handle dynamic web elements, iframe switches, and explicit/implicit waits in your test scripts?", "Web Element Handling & Waits"),
        ("Describe how you structure, parameterize, and run data-driven automated test scenarios for complex workflows.", "Data-Driven Test Automation"),
        ("Explain your strategy for automating REST API endpoints using RestAssured, Postman, or Python Requests.", "API Test Automation"),
        ("How do you identify and fix flaky automated tests to maintain reliable build status indicators?", "Flaky Test Reduction & Stability"),
        ("Describe your experience executing cross-browser and mobile automation test suites.", "Cross-Browser & Mobile Automation"),
        ("How do you evaluate which manual test cases should be prioritized for automation versus manual execution?", "Automation Scope & Strategy"),
        ("How do you produce comprehensive automated execution reports and communicate test coverage to stakeholders?", "Test Reporting & Coverage Metrics"),
        ("Explain how you leverage parallel execution tools to shrink regression testing turnaround times.", "Parallel Test Execution"),
        ("Describe a critical defect uncovered by your automation suite and how you collaborated with dev leads to resolve it.", "Defect Discovery & Collaboration"),
        ("How do you manage test environment setup, test data creation, and database cleanup routines?", "Test Environment & Data Management"),
        ("Why do you want to work as an Automation Testing Engineer at Wittmann Portel, and what are your technical goals?", "Career Ambitions & Alignment"),
    ],
    "manual-testing": [
        ("Please introduce yourself and describe your experience in manual software testing and quality assurance.", "QA Experience & Overview"),
        ("Explain the key differences between Functional, Regression, Sanity, Smoke, and System testing.", "Testing Types & Methodology"),
        ("How do you analyze Software Requirement Specifications (SRS) to design complete Test Plans and Test Cases?", "Requirements Analysis & Test Planning"),
        ("Describe your defect reporting lifecycle — what details must be included in a clear, actionable bug report?", "Defect Reporting & Jira Lifecycle"),
        ("How do you prioritize test execution when release timelines are compressed by management?", "Test Prioritization & Risk Management"),
        ("Explain Equivalence Partitioning and Boundary Value Analysis test design techniques with real-world examples.", "Test Design Techniques"),
        ("How do you perform manual API testing using tools like Postman, Insomnia, or Swagger UI?", "Manual API Testing & Verification"),
        ("Describe how you isolate and document non-reproducible or intermittent bugs reported in staging/production.", "Intermittent Bug Troubleshooting"),
        ("Explain your experience conducting User Acceptance Testing (UAT) alongside business stakeholders.", "UAT & Stakeholder Collaboration"),
        ("What defect management tools (Jira, Bugzilla, Azure DevOps) have you used to manage software bugs?", "Defect Tracking Tools"),
        ("How do you ensure complete test coverage across multiple web browsers, OS versions, and screen dimensions?", "Compatibility & Platform Testing"),
        ("Describe a scenario where a critical bug reached production and how you conducted post-mortem root cause analysis.", "Production Bug Root Cause Analysis"),
        ("What are the differences between Positive testing, Negative testing, and Exploratory testing?", "Exploratory & Negative Testing"),
        ("How do you communicate release risks and quality metrics to engineering managers and product owners?", "Quality Risk Communication"),
        ("Why are you applying for a Manual QA role at Wittmann Portel, and how do you plan to grow your QA career?", "Career Path & QA Growth"),
    ],
    "ai-tech-support": [
        ("Please introduce yourself and summarize your experience in AI technical support and client troubleshooting.", "Technical Support Background"),
        ("How do you diagnose and resolve complex AI system integrations or software failures reported by clients?", "Technical Diagnostics & Escalation"),
        ("Explain how you translate complex technical troubleshooting steps into clear instructions for non-technical users.", "Technical Communication"),
        ("How do you manage angry or demanding clients while maintaining high customer satisfaction and SLA standards?", "Customer Management & SLA"),
        ("Describe your experience using ticketing software (Zendesk, Jira Service Desk, Freshdesk) and ticket triage.", "Ticketing Systems & Triage"),
        ("How do you troubleshoot network connectivity, OAuth authentication errors, and system permission issues?", "Network & Auth Troubleshooting"),
        ("Explain your process for creating reusable Knowledge Base articles from newly resolved technical issues.", "Knowledge Base Documentation"),
        ("How do you prioritize urgent critical system outages against routine technical support inquiries?", "Support Ticket Prioritization"),
        ("Describe a scenario where a technical problem could not be solved immediately and how you managed client expectations.", "Expectation & Delay Management"),
        ("How do you collaborate with Tier-2 engineering leads and developers to escalate verified software bugs?", "Bug Escalation to Engineering"),
        ("Explain your familiarity with cloud infrastructure platforms (AWS/GCP/Azure) and remote support software.", "Cloud & Remote Support Tools"),
        ("How do you monitor recurring support issues to recommend permanent system fixes to product teams?", "Product Feedback Loop"),
        ("Describe your commitment to maintaining security compliance and client data privacy during support calls.", "Security & Data Compliance"),
        ("How do you continuously expand your knowledge as new AI features and system capabilities are released?", "Continuous Learning in AI"),
        ("Why do you want to join Wittmann Portel as an AI Tech Support Specialist, and what makes you stand out?", "Career Goals & Candidate Fit"),
    ]
}

GENERIC_DEFAULT_AI_QUESTIONS = [
    ("Please introduce yourself and highlight your key technical strengths, experience, and background.", "Professional Introduction & Expertise"),
    ("Walk us through a challenging project you contributed to and your specific technical responsibilities.", "Project Architecture & Role"),
    ("How do you approach problem solving, technical decision making, and maintaining high code/test quality?", "Technical Problem Solving"),
    ("Explain how you handle tight deadlines, shifting project priorities, and high-pressure situations.", "Time Management & Resilience"),
    ("Describe a situation where you had a technical disagreement with a colleague and how you resolved it constructively.", "Conflict Resolution & Collaboration"),
    ("How do you verify your work and conduct thorough reviews before submitting code or releasing software?", "Quality Assurance & Verification"),
    ("What modern tools, frameworks, or technologies have you learned recently, and how did you apply them?", "Continuous Learning"),
    ("Where do you see your technical career progressing over the next two to three years?", "Career Progression & Goals"),
    ("Describe a scenario where you had to adapt quickly to new requirements, tools, or project changes.", "Adaptability & Flexibility"),
    ("Why are you interested in joining Wittmann Portel, and what unique value do you bring to our team?", "Company Alignment & Value"),
    ("How do you explain complex technical concepts or architecture decisions to non-technical stakeholders?", "Technical Communication"),
    ("Describe a technical failure or mistake you experienced in the past and what lessons you learned from it.", "Lessons Learned & Failure Analysis"),
    ("What is your methodology for testing, debugging, and verifying release readiness for production software?", "Release Verification & Testing"),
    ("How do you collaborate effectively within an Agile team structure to meet sprint milestones?", "Agile Collaboration & Sprints"),
    ("What are your salary expectations, notice period, and career aspirations for this position?", "Career Expectations & Alignment"),
]


def ensure_default_ai_interview_questions(conn):
    try:
        roles = conn.execute("SELECT role_id, role_slug, role_name FROM roles WHERE deleted_at IS NULL").fetchall()
        for role in roles:
            role_slug = role["role_slug"]
            conn.execute(
                """
                UPDATE question_bank
                SET section = 'AI Interview Round'
                WHERE role_slug = %s
                  AND section IN ('AI HR Interview', 'AI Interview', 'AI HR', 'AI')
                  AND deleted_at IS NULL
                """,
                (role_slug,),
            )
            ai_count = conn.execute(
                """
                SELECT count(*) AS count
                FROM question_bank
                WHERE role_slug = %s
                  AND section = 'AI Interview Round'
                  AND deleted_at IS NULL
                """,
                (role_slug,),
            ).fetchone()
            count = ai_count.get("count", 0) if ai_count else 0
            if count < 15:
                q_list = DEFAULT_AI_INTERVIEW_QUESTIONS_BY_ROLE.get(role_slug, GENERIC_DEFAULT_AI_QUESTIONS)
                for idx, (q_text, topic) in enumerate(q_list[count:], count + 1):
                    conn.execute(
                        """
                        INSERT INTO question_bank
                            (question_code, role_slug, question_set, section, topic, difficulty, question_text,
                             correct_answer, marks, time_limit_seconds, active, updated_at)
                        VALUES (%s, %s, 'Set 1', 'AI Interview Round', %s, 'Medium', %s,
                                'Candidate response evaluated via AI speech and answer completeness.', 5, 90, TRUE, now())
                        """,
                        (f"AI-{role_slug.upper()}-Q{idx:02d}", role_slug, topic, q_text),
                    )
    except Exception as exc:
        pass


def ensure_role_eligibility_columns(conn):
    ensure_column(conn, "roles", "allowed_degrees", "TEXT")
    ensure_column(conn, "roles", "allowed_question_sets", "TEXT")
    ensure_column(conn, "roles", "aptitude_enabled", "BOOLEAN DEFAULT TRUE")
    ensure_column(conn, "roles", "programming_enabled", "BOOLEAN DEFAULT TRUE")
    ensure_column(conn, "roles", "ai_interview_enabled", "BOOLEAN DEFAULT TRUE")
    ensure_column(conn, "roles", "aptitude_minutes", "INTEGER DEFAULT 20")
    ensure_column(conn, "roles", "programming_minutes", "INTEGER DEFAULT 20")
    ensure_column(conn, "roles", "ai_interview_minutes", "INTEGER DEFAULT 25")
    ensure_column(conn, "roles", "ai_interview_max_questions", "INTEGER DEFAULT 15")
    ensure_column(conn, "roles", "ai_question_seconds", "INTEGER DEFAULT 90")
    ensure_column(conn, "roles", "total_paper_questions", "INTEGER DEFAULT 30")
    ensure_column(conn, "roles", "total_paper_marks", "REAL DEFAULT 0")
    ensure_column(conn, "roles", "shortlist_min_marks", "REAL DEFAULT 0")
    ensure_column(conn, "interviews", "ai_interview_report_path", "TEXT")
    ensure_column(conn, "question_bank", "question_set", "TEXT NOT NULL DEFAULT 'Set 1'")
    ensure_column(conn, "question_bank", "time_limit_seconds", "INTEGER DEFAULT 90")
    conn.execute(
        """
        UPDATE question_bank
        SET question_set = CASE
            WHEN question_code ILIKE '%set5%' THEN 'Set 5'
            WHEN question_set IS NULL OR btrim(question_set) = '' THEN 'Set 1'
            ELSE question_set
        END
        """
    )
    ensure_default_ai_interview_questions(conn)


def fetch_roles(conn):
    ensure_role_eligibility_columns(conn)
    ensure_recycle_bin_table(conn)
    return conn.execute(
        """
        SELECT role_id, role_slug, role_name, allowed_degrees, allowed_question_sets,
               COALESCE(aptitude_enabled, TRUE) AS aptitude_enabled,
               COALESCE(programming_enabled, TRUE) AS programming_enabled,
               COALESCE(ai_interview_enabled, TRUE) AS ai_interview_enabled,
               COALESCE(aptitude_minutes, 20) AS aptitude_minutes,
               COALESCE(programming_minutes, 20) AS programming_minutes,
               COALESCE(ai_interview_minutes, 25) AS ai_interview_minutes,
               COALESCE(ai_interview_max_questions, 15) AS ai_interview_max_questions,
               COALESCE(ai_question_seconds, 90) AS ai_question_seconds,
               COALESCE(total_paper_questions, 30) AS total_paper_questions,
               COALESCE(total_paper_marks, 0) AS total_paper_marks,
               COALESCE(shortlist_min_marks, 0) AS shortlist_min_marks
        FROM roles
        WHERE deleted_at IS NULL
        ORDER BY role_name
        """
    ).fetchall()


def fetch_role_question_counts(conn):
    ensure_role_eligibility_columns(conn)
    rows = conn.execute(
        """
        SELECT
            r.role_id,
            r.role_slug,
            r.role_name,
            r.allowed_degrees,
            r.allowed_question_sets,
            COALESCE(r.aptitude_enabled, TRUE) AS aptitude_enabled,
            COALESCE(r.programming_enabled, TRUE) AS programming_enabled,
            COALESCE(r.ai_interview_enabled, TRUE) AS ai_interview_enabled,
            COALESCE(r.aptitude_minutes, 20) AS aptitude_minutes,
            COALESCE(r.programming_minutes, 20) AS programming_minutes,
            COALESCE(r.ai_interview_minutes, 25) AS ai_interview_minutes,
            COALESCE(r.ai_interview_max_questions, 15) AS ai_interview_max_questions,
            COALESCE(r.ai_question_seconds, 90) AS ai_question_seconds,
            COALESCE(r.total_paper_questions, 30) AS total_paper_questions,
            COALESCE(r.total_paper_marks, 0) AS total_paper_marks,
            COALESCE(r.shortlist_min_marks, 0) AS shortlist_min_marks,
            COUNT(q.question_id) AS total_questions,
            COUNT(q.question_id) FILTER (WHERE q.active = TRUE) AS active_questions,
            COUNT(q.question_id) FILTER (WHERE q.section = 'Aptitude' AND q.active = TRUE) AS active_aptitude,
            COUNT(q.question_id) FILTER (WHERE q.section = 'Programming' AND q.active = TRUE) AS active_programming,
            COUNT(q.question_id) FILTER (WHERE q.section IN ('AI Interview Round', 'AI HR Interview', 'AI Interview', 'AI HR', 'AI') AND q.active = TRUE) AS active_ai_interview
        FROM roles r
        LEFT JOIN question_bank q ON q.role_slug = r.role_slug AND q.deleted_at IS NULL
        WHERE r.deleted_at IS NULL
        GROUP BY r.role_id, r.role_slug, r.role_name, r.allowed_degrees, r.allowed_question_sets, r.aptitude_enabled, r.programming_enabled, r.ai_interview_enabled, r.aptitude_minutes, r.programming_minutes, r.ai_interview_minutes, r.ai_interview_max_questions, r.ai_question_seconds, r.total_paper_questions, r.total_paper_marks, r.shortlist_min_marks
        ORDER BY r.role_name
        """
    ).fetchall()
    for row in rows:
        question_sets = parse_question_sets(row.get("allowed_question_sets") or "")
        row["question_scope"] = "All active sets"
        row["required_aptitude"] = SECTION_COUNTS["Aptitude"]
        row["required_programming"] = SECTION_COUNTS["Programming"]
        row["required_ai_interview"] = row.get("ai_interview_max_questions") or 15
        if not question_sets:
            continue
        counts = conn.execute(
            """
            SELECT
                COUNT(q.question_id) AS total_questions,
                COUNT(q.question_id) FILTER (WHERE q.active = TRUE) AS active_questions,
                COUNT(q.question_id) FILTER (WHERE q.section = 'Aptitude' AND q.active = TRUE) AS active_aptitude,
                COUNT(q.question_id) FILTER (WHERE q.section = 'Programming' AND q.active = TRUE) AS active_programming,
                COUNT(q.question_id) FILTER (WHERE q.section IN ('AI Interview Round', 'AI HR Interview', 'AI Interview', 'AI HR', 'AI') AND q.active = TRUE) AS active_ai_interview
            FROM question_bank q
            WHERE q.role_slug = %s
              AND q.question_set = ANY(%s)
              AND q.deleted_at IS NULL
            """,
            (row["role_slug"], question_sets),
        ).fetchone()
        if counts:
            row.update(counts)
        row["question_scope"] = ", ".join(question_sets)
        row["required_aptitude"] = SECTION_COUNTS["Aptitude"]
        row["required_programming"] = SECTION_COUNTS["Programming"]
        row["required_ai_interview"] = row.get("ai_interview_max_questions") or 15
    return rows


def fetch_questions(conn, role_slug="", section="", active="", question_set="", search=""):
    ensure_role_eligibility_columns(conn)
    ensure_recycle_bin_table(conn)
    filters = ["deleted_at IS NULL"]
    params = []
    if role_slug:
        filters.append("role_slug = %s")
        params.append(role_slug)
    if question_set:
        filters.append("question_set = %s")
        params.append(question_set)
    if section:
        if section.strip().lower() in {"ai interview round", "ai hr interview", "ai interview", "ai hr", "ai"}:
            filters.append("section IN ('AI Interview Round', 'AI HR Interview', 'AI Interview', 'AI HR', 'AI')")
        else:
            filters.append("section = %s")
            params.append(section)
    if active in {"true", "false"}:
        filters.append("active = %s")
        params.append(active == "true")
    if search and search.strip():
        filters.append("(question_text ILIKE %s OR topic ILIKE %s OR question_code ILIKE %s OR question_set ILIKE %s)")
        term = f"%{search.strip()}%"
        params.extend([term, term, term, term])
    where_sql = f"WHERE {' AND '.join(filters)}" if filters else ""
    return conn.execute(
        f"""
        SELECT *
        FROM question_bank
        {where_sql}
        ORDER BY role_slug, question_set, CASE section WHEN 'Aptitude' THEN 1 WHEN 'Programming' THEN 2 ELSE 3 END, topic, question_id
        """,
        tuple(params),
    ).fetchall()


def fetch_question_sets(conn, role_slug=""):
    params = []
    filters = ["deleted_at IS NULL"]
    if role_slug:
        filters.append("role_slug = %s")
        params.append(role_slug)
    rows = conn.execute(
        f"""
        SELECT DISTINCT question_set
        FROM question_bank
        WHERE {" AND ".join(filters)}
        ORDER BY question_set
        """,
        tuple(params),
    ).fetchall()
    db_sets = [row["question_set"] for row in rows if row["question_set"]]
    standard_sets = ["Set 1", "Set 2", "Set 3", "Set 4", "Set 5"]
    combined = list(dict.fromkeys(standard_sets + db_sets))
    return combined


def parse_lines(text):
    if isinstance(text, list):
        return [str(item).strip() for item in text if str(item).strip()]
    text = "" if text is None else str(text)
    if "|" in text and "\n" not in text:
        return [item.strip() for item in text.split("|") if item.strip()]
    return [line.strip() for line in text.splitlines() if line.strip()]


def parse_degree_list(text):
    return [item.strip() for item in re.split(r"[\n,|]+", text or "") if item.strip()]


def format_degree_list(text):
    return ", ".join(parse_degree_list(text)) or "Any degree"


def parse_question_sets(text):
    sets = []
    for item in re.split(r"[\n,|]+", text or ""):
        value = clean_text(item)
        if not value:
            continue
        if value.lower() in {"all", "all set", "all sets", "*"}:
            return []
        match = re.search(r"\d+", value)
        if match and ("set" in value.lower() or value.isdigit()):
            value = f"Set {match.group(0)}"
        elif re.fullmatch(r"\d+", value):
            value = f"Set {value}"
        if value.lower() not in {existing.lower() for existing in sets}:
            sets.append(value)
    return sets


def format_question_sets(text):
    return ", ".join(parse_question_sets(text)) or "All sets"


def first_question_set(text):
    sets = parse_question_sets(text)
    return sets[0] if sets else "Set 1"


def slugify(value):
    slug = re.sub(r"[^a-z0-9]+", "-", (value or "").strip().lower()).strip("-")
    return slug or "role"


app.jinja_env.filters["slugify"] = slugify


def unique_role_slug(conn, desired_slug, current_role_id=None):
    base_slug = slugify(desired_slug)
    slug = base_slug
    counter = 2
    while True:
        params = [slug]
        extra_sql = ""
        if current_role_id:
            extra_sql = "AND role_id <> %s"
            params.append(current_role_id)
        row = conn.execute(
            f"SELECT 1 FROM roles WHERE role_slug = %s {extra_sql}",
            tuple(params),
        ).fetchone()
        if not row:
            return slug
        slug = f"{base_slug}-{counter}"
        counter += 1


def parse_bool(value, default=True):
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "yes", "true", "active", "enabled"}


def normalize_import_header(value):
    return re.sub(r"[^a-z0-9]+", "_", str(value or "").strip().lower()).strip("_")


def read_import_rows(uploaded_file, defaults=None, answer_key_file=None):
    defaults = defaults or {}
    answer_key = read_answer_key_file(answer_key_file) if answer_key_file and answer_key_file.filename else {}
    filename = secure_filename(uploaded_file.filename or "")
    extension = Path(filename).suffix.lower()
    if extension == ".csv":
        raw = uploaded_file.read().decode("utf-8-sig")
        return apply_import_defaults(list(csv.DictReader(raw.splitlines())), defaults, answer_key)
    if extension in {".xlsx", ".xlsm"}:
        try:
            from openpyxl import load_workbook
        except ImportError as exc:
            raise ValueError("Excel import requires openpyxl. Run: python -m pip install -r requirements.txt") from exc
        workbook = load_workbook(uploaded_file.stream, read_only=True, data_only=True)
        imported_rows = []
        for sheet in workbook.worksheets:
            rows = list(sheet.iter_rows(values_only=True))
            if not rows:
                continue
            headers = [normalize_import_header(cell) for cell in rows[0]]
            for values in rows[1:]:
                if any(value not in (None, "") for value in values):
                    imported_rows.append(dict(zip(headers, values)))
        return apply_import_defaults(imported_rows, defaults, answer_key)
    if extension == ".docx":
        return apply_import_defaults(read_docx_question_rows(uploaded_file, defaults, answer_key), defaults, answer_key)
    raise ValueError("Please upload a .xlsx, .xlsm, .csv, or .docx file.")


def apply_import_defaults(rows, defaults, answer_key):
    normalized = []
    for index, row in enumerate(rows, start=1):
        merged = {**defaults, **{key: value for key, value in row.items() if value not in (None, "")}}
        question_number = str(merged.get("question_number") or index).strip()
        if question_number and not merged.get("correct_answer") and question_number in answer_key:
            merged["correct_answer"] = answer_key[question_number]
        normalized.append(merged)
    return normalized


def read_answer_key_file(uploaded_file):
    filename = secure_filename(uploaded_file.filename or "")
    extension = Path(filename).suffix.lower()
    if not filename:
        return {}
    lines = []
    if extension == ".csv":
        raw = uploaded_file.read().decode("utf-8-sig")
        rows = list(csv.DictReader(raw.splitlines()))
        return {
            str(row.get("question_number") or row.get("Question Number") or row.get("question") or row.get("Q") or "").strip(): str(
                row.get("correct_answer") or row.get("Correct Answer") or row.get("answer") or row.get("Answer") or ""
            ).strip()
            for row in rows
            if str(row.get("question_number") or row.get("Question Number") or row.get("question") or row.get("Q") or "").strip()
        }
    if extension in {".xlsx", ".xlsm"}:
        try:
            from openpyxl import load_workbook
        except ImportError as exc:
            raise ValueError("Excel answer key import requires openpyxl.") from exc
        workbook = load_workbook(uploaded_file.stream, read_only=True, data_only=True)
        answer_key = {}
        for sheet in workbook.worksheets:
            rows = list(sheet.iter_rows(values_only=True))
            if not rows:
                continue
            headers = [normalize_import_header(cell) for cell in rows[0]]
            for values in rows[1:]:
                row = dict(zip(headers, values))
                number = str(row.get("question_number") or row.get("question_no") or row.get("q_no") or row.get("q") or "").strip()
                answer = str(row.get("correct_answer") or row.get("answer") or "").strip()
                if number and answer:
                    answer_key[number] = answer
        return answer_key
    if extension == ".docx":
        try:
            from docx import Document
        except ImportError as exc:
            raise ValueError("Word answer key import requires python-docx.") from exc
        document = Document(uploaded_file.stream)
        for table in document.tables:
            if not table.rows:
                continue
            headers = [normalize_import_header(cell.text) for cell in table.rows[0].cells]
            if not any(key in headers for key in ("question_number", "question_no", "q_no", "q")):
                continue
            answer_key = {}
            for row in table.rows[1:]:
                values = [cell.text.strip() for cell in row.cells]
                item = dict(zip(headers, values))
                number = str(item.get("question_number") or item.get("question_no") or item.get("q_no") or item.get("q") or "").strip()
                answer = str(item.get("correct_answer") or item.get("answer") or item.get("correct_option") or item.get("correct_ans") or item.get("option") or "").strip()
                if number and answer:
                    answer_key[number] = answer
            if answer_key:
                return answer_key
        lines = [paragraph.text.strip() for paragraph in document.paragraphs if paragraph.text.strip()]
    else:
        lines = uploaded_file.read().decode("utf-8-sig").splitlines()
    answer_key = {}
    for line in lines:
        match = re.match(r"^(?:Q(?:uestion)?\s*)?(\d{1,3})\s*[).:\-]\s*(.+)$", line.strip(), re.I)
        if match:
            answer_key[match.group(1)] = match.group(2).strip()
    return answer_key


def docx_table_to_markdown(table):
    rows = [[cell.text.strip().replace("\n", " ") for cell in row.cells] for row in table.rows]
    if not rows:
        return ""
    header = rows[0]
    output = ["| " + " | ".join(header) + " |", "| " + " | ".join("---" for _ in header) + " |"]
    for row in rows[1:]:
        output.append("| " + " | ".join(row) + " |")
    return "\n".join(output)


def save_docx_image_from_paragraph(document, paragraph, upload_stem, question_number):
    rel_ids = []
    for blip in paragraph._p.xpath(".//*[local-name()='blip']"):
        rel_id = blip.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed")
        if rel_id:
            rel_ids.append(rel_id)
    if not rel_ids:
        return []
    asset_dir = MAIN_PROJECT_DIR / "static" / "question_assets"
    asset_dir.mkdir(parents=True, exist_ok=True)
    portal_asset_dir = BASE_DIR / "static" / "question_assets"
    portal_asset_dir.mkdir(parents=True, exist_ok=True)
    markers = []
    for image_index, rel_id in enumerate(rel_ids, start=1):
        part = document.part.rels[rel_id].target_part
        ext = part.content_type.split("/")[-1].replace("jpeg", "jpg")
        filename = f"{upload_stem}-q{question_number or 'image'}-{image_index}.{ext}"
        output_path = asset_dir / filename
        output_path.write_bytes(part.blob)
        (portal_asset_dir / filename).write_bytes(part.blob)
        markers.append(f"[[image:/static/question_assets/{filename}]]")
    return markers


def detect_question_section_and_topic(question_text, row_data=None):
    text = (question_text or "")
    text_lower = text.lower()
    q_num = None
    if row_data:
        text_lower += " " + str(row_data).lower()
        try:
            q_num = int(row_data.get("question_number") or row_data.get("num") or 0)
        except (ValueError, TypeError):
            pass

    pure_code_indicators = [
        "int[]", "system.out", "public static void", "try {", "catch (", "finally {",
        "range(", "len(", "def ", "class ", "pseudocode", "←", "if (", "while (", "tuple",
        "charat", "main(", "arrayindexoutofbounds", "indentation", "reverses a string",
        "trace the pseudocode", "error in the code", "error in this code",
        "error in the following code", "error in this pseudocode", "error in the following tuple"
    ]
    is_pure_program = any(kw in text_lower for kw in pure_code_indicators)

    if is_pure_program:
        return "Programming", "Programming & Coding Concepts"

    if q_num and 14 <= q_num <= 23:
        if any(w in text_lower for w in ["code", "error", "program", "pseudocode", "loop", "function", "array"]):
            return "Programming", "Programming & Coding Concepts"

    return "Aptitude", "General Aptitude"


def enforce_20_apti_10_prog_distribution(rows):
    if not rows or len(rows) < 10:
        return rows

    for r in rows:
        sec, top = detect_question_section_and_topic(r.get("question_text") or "", r)
        r["section"] = sec
        r["topic"] = top

    prog_rows = [r for r in rows if r["section"] == "Programming"]
    apti_rows = [r for r in rows if r["section"] == "Aptitude"]

    if len(rows) == 30:
        if len(prog_rows) < 10:
            needed = 10 - len(prog_rows)
            for r in apti_rows:
                txt = (r.get("question_text") or "").lower()
                if needed > 0 and any(w in txt for w in ["sql", "query", "select", "from", "where", "group by", "table"]):
                    r["section"] = "Programming"
                    r["topic"] = "Programming & Database SQL"
                    needed -= 1
        elif len(prog_rows) > 10:
            excess = len(prog_rows) - 10
            for r in reversed(prog_rows):
                txt = (r.get("question_text") or "").lower()
                if excess > 0 and not any(k in txt for k in ["int[]", "system.out", "public static", "try {", "pseudocode", "←"]):
                    r["section"] = "Aptitude"
                    r["topic"] = "General Aptitude"
                    excess -= 1
    return rows


def read_docx_question_rows(uploaded_file, defaults=None, answer_key=None):
    try:
        from docx import Document
    except ImportError as exc:
        raise ValueError("Word import requires python-docx. Run: python -m pip install -r requirements.txt") from exc

    defaults = defaults or {}
    answer_key = answer_key or {}
    if isinstance(uploaded_file, (str, os.PathLike)):
        upload_path = Path(uploaded_file)
        upload_stem = Path(secure_filename(upload_path.name or "question-paper")).stem.lower() or "question-paper"
        document = Document(str(upload_path))
    else:
        upload_stem = Path(secure_filename(uploaded_file.filename or "question-paper")).stem.lower() or "question-paper"
        document = Document(uploaded_file.stream)
    table_rows = []
    for table in document.tables:
        if not table.rows:
            continue
        headers = [normalize_import_header(cell.text) for cell in table.rows[0].cells]
        if any(h in headers for h in ("question_text", "question")) and any(h in headers for h in ("correct_answer", "answer", "correct_option")):
            for row in table.rows[1:]:
                values = [cell.text.strip() for cell in row.cells]
                if any(values):
                    table_rows.append(dict(zip(headers, values)))
    if table_rows:
        return enforce_20_apti_10_prog_distribution(table_rows)

    rows = parse_docx_question_blocks_from_document(document, defaults, answer_key, upload_stem)
    return enforce_20_apti_10_prog_distribution(rows)


def parse_docx_question_blocks_from_document(document, defaults, answer_key, upload_stem):
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    rows = []
    current = None
    pending_context = []
    shared_context = ""
    shared_context_until = 0

    def finish_current():
        nonlocal current
        if current and current.get("question_text"):
            number = str(current.get("question_number") or len(rows) + 1)
            if number in answer_key:
                current["correct_answer"] = answer_key[number]
            sec, top = detect_question_section_and_topic(current.get("question_text") or "", current)
            current["section"] = sec
            current["topic"] = top
            rows.append(current)
        current = None

    def append_text(text):
        nonlocal current, pending_context, shared_context, shared_context_until
        line = text.strip()
        if not line:
            return
        if "question number" in line.lower():
            finish_current()
            range_match = re.search(r"question number\s*[:\-]?\s*(\d+)\s*to\s*(\d+)", line, re.I)
            if range_match:
                shared_context_until = int(range_match.group(2))
            pending_context.append(line)
            return
        question_match = re.match(r"^(\d{1,3})\s*[).]\s*(.+)$", line, re.S)
        option_match = re.match(r"^([a-eA-E])\s*[).]\s*(.+)$", line, re.S)
        if question_match:
            finish_current()
            number = int(question_match.group(1))
            prefix_parts = []
            if shared_context and number <= shared_context_until:
                prefix_parts.append(shared_context)
            elif pending_context:
                prefix_parts.extend(pending_context)
            question_text = question_match.group(2).strip()
            if prefix_parts:
                question_text = "\n\n".join(prefix_parts + [f"{number}) {question_text}"])
            current = {
                "question_number": str(number),
                "question_text": question_text,
                "options": "",
                "correct_answer": answer_key.get(str(number), ""),
                "section": defaults.get("section") or ("Programming" if 14 <= number <= 25 else "Aptitude"),
                "topic": defaults.get("topic") or ("Database and SQL" if 21 <= number <= 25 else "General Aptitude"),
                "difficulty": defaults.get("difficulty") or ("Hard" if number >= 23 else "Medium"),
            }
            pending_context = []
            return
        if option_match and current:
            letter = option_match.group(1).upper()
            value = option_match.group(2).strip()
            option_line = f"{letter}. {value}"
            current["options"] = "\n".join([current.get("options", ""), option_line]).strip()
            return
        if current:
            current["question_text"] = "\n".join([current["question_text"], line]).strip()
        else:
            pending_context.append(line)

    for child in document.element.body.iterchildren():
        if child.tag.endswith("}p"):
            paragraph = Paragraph(child, document)
            text = paragraph.text.strip()
            if text:
                append_text(text)
            if current:
                markers = save_docx_image_from_paragraph(document, paragraph, upload_stem, current.get("question_number"))
                for marker in markers:
                    current["question_text"] = "\n\n".join([current["question_text"], marker]).strip()
        elif child.tag.endswith("}tbl"):
            markdown_table = docx_table_to_markdown(Table(child, document))
            if markdown_table:
                if current:
                    current["question_text"] = "\n\n".join([current["question_text"], markdown_table]).strip()
                else:
                    pending_context.append(markdown_table)
                    if shared_context_until:
                        shared_context = "\n\n".join(pending_context)

    finish_current()
    return rows


def parse_docx_question_blocks(lines):
    label_aliases = {
        "role": "role_name",
        "role name": "role_name",
        "role slug": "role_slug",
        "set": "question_set",
        "question set": "question_set",
        "section": "section",
        "topic": "topic",
        "difficulty": "difficulty",
        "question code": "question_code",
        "code": "question_code",
        "question": "question_text",
        "q": "question_text",
        "answer": "correct_answer",
        "correct answer": "correct_answer",
        "options": "options",
        "keywords": "keywords",
        "marks": "marks",
        "active": "active",
    }
    rows = []
    context = {"question_set": "Set 1", "difficulty": "Medium", "marks": "5", "active": "TRUE"}
    current = {}
    current_key = ""

    def finish_current():
        nonlocal current, current_key
        if current.get("question_text") or current.get("correct_answer"):
            row = {**context, **current}
            sec, top = detect_question_section_and_topic(row.get("question_text") or "", row)
            row["section"] = sec
            row["topic"] = top
            rows.append(row)
        current = {}
        current_key = ""

    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            finish_current()
            continue
        label_match = re.match(r"^([A-Za-z ]{1,30}|Q)\s*[:\-]\s*(.*)$", line)
        if label_match:
            raw_label = label_match.group(1).strip().lower()
            value = label_match.group(2).strip()
            key = label_aliases.get(raw_label)
            if key:
                if key == "question_text" and current.get("question_text"):
                    finish_current()
                target = context if key in {"role_name", "role_slug", "question_set", "section", "topic", "difficulty"} and not current.get("question_text") else current
                target[key] = value
                current_key = key
                continue
        if current_key in {"question_text", "correct_answer", "options", "keywords"}:
            current[current_key] = "\n".join([current.get(current_key, ""), line]).strip()
        elif current.get("question_text"):
            current["question_text"] = "\n".join([current["question_text"], line]).strip()

    finish_current()
    return rows


def import_question_rows(conn, rows, defaults=None):
    defaults = defaults or {}
    imported = 0
    roles_created = 0
    role_slugs = set()

    default_role_name = str(defaults.get("role_name") or "").strip()
    default_role_slug = slugify(defaults.get("role_slug") or default_role_name)
    default_question_set = first_question_set(str(defaults.get("question_set") or "Set 1"))
    default_section = str(defaults.get("section") or "").strip()
    default_topic = str(defaults.get("topic") or "").strip()
    default_difficulty = str(defaults.get("difficulty") or "Medium").strip()
    default_marks = int(defaults.get("marks") or 5)

    for row_number, raw_row in enumerate(rows, start=2):
        row = {normalize_import_header(key): value for key, value in raw_row.items() if value not in (None, "")}
        role_name = str(row.get("role_name") or row.get("role") or default_role_name).strip()
        role_slug = slugify(row.get("role_slug") or role_name or default_role_slug)
        question_set = first_question_set(str(row.get("question_set") or row.get("set") or default_question_set))
        
        question_text = str(row.get("question_text") or row.get("question") or "").strip()
        section = str(row.get("section") or default_section).strip()
        if not section or section in ("Aptitude", "Programming", "Auto"):
            sec, top = detect_question_section_and_topic(question_text, row)
            section = sec

        if section.lower() in {"ai interview round", "ai hr interview", "ai interview", "ai hr", "ai"}:
            section = "AI Interview Round"

        topic = str(row.get("topic") or default_topic).strip()
        if not topic:
            sec, top = detect_question_section_and_topic(question_text, row)
            topic = top

        correct_answer = str(row.get("correct_answer") or row.get("answer") or "").strip()

        if not correct_answer and question_text:
            ans_match = re.search(r"(?:correct\s*answer|answer|ans|key)\s*[:\-]\s*([^\n]+)", question_text, re.I)
            if ans_match:
                correct_answer = ans_match.group(1).strip()
            else:
                correct_answer = "Candidate response evaluated via AI speech and answer completeness."

        if not role_name:
            role_name = role_slug.replace("-", " ").title() if role_slug else "General Role"
        if not role_slug:
            role_slug = slugify(role_name) or "general-role"

        if not question_text:
            continue

        role_exists = conn.execute("SELECT 1 FROM roles WHERE role_slug = %s", (role_slug,)).fetchone()
        conn.execute(
            """
            INSERT INTO roles (role_slug, role_name)
            VALUES (%s, %s)
            ON CONFLICT (role_slug) DO UPDATE SET role_name = EXCLUDED.role_name
            """,
            (role_slug, role_name),
        )
        if not role_exists:
            roles_created += 1
        role_slugs.add(role_slug)

        question_code = str(row.get("question_code") or "").strip() or None
        question_number = str(row.get("question_number") or "").strip()
        if not question_code and question_number.isdigit():
            set_suffix = re.sub(r"[^a-z0-9]+", "", question_set.lower()) or "set"
            question_code = f"{role_slug}-{set_suffix}-{int(question_number):02d}"
        difficulty = str(row.get("difficulty") or "Medium").strip()
        marks = int(row.get("marks") or 5)
        active = parse_bool(row.get("active"), default=True)
        options = parse_lines(row.get("options"))
        keywords = parse_lines(row.get("keywords"))

        if question_code:
            conn.execute(
                """
                INSERT INTO question_bank
                    (question_code, role_slug, question_set, section, topic, difficulty, question_text,
                     options, correct_answer, keywords, marks, active, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now())
                ON CONFLICT (question_code) DO UPDATE SET
                    role_slug = EXCLUDED.role_slug,
                    question_set = EXCLUDED.question_set,
                    section = EXCLUDED.section,
                    topic = EXCLUDED.topic,
                    difficulty = EXCLUDED.difficulty,
                    question_text = EXCLUDED.question_text,
                    options = EXCLUDED.options,
                    correct_answer = EXCLUDED.correct_answer,
                    keywords = EXCLUDED.keywords,
                    marks = EXCLUDED.marks,
                    active = EXCLUDED.active,
                    updated_at = EXCLUDED.updated_at
                """,
                (
                    question_code,
                    role_slug,
                    question_set,
                    section,
                    topic,
                    difficulty,
                    question_text,
                    Jsonb(options),
                    correct_answer,
                    Jsonb(keywords),
                    marks,
                    active,
                ),
            )
        else:
            conn.execute(
                """
                INSERT INTO question_bank
                    (question_code, role_slug, question_set, section, topic, difficulty, question_text,
                     options, correct_answer, keywords, marks, active, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now())
                """,
                (
                    None,
                    role_slug,
                    question_set,
                    section,
                    topic,
                    difficulty,
                    question_text,
                    Jsonb(options),
                    correct_answer,
                    Jsonb(keywords),
                    marks,
                    active,
                ),
            )
        imported += 1

    return {"questions": imported, "roles": roles_created, "role_slugs": sorted(role_slugs)}


@app.route("/", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        with get_db() as conn:
            ensure_hr_user_table(conn)
            user = conn.execute(
                """
                SELECT *
                FROM hr_portal_users
                WHERE LOWER(username) = LOWER(%s) AND active = TRUE
                """,
                (username,),
            ).fetchone()
        if user and check_password_hash(user["password_hash"], password):
            session.clear()
            session["hr_logged_in"] = True
            session["hr_username"] = user["username"]
            session["hr_full_name"] = user["full_name"]
            session["hr_is_admin"] = user["is_admin"]
            session["hr_tab_permissions"] = normalize_tab_permissions(user.get("tab_permissions"), user["is_admin"])
            return redirect(request.args.get("next") or url_for(first_allowed_endpoint()))
        flash("Invalid HR credentials.", "error")
    return render_template("login.html", company_name=COMPANY_NAME)


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/dashboard")
@require_tab("dashboard")
def dashboard():
    stats, role_rows, recent = fetch_dashboard_stats()
    return render_template(
        "dashboard.html",
        stats=stats,
        role_rows=role_rows,
        recent=recent,
        company_name=COMPANY_NAME,
        db_label=mask_dsn_password(DATABASE_URL),
    )


@app.route("/candidates")
@require_tab("candidates")
def candidates():
    status = request.args.get("status", "")
    role_id = request.args.get("role_id", "")
    search = request.args.get("search", "").strip()
    shortlist_mode = request.args.get("shortlist_mode", "automatic")
    if shortlist_mode not in {"automatic", "manual"}:
        shortlist_mode = "automatic"
    cutoff_score = parse_cutoff_score(request.args.get("cutoff_score", SHORTLIST_MIN_SCORE))
    with get_db() as conn:
        ensure_candidate_review_columns(conn)
        roles = fetch_roles(conn)
        reports = fetch_reports(conn, status=status, role_id=role_id, search=search)
    reports = enrich_candidate_reports(reports)
    in_progress_reports = [report for report in reports if report.get("status") in {"In Progress", "Started"}]
    completed_reports = [report for report in reports if report.get("status") not in {"In Progress", "Started"}]
    shortlisted_reports, not_shortlisted_reports = group_reports_by_shortlist(
        completed_reports,
        mode=shortlist_mode,
        cutoff_score=cutoff_score,
    )
    return render_template(
        "candidates.html",
        reports=reports,
        in_progress_reports=in_progress_reports,
        shortlisted_reports=shortlisted_reports,
        not_shortlisted_reports=not_shortlisted_reports,
        roles=roles,
        filters={
            "status": status,
            "role_id": role_id,
            "search": search,
            "shortlist_mode": shortlist_mode,
            "cutoff_score": cutoff_score,
        },
        shortlist_min_score=cutoff_score,
        shortlist_mode=shortlist_mode,
        company_name=COMPANY_NAME,
    )


@app.post("/candidates/<interview_id>/approve")
@require_tab("candidates")
def approve_candidate(interview_id):
    result = approve_candidates_by_ids([interview_id])
    if result["approved"]:
        flash(f"{result['approved'][0]['name']} approved and shortlist email sent.", "success")
    for label, error in result["failed"]:
        flash(f"{label} was not approved. {error}", "error")
    return redirect(request.referrer or url_for("candidates"))


@app.post("/candidates/approve-selected")
@require_tab("candidates")
def approve_selected_candidates():
    save_note = request.form.get("save_note")
    if save_note:
        note = limit_words(request.form.get(f"reviewer_note_{save_note}", ""))
        with get_db() as conn:
            ensure_candidate_review_columns(conn)
            conn.execute(
                "UPDATE interviews SET reviewer_note = %s WHERE interview_id = %s",
                (note, save_note),
            )
        flash("Reviewer note saved.", "success")
        return redirect(request.referrer or url_for("candidates"))

    selected_ids = request.form.getlist("interview_ids")
    approve_one = request.form.get("approve_one")
    result = approve_candidates_by_ids([approve_one] if approve_one else selected_ids)
    if result["approved"]:
        names = ", ".join(candidate["name"] for candidate in result["approved"][:3])
        extra = len(result["approved"]) - 3
        suffix = f" and {extra} more" if extra > 0 else ""
        flash(f"Approved {names}{suffix}; shortlist email sent.", "success")
    for label, error in result["failed"]:
        flash(f"{label} was not approved. {error}", "error")
    return redirect(request.referrer or url_for("candidates"))


@app.route("/candidate-approval")
@require_tab("candidate_approval")
def candidate_approval():
    selected_interview_id = request.args.get("interview_id", "").strip()
    search_query = request.args.get("search", "").strip()
    try:
        page = max(int(request.args.get("page", "1") or 1), 1)
    except ValueError:
        page = 1
    per_page = 30
    with get_db() as conn:
        approval_rows = fetch_candidate_approval_rows(conn, selected_interview_id=selected_interview_id, search=search_query)
    total_candidates = len(approval_rows)
    total_pages = max((total_candidates + per_page - 1) // per_page, 1)
    if page > total_pages:
        page = total_pages
    start = (page - 1) * per_page
    approval_rows = approval_rows[start : start + per_page]
    return render_template(
        "candidate_approval.html",
        approvals=approval_rows,
        selected_interview_id=selected_interview_id,
        search_query=search_query,
        page=page,
        per_page=per_page,
        total_candidates=total_candidates,
        total_pages=total_pages,
        company_name=COMPANY_NAME,
    )


@app.route("/api/role-question-sets")
def role_question_sets_api():
    role_slug = request.args.get("role_slug", "").strip()
    with get_db() as conn:
        sets = fetch_question_sets(conn, role_slug=role_slug)
    return jsonify({"sets": sets})


@app.route("/api/candidate-warnings/<interview_id>")
def candidate_warnings_api(interview_id):
    with get_db() as conn:
        ensure_candidate_review_columns(conn)
        row = conn.execute(
            """
            SELECT i.warning_count, i.proctoring_violations, u.name
            FROM interviews i
            JOIN users u ON u.user_id = i.user_id
            WHERE i.interview_id::text = %s::text
            """,
            (str(interview_id),),
        ).fetchone()
    if not row:
        return jsonify({"error": "Candidate interview record not found"}), 404
    violations = row.get("proctoring_violations") or []
    if isinstance(violations, str):
        try:
            violations = json.loads(violations)
        except Exception:
            violations = []
    return jsonify({
        "candidate_name": row.get("name"),
        "warning_count": row.get("warning_count") or len(violations),
        "violations": violations,
    })


@app.route("/api/search-suggestions")
def search_suggestions():
    q = request.args.get("q", "").strip()
    scope = request.args.get("scope", "all").strip().lower()
    if not q or len(q) < 1:
        return jsonify([])

    like = f"%{q}%"
    suggestions = []
    seen = set()

    with get_db() as conn:
        if scope in {"all", "candidates", "approval"}:
            candidate_rows = conn.execute(
                """
                SELECT DISTINCT u.name, u.email, u.phone, r.role_name
                FROM users u
                LEFT JOIN interviews i ON i.user_id = u.user_id AND i.deleted_at IS NULL
                LEFT JOIN roles r ON r.role_id = i.role_id
                WHERE u.name ILIKE %s OR u.email ILIKE %s OR u.phone ILIKE %s
                LIMIT 10
                """,
                (like, like, like),
            ).fetchall()
            for row in candidate_rows:
                name = (row.get("name") or "").strip()
                email = (row.get("email") or "").strip()
                phone = (row.get("phone") or "").strip()
                role = (row.get("role_name") or "").strip()

                if name and q.lower() in name.lower() and name.lower() not in seen:
                    seen.add(name.lower())
                    suggestions.append({
                        "category": "Candidate",
                        "title": name,
                        "subtitle": f"{email} · {role}".strip(" ·"),
                        "value": name,
                    })
                if email and q.lower() in email.lower() and email.lower() not in seen:
                    seen.add(email.lower())
                    suggestions.append({
                        "category": "Email",
                        "title": email,
                        "subtitle": f"Candidate: {name}".strip(),
                        "value": email,
                    })
                if phone and q.lower() in phone.lower() and phone.lower() not in seen:
                    seen.add(phone.lower())
                    suggestions.append({
                        "category": "Phone",
                        "title": phone,
                        "subtitle": f"Candidate: {name}".strip(),
                        "value": phone,
                    })

        if scope in {"all", "roles", "candidates", "questions", "approval"}:
            role_rows = conn.execute(
                "SELECT role_name, role_slug FROM roles WHERE deleted_at IS NULL AND (role_name ILIKE %s OR role_slug ILIKE %s) LIMIT 6",
                (like, like),
            ).fetchall()
            for row in role_rows:
                role_name = (row.get("role_name") or "").strip()
                if role_name and role_name.lower() not in seen:
                    seen.add(role_name.lower())
                    suggestions.append({
                        "category": "Role",
                        "title": role_name,
                        "subtitle": f"Role Slug: {row.get('role_slug')}",
                        "value": role_name,
                    })

        if scope in {"all", "questions"}:
            q_rows = conn.execute(
                """
                SELECT DISTINCT topic, section, question_code
                FROM question_bank
                WHERE deleted_at IS NULL AND (topic ILIKE %s OR question_text ILIKE %s OR question_code ILIKE %s)
                LIMIT 8
                """,
                (like, like, like),
            ).fetchall()
            for row in q_rows:
                topic = (row.get("topic") or "").strip()
                if topic and topic.lower() not in seen:
                    seen.add(topic.lower())
                    suggestions.append({
                        "category": "Question Topic",
                        "title": topic,
                        "subtitle": f"Section: {row.get('section')}",
                        "value": topic,
                    })

        if scope in {"all", "users"}:
            user_rows = conn.execute(
                "SELECT full_name, username, email FROM hr_portal_users WHERE deleted_at IS NULL AND (full_name ILIKE %s OR username ILIKE %s OR email ILIKE %s) LIMIT 5",
                (like, like, like),
            ).fetchall()
            for row in user_rows:
                full_name = (row.get("full_name") or row.get("username") or "").strip()
                email = (row.get("email") or "").strip()
                if full_name and full_name.lower() not in seen:
                    seen.add(full_name.lower())
                    suggestions.append({
                        "category": "HR User",
                        "title": full_name,
                        "subtitle": f"Username: {row.get('username')} · {email}".strip(" ·"),
                        "value": full_name,
                    })

    return jsonify(suggestions[:12])


@app.post("/candidate-approval/<interview_id>/<stage>/approve")
@require_tab("candidate_approval")
def approve_candidate_stage(interview_id, stage):
    candidate, error, mail_result = advance_candidate_approval(interview_id, stage, request.form)
    if error:
        flash(error, "error")
        return redirect(url_for("candidate_approval", interview_id=interview_id))

    flash(f"{stage.upper()} approval completed for {candidate['name']}.", "success")
    if not mail_result or not mail_result.get("sent"):
        mail_error = mail_result.get("error") if mail_result else "Email was not sent."
        flash(f"Approval saved, but candidate email failed. {friendly_smtp_error(mail_error)}", "error")
    else:
        flash("Candidate email sent successfully.", "success")
    return redirect(url_for("candidate_approval", interview_id=interview_id))


@app.post("/candidate-approval/approve-selected")
@require_tab("candidate_approval")
def approve_selected_candidate_stages():
    selected_ids = [item for item in request.form.getlist("interview_ids") if item]
    attendance_date = request.form.get("attendance_date", "")
    if not selected_ids:
        flash("Select at least one candidate to approve.", "error")
        return redirect(request.referrer or url_for("candidate_approval"))
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", attendance_date):
        flash("Select the candidate attendance date before approving.", "error")
        return redirect(request.referrer or url_for("candidate_approval"))

    approved = 0
    email_failed = 0
    failed = []
    for interview_id in dict.fromkeys(selected_ids):
        with get_db() as conn:
            candidate = fetch_candidate_for_approval(conn, interview_id)
        if not candidate:
            failed.append(f"{interview_id}: candidate approval record was not found.")
            continue
        if candidate["current_stage"] == "Complete":
            failed.append(f"{candidate['name']}: approval is already complete.")
            continue
        form_data = {
            "note": "",
            "attendance_date": attendance_date,
            "tl_visible_to_hr": "on",
            "tl_visible_to_md": "on",
            "hr_visible_to_md": "on",
        }
        candidate, error, mail_result = advance_candidate_approval(
            interview_id,
            candidate["current_stage"],
            form_data,
        )
        if error:
            failed.append(f"{candidate['name'] if candidate else interview_id}: {error}")
            continue
        approved += 1
        if not mail_result or not mail_result.get("sent"):
            email_failed += 1

    if approved:
        flash(f"Approved {approved} selected candidate(s).", "success")
    if email_failed:
        flash(f"{email_failed} approval email(s) failed. Check SMTP Settings.", "error")
    for error in failed[:3]:
        flash(error, "error")
    return redirect(request.referrer or url_for("candidate_approval"))


@app.post("/candidates/<interview_id>/delete")
@require_tab("candidates")
def delete_candidate(interview_id):
    if not session.get("hr_is_admin"):
        flash("Only the main HR admin can archive candidates.", "error")
        return redirect(request.referrer or url_for("candidates"))
    with get_db() as conn:
        archived, label = archive_candidate_by_id(conn, interview_id)
        if archived:
            flash("Candidate archived. It will be removed from the Archive after 1 month.", "success")
        else:
            flash(label, "error")
    return redirect(request.referrer or url_for("candidates"))


@app.post("/candidates/archive-selected")
@require_tab("candidates")
def archive_selected_candidates():
    if not session.get("hr_is_admin"):
        flash("Only the main HR admin can archive candidates.", "error")
        return redirect(request.referrer or url_for("candidates"))
    selected_ids = request.form.getlist("interview_ids")
    if not selected_ids:
        flash("Select at least one candidate to archive.", "error")
        return redirect(request.referrer or url_for("candidates"))
    archived = []
    failed = []
    with get_db() as conn:
        for interview_id in dict.fromkeys(selected_ids):
            ok, label = archive_candidate_by_id(conn, interview_id)
            if ok:
                archived.append(label)
            else:
                failed.append(label)
    if archived:
        flash(f"Archived {len(archived)} candidate(s).", "success")
    for error in failed[:3]:
        flash(error, "error")
    return redirect(request.referrer or url_for("candidates"))


@app.route("/roles")
@require_tab("roles")
def roles():
    with get_db() as conn:
        rows = fetch_role_question_counts(conn)
    return render_template(
        "roles.html",
        roles=rows,
        sections=SECTION_COUNTS,
        shortlist_min_score=SHORTLIST_MIN_SCORE,
        company_name=COMPANY_NAME,
    )


@app.route("/roles/new", methods=["GET", "POST"])
@require_tab("roles")
def new_role():
    return save_role()


@app.route("/roles/<int:role_id>/edit", methods=["GET", "POST"])
@require_tab("roles")
def edit_role(role_id):
    return save_role(role_id)


def save_role(role_id=None):
    with get_db() as conn:
        ensure_role_eligibility_columns(conn)
        role = None
        if role_id:
            ensure_recycle_bin_table(conn)
            role = conn.execute("SELECT * FROM roles WHERE role_id = %s AND deleted_at IS NULL", (role_id,)).fetchone()
            if not role:
                flash("Role not found.", "error")
                return redirect(url_for("roles"))

        if request.method == "POST":
            role_name = request.form.get("role_name", "").strip()
            requested_slug = request.form.get("role_slug", "").strip() or role_name
            allowed_degrees = ", ".join(parse_degree_list(request.form.get("allowed_degrees", "")))
            question_set_mode = request.form.get("question_set_mode", "all")
            allowed_question_sets = "" if question_set_mode == "all" else ", ".join(parse_question_sets(request.form.get("allowed_question_sets", "")))
            aptitude_enabled = "aptitude_enabled" in request.form
            programming_enabled = "programming_enabled" in request.form
            ai_interview_enabled = "ai_interview_enabled" in request.form
            aptitude_minutes = clean_minutes(request.form.get("aptitude_minutes"), 20)
            programming_minutes = clean_minutes(request.form.get("programming_minutes"), 20)
            ai_interview_minutes = clean_minutes(request.form.get("ai_interview_minutes"), 25)
            ai_interview_max_questions = min(clean_minutes(request.form.get("ai_interview_max_questions"), 15), 15)
            total_paper_marks = clean_mark_value(request.form.get("total_paper_marks"), 0)
            shortlist_min_marks = clean_mark_value(request.form.get("shortlist_min_marks"), 0)
            if not role_name:
                flash("Role name is required.", "error")
            elif not any([aptitude_enabled, programming_enabled, ai_interview_enabled]):
                flash("Enable at least one interview section for this role.", "error")
            else:
                role_slug = unique_role_slug(conn, requested_slug, current_role_id=role_id)
                if role_id:
                    old_slug = role["role_slug"]
                    conn.execute(
                        """
                        UPDATE roles
                        SET role_slug = %s, role_name = %s, allowed_degrees = %s, allowed_question_sets = %s,
                            aptitude_enabled = %s, programming_enabled = %s, ai_interview_enabled = %s,
                            aptitude_minutes = %s, programming_minutes = %s, ai_interview_minutes = %s,
                            ai_interview_max_questions = %s,
                            total_paper_marks = %s, shortlist_min_marks = %s
                        WHERE role_id = %s
                        """,
                        (
                            role_slug,
                            role_name,
                            allowed_degrees,
                            allowed_question_sets,
                            aptitude_enabled,
                            programming_enabled,
                            ai_interview_enabled,
                            aptitude_minutes,
                            programming_minutes,
                            ai_interview_minutes,
                            ai_interview_max_questions,
                            total_paper_marks,
                            shortlist_min_marks,
                            role_id,
                        ),
                    )
                    if old_slug != role_slug:
                        conn.execute(
                            "UPDATE question_bank SET role_slug = %s, updated_at = now() WHERE role_slug = %s",
                            (role_slug, old_slug),
                        )
                    flash("Role updated.", "success")
                else:
                    conn.execute(
                        """
                        INSERT INTO roles
                            (role_slug, role_name, allowed_degrees, allowed_question_sets,
                             aptitude_enabled, programming_enabled, ai_interview_enabled,
                             aptitude_minutes, programming_minutes, ai_interview_minutes, ai_interview_max_questions,
                             total_paper_marks, shortlist_min_marks)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            role_slug,
                            role_name,
                            allowed_degrees,
                            allowed_question_sets,
                            aptitude_enabled,
                            programming_enabled,
                            ai_interview_enabled,
                            aptitude_minutes,
                            programming_minutes,
                            ai_interview_minutes,
                            ai_interview_max_questions,
                            total_paper_marks,
                            shortlist_min_marks,
                        ),
                    )
                    flash("Role created. You can now add questions for it.", "success")
                return redirect(url_for("roles"))

        role_question_sets = fetch_question_sets(conn, role["role_slug"] if role else "")

    return render_template(
        "role_form.html",
        role=role,
        role_question_sets=role_question_sets,
        company_name=COMPANY_NAME,
    )


@app.post("/roles/<int:role_id>/delete")
@require_tab("roles")
def delete_role(role_id):
    if not session.get("hr_is_admin"):
        flash("Only the main HR admin can archive roles.", "error")
        return redirect(request.referrer or url_for("roles"))
    with get_db() as conn:
        ensure_recycle_bin_table(conn)
        role = conn.execute("SELECT * FROM roles WHERE role_id = %s AND deleted_at IS NULL", (role_id,)).fetchone()
        if not role:
            flash("Role not found.", "error")
            return redirect(url_for("roles"))
        questions = conn.execute(
            "SELECT * FROM question_bank WHERE role_slug = %s AND deleted_at IS NULL ORDER BY question_id",
            (role["role_slug"],),
        ).fetchall()
        add_to_recycle_bin(
            conn,
            "Role",
            role_id,
            role["role_name"],
            {"role": dict(role), "questions": [dict(question) for question in questions]},
        )
        conn.execute(
            "UPDATE roles SET deleted_at = now(), deleted_by = %s WHERE role_id = %s",
            (session.get("hr_username", ""), role_id),
        )
        conn.execute(
            "UPDATE question_bank SET deleted_at = now(), deleted_by = %s, active = FALSE, updated_at = now() WHERE role_slug = %s AND deleted_at IS NULL",
            (session.get("hr_username", ""), role["role_slug"]),
        )
        flash("Role archived. It will be removed from the Archive after 1 month.", "success")
    return redirect(url_for("roles"))


@app.route("/users")
@require_admin
def users():
    with get_db() as conn:
        ensure_hr_user_table(conn)
        ensure_recycle_bin_table(conn)
        rows = conn.execute(
            """
            SELECT user_id, username, email, full_name, is_admin, tab_permissions, active, must_change_password, created_at
            FROM hr_portal_users
            WHERE deleted_at IS NULL
            ORDER BY is_admin DESC, full_name
            """
        ).fetchall()
    rows = [dict(row) for row in rows]
    for row in rows:
        row["permission_labels"] = [
            tab["label"]
            for tab in (PORTAL_TABS + ADMIN_TABS)
            if tab["key"] in normalize_tab_permissions(row.get("tab_permissions"), row["is_admin"])
        ]
    return render_template(
        "users.html",
        users=rows,
        company_name=COMPANY_NAME,
    )


@app.route("/users/new", methods=["GET", "POST"])
@require_admin
def new_user():
    created_password = ""
    mail_result = None
    form_values = {"full_name": "", "email": "", "username": "", "is_admin": False, "tab_permissions": DEFAULT_HR_TABS[:]}
    if request.method == "POST":
        full_name = request.form.get("full_name", "").strip()
        email = request.form.get("email", "").strip().lower()
        username = request.form.get("username", "").strip() or email
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")
        is_admin = bool(request.form.get("is_admin"))
        selected_tabs = request.form.getlist("tab_permissions")
        tab_permissions = ALL_PORTAL_TAB_KEYS[:] if is_admin else [tab for tab in selected_tabs if tab in DEFAULT_HR_TABS]
        form_values = {
            "full_name": full_name,
            "email": email,
            "username": username,
            "is_admin": is_admin,
            "tab_permissions": tab_permissions,
        }

        if not all([full_name, email, username, password, confirm_password]):
            flash("Name, email, username, password, and confirm password are required.", "error")
        elif password != confirm_password:
            flash("Password and confirm password do not match.", "error")
        elif len(password) < 8:
            flash("Password must be at least 8 characters.", "error")
        elif not tab_permissions:
            flash("Select at least one HR portal tab for this user.", "error")
        else:
            created_password = password
            try:
                with get_db() as conn:
                    ensure_hr_user_table(conn)
                    user = conn.execute(
                        """
                        INSERT INTO hr_portal_users
                            (username, email, full_name, password_hash, is_admin, tab_permissions, active, must_change_password)
                        VALUES (%s, %s, %s, %s, %s, %s, TRUE, FALSE)
                        RETURNING username, email, full_name
                        """,
                        (username, email, full_name, generate_password_hash(password), is_admin, Jsonb(tab_permissions)),
                    ).fetchone()
                try:
                    mail_result = send_hr_access_email(user, password)
                except Exception as exc:
                    mail_result = {"sent": False, "status": "failed", "error": str(exc)}
                if mail_result["sent"]:
                    flash("HR user created and username/password email sent.", "success")
                    return redirect(url_for("users"))
                flash("HR user created. Email was not sent, so share the username and password manually.", "success")
            except psycopg.errors.UniqueViolation:
                flash("A user with that username or email already exists.", "error")
                created_password = ""

    return render_template(
        "user_form.html",
        created_password=created_password,
        form_values=form_values,
        mail_result=mail_result,
        portal_url=HR_PORTAL_URL,
        portal_tabs=PORTAL_TABS,
        admin_tabs=ADMIN_TABS,
        company_name=COMPANY_NAME,
    )


@app.post("/users/<int:user_id>/toggle")
@require_admin
def toggle_user(user_id):
    with get_db() as conn:
        ensure_hr_user_table(conn)
        ensure_recycle_bin_table(conn)
        row = conn.execute("SELECT username, active FROM hr_portal_users WHERE user_id = %s AND deleted_at IS NULL", (user_id,)).fetchone()
        if not row:
            flash("User not found.", "error")
        elif row["username"] == session.get("hr_username"):
            flash("You cannot disable your own account.", "error")
        else:
            conn.execute(
                "UPDATE hr_portal_users SET active = %s, updated_at = now() WHERE user_id = %s",
                (not row["active"], user_id),
            )
            flash("User access updated.", "success")
    return redirect(url_for("users"))


@app.post("/users/<int:user_id>/delete")
@require_admin
def delete_user(user_id):
    with get_db() as conn:
        ensure_hr_user_table(conn)
        ensure_recycle_bin_table(conn)
        user = conn.execute("SELECT * FROM hr_portal_users WHERE user_id = %s AND deleted_at IS NULL", (user_id,)).fetchone()
        if not user:
            flash("User not found.", "error")
        elif user["username"] == session.get("hr_username"):
            flash("You cannot delete your own account.", "error")
        else:
            add_to_recycle_bin(conn, "User", user_id, user["full_name"], dict(user))
            conn.execute(
                """
                UPDATE hr_portal_users
                SET active = FALSE, deleted_at = now(), deleted_by = %s, updated_at = now()
                WHERE user_id = %s
                """,
                (session.get("hr_username", ""), user_id),
            )
            flash("User archived. It will be removed from the Archive after 1 month.", "success")
    return redirect(url_for("users"))


@app.post("/users/<int:user_id>/reset-password")
@require_admin
def reset_user_password(user_id):
    temporary_password = secrets.token_urlsafe(9)
    with get_db() as conn:
        ensure_hr_user_table(conn)
        ensure_recycle_bin_table(conn)
        user = conn.execute(
            "SELECT username, email, full_name FROM hr_portal_users WHERE user_id = %s AND deleted_at IS NULL",
            (user_id,),
        ).fetchone()
        if not user:
            flash("User not found.", "error")
            return redirect(url_for("users"))
        conn.execute(
            """
            UPDATE hr_portal_users
            SET password_hash = %s, must_change_password = TRUE, updated_at = now()
            WHERE user_id = %s
            """,
            (generate_password_hash(temporary_password), user_id),
        )
    try:
        mail_result = send_hr_access_email(user, temporary_password)
        if mail_result["sent"]:
            flash("Temporary password reset and emailed.", "success")
        else:
            flash(f"Temporary password reset: {temporary_password}", "success")
    except Exception as exc:
        flash(f"Temporary password reset: {temporary_password}. Email failed: {exc}", "error")
    return redirect(url_for("users"))


@app.route("/settings/smtp", methods=["GET", "POST"])
@require_admin
def smtp_settings():
    settings = {
        "SMTP_HOST": SMTP_HOST,
        "SMTP_PORT": str(SMTP_PORT),
        "SMTP_USER": SMTP_USER,
        "SMTP_PASSWORD": "",
        "SMTP_FROM": SMTP_FROM,
    }
    if request.method == "POST":
        submitted = {
            "SMTP_HOST": request.form.get("smtp_host", "").strip(),
            "SMTP_PORT": request.form.get("smtp_port", "587").strip() or "587",
            "SMTP_USER": request.form.get("smtp_user", "").strip(),
            "SMTP_FROM": request.form.get("smtp_from", "").strip(),
        }
        password = request.form.get("smtp_password", "")
        if password:
            submitted["SMTP_PASSWORD"] = password.replace(" ", "").strip()
        else:
            submitted["SMTP_PASSWORD"] = SMTP_PASSWORD

        if not all([submitted["SMTP_HOST"], submitted["SMTP_PORT"], submitted["SMTP_USER"], submitted["SMTP_PASSWORD"], submitted["SMTP_FROM"] or submitted["SMTP_USER"]]):
            flash("SMTP host, port, user, password, and from email are required.", "error")
        else:
            try:
                int(submitted["SMTP_PORT"])
                update_env_file(submitted)
                apply_smtp_settings(submitted)
                flash("SMTP settings saved.", "success")
                if request.form.get("send_test") == "yes":
                    test_user = {
                        "email": SMTP_FROM,
                        "full_name": session.get("hr_full_name") or session.get("hr_username") or "HR Admin",
                        "username": session.get("hr_username") or "hr",
                    }
                    result = send_hr_access_email(test_user, "SMTP test only")
                    if result["sent"]:
                        flash("SMTP test email sent successfully.", "success")
                    else:
                        flash(f"SMTP test email was not sent. {friendly_smtp_error(result['error'])}", "error")
                return redirect(url_for("smtp_settings"))
            except Exception as exc:
                flash(f"SMTP settings saved, but test email failed. {friendly_smtp_error(exc)}", "error")

        settings.update(
            {
                "SMTP_HOST": submitted["SMTP_HOST"],
                "SMTP_PORT": submitted["SMTP_PORT"],
                "SMTP_USER": submitted["SMTP_USER"],
                "SMTP_FROM": submitted["SMTP_FROM"],
            }
        )

    configured = all([SMTP_HOST, SMTP_USER, SMTP_PASSWORD, SMTP_FROM])
    return render_template(
        "smtp_settings.html",
        settings=settings,
        configured=configured,
        company_name=COMPANY_NAME,
    )


@app.route("/questions")
@require_tab("question_bank")
def questions():
    role_slug = request.args.get("role_slug", "")
    question_set = request.args.get("question_set", "")
    section = request.args.get("section", "")
    active = request.args.get("active", "")
    with get_db() as conn:
        roles = fetch_roles(conn)
        selected_role = next((role for role in roles if role["role_slug"] == role_slug), None)
        question_sets = fetch_question_sets(conn, role_slug=role_slug)
        rows = fetch_questions(conn, role_slug=role_slug, question_set=question_set, section=section, active=active)
        
        conf_str = str(selected_role.get("allowed_question_sets") or "").strip() if selected_role else ""
        if conf_str and conf_str.lower() != "all":
            conf_sets = [s.strip().lower() for s in conf_str.split(",") if s.strip()]
        else:
            conf_sets = []

        set_names = []
        for q in rows:
            s_name = str(q.get("question_set") or "Set 1").strip()
            if s_name not in set_names:
                set_names.append(s_name)

        for c in conf_sets:
            c_label = c.title() if c.startswith("set") else c.upper()
            if not any(s.lower() == c for s in set_names):
                set_names.append(c_label)

        set_names.sort(key=lambda s: (0 if any(s.lower() == c for c in conf_sets) else 1, s))

        grouped_questions = []
        for s_name in set_names:
            s_rows = [q for q in rows if str(q.get("question_set") or "Set 1").strip().lower() == s_name.lower()]
            grouped_questions.append((s_name, s_rows))

    return render_template(
        "questions.html",
        questions=rows,
        grouped_questions=grouped_questions,
        roles=roles,
        selected_role=selected_role,
        question_sets=question_sets,
        sections=QUESTION_SECTIONS,
        filters={"role_slug": role_slug, "question_set": question_set, "section": section, "active": active},
        company_name=COMPANY_NAME,
    )


@app.post("/questions/paper-settings")
@require_tab("question_bank")
def update_question_paper_settings():
    role_slug = request.form.get("role_slug", "").strip()
    if not role_slug:
        flash("Select a role before saving paper settings.", "error")
        return redirect(url_for("questions"))
    paper_set_selection = request.form.get("paper_set_selection", "all").strip()
    if paper_set_selection == "all":
        allowed_question_sets = ""
    elif paper_set_selection == "custom":
        allowed_question_sets = ", ".join(parse_question_sets(request.form.get("custom_question_sets", "")))
    else:
        allowed_question_sets = paper_set_selection

    total_paper_questions = clean_minutes(request.form.get("total_paper_questions"), 30)
    total_paper_marks = clean_mark_value(request.form.get("total_paper_marks"), 0)
    shortlist_min_marks = clean_mark_value(request.form.get("shortlist_min_marks"), 0)
    with get_db() as conn:
        ensure_role_eligibility_columns(conn)
        row = conn.execute(
            "SELECT role_id FROM roles WHERE role_slug = %s AND deleted_at IS NULL",
            (role_slug,),
        ).fetchone()
        if not row:
            flash("Role not found.", "error")
        else:
            conn.execute(
                """
                UPDATE roles
                SET allowed_question_sets = %s,
                    total_paper_questions = %s,
                    total_paper_marks = %s,
                    shortlist_min_marks = %s
                WHERE role_slug = %s
                """,
                (allowed_question_sets, total_paper_questions, total_paper_marks, shortlist_min_marks, role_slug),
            )
            flash("Candidate question paper settings saved.", "success")
    return redirect(url_for("questions", role_slug=role_slug))


@app.route("/interview-timings", methods=["GET", "POST"])
@require_tab("interview_timings")
def interview_timings():
    selected_role_id = request.form.get("role_id", request.args.get("role_id", "all")).strip()
    aptitude_minutes = clean_minutes(request.form.get("aptitude_minutes"), 20)
    programming_minutes = clean_minutes(request.form.get("programming_minutes"), 20)
    ai_interview_minutes = clean_minutes(request.form.get("ai_interview_minutes"), 25)
    ai_interview_max_questions = min(clean_minutes(request.form.get("ai_interview_max_questions"), 15), 15)
    ai_question_seconds = clean_minutes(request.form.get("ai_question_seconds"), 90)

    with get_db() as conn:
        roles = fetch_roles(conn)

        if request.method == "POST":
            if selected_role_id == "all":
                conn.execute(
                    """
                    UPDATE roles
                    SET aptitude_minutes = %s,
                        programming_minutes = %s,
                        ai_interview_minutes = %s,
                        ai_interview_max_questions = %s,
                        ai_question_seconds = %s
                    WHERE deleted_at IS NULL
                    """,
                    (aptitude_minutes, programming_minutes, ai_interview_minutes, ai_interview_max_questions, ai_question_seconds),
                )
                flash("Interview timing saved for all roles.", "success")
                return redirect(url_for("interview_timings", role_id="all"))

            if not selected_role_id.isdigit():
                flash("Select a valid role before saving interview timing.", "error")
                return redirect(url_for("interview_timings"))

            role = conn.execute(
                "SELECT role_name FROM roles WHERE role_id = %s AND deleted_at IS NULL",
                (selected_role_id,),
            ).fetchone()
            if not role:
                flash("Select a valid role before saving interview timing.", "error")
                return redirect(url_for("interview_timings"))

            conn.execute(
                """
                UPDATE roles
                SET aptitude_minutes = %s,
                    programming_minutes = %s,
                    ai_interview_minutes = %s,
                    ai_interview_max_questions = %s,
                    ai_question_seconds = %s
                WHERE role_id = %s
                """,
                (aptitude_minutes, programming_minutes, ai_interview_minutes, ai_interview_max_questions, ai_question_seconds, selected_role_id),
            )
            flash(f"Interview timing saved for {role['role_name']}.", "success")
            return redirect(url_for("interview_timings", role_id=selected_role_id))

    selected_role = next((role for role in roles if str(role["role_id"]) == selected_role_id), None)
    default_aptitude = selected_role["aptitude_minutes"] if selected_role else 20
    default_programming = selected_role["programming_minutes"] if selected_role else 20
    default_ai_interview = selected_role["ai_interview_minutes"] if selected_role else 25
    default_ai_questions = selected_role["ai_interview_max_questions"] if selected_role else 15
    default_ai_question_seconds = selected_role["ai_question_seconds"] if selected_role else 90
    return render_template(
        "interview_timings.html",
        roles=roles,
        selected_role=selected_role,
        selected_role_id=selected_role_id,
        default_aptitude=default_aptitude,
        default_programming=default_programming,
        default_ai_interview=default_ai_interview,
        default_ai_questions=default_ai_questions,
        default_ai_question_seconds=default_ai_question_seconds,
        company_name=COMPANY_NAME,
    )


@app.route("/proctored-settings", methods=["GET", "POST"])
@require_tab("proctored_settings")
def proctored_settings():
    with get_db() as conn:
        settings = fetch_proctoring_settings(conn)
        if request.method == "POST":
            protected_test_enabled = bool(request.form.get("protected_test_enabled"))
            tab_switch_enabled = bool(request.form.get("tab_switch_enabled"))
            focus_warning_enabled = bool(request.form.get("focus_warning_enabled"))
            camera_warning_enabled = bool(request.form.get("camera_warning_enabled"))
            multiple_face_warning_enabled = bool(request.form.get("multiple_face_warning_enabled"))
            aptitude_round_enabled = bool(request.form.get("aptitude_round_enabled"))
            programming_round_enabled = bool(request.form.get("programming_round_enabled"))
            ai_interview_round_enabled = bool(request.form.get("ai_interview_round_enabled"))
            tab_switch_limit = clean_limit(request.form.get("tab_switch_limit"), 5)
            warning_limit = clean_limit(request.form.get("warning_limit"), 10)
            conn.execute(
                """
                UPDATE proctoring_settings
                SET protected_test_enabled = %s,
                    tab_switch_enabled = %s,
                    focus_warning_enabled = %s,
                    camera_warning_enabled = %s,
                    multiple_face_warning_enabled = %s,
                    aptitude_round_enabled = %s,
                    programming_round_enabled = %s,
                    ai_interview_round_enabled = %s,
                    tab_switch_limit = %s,
                    warning_limit = %s,
                    updated_at = now()
                WHERE settings_id = 1
                """,
                (
                    protected_test_enabled,
                    tab_switch_enabled,
                    focus_warning_enabled,
                    camera_warning_enabled,
                    multiple_face_warning_enabled,
                    aptitude_round_enabled,
                    programming_round_enabled,
                    ai_interview_round_enabled,
                    tab_switch_limit,
                    warning_limit,
                ),
            )
            flash("Protected and round settings saved.", "success")
            return redirect(url_for("proctored_settings"))
    return render_template(
        "proctored_settings.html",
        settings=settings,
        company_name=COMPANY_NAME,
    )


@app.route("/questions/new", methods=["GET", "POST"])
@require_tab("question_bank")
def new_question():
    return save_question()


@app.route("/questions/import", methods=["GET", "POST"])
@require_tab("question_bank")
def import_questions():
    with get_db() as conn:
        roles = fetch_roles(conn)
        if request.method == "POST":
            uploaded_file = request.files.get("question_file")
            if not uploaded_file or not uploaded_file.filename:
                flash("Please choose an Excel, CSV, or Word question file.", "error")
            else:
                try:
                    selected_role_slug = request.form.get("selected_role_slug", "").strip()
                    role_slug = selected_role_slug if selected_role_slug != "new" else request.form.get("role_slug", "").strip()
                    role_name = request.form.get("role_name", "").strip()
                    if selected_role_slug and selected_role_slug != "new":
                        matched_role = next((r for r in roles if r["role_slug"] == selected_role_slug), None)
                        if matched_role:
                            role_name = matched_role["role_name"]
                            role_slug = matched_role["role_slug"]
                    if role_slug and not role_name:
                        role_name = role_slug.replace("-", " ").title()

                    defaults = {
                        "role_name": role_name,
                        "role_slug": role_slug,
                        "question_set": request.form.get("question_set", "").strip() or "Set 1",
                        "topic": request.form.get("topic", "").strip(),
                        "difficulty": request.form.get("difficulty", "").strip() or "Medium",
                        "marks": request.form.get("marks", "").strip() or "5",
                        "active": "TRUE",
                    }
                    rows = read_import_rows(
                        uploaded_file,
                        defaults=defaults,
                        answer_key_file=request.files.get("answer_key_file"),
                    )
                    if not rows:
                        raise ValueError("The uploaded file does not contain any question rows.")
                    if request.form.get("replace_set") == "on":
                        r_slug = slugify(defaults.get("role_slug") or defaults.get("role_name"))
                        q_set = first_question_set(defaults.get("question_set") or "Set 1")
                        if r_slug:
                            conn.execute(
                                "DELETE FROM question_bank WHERE role_slug = %s AND question_set = %s",
                                (r_slug, q_set),
                            )
                    result = import_question_rows(conn, rows, defaults=defaults)
                    flash(
                        f"Imported {result['questions']} questions across {len(result['role_slugs'])} role(s). New roles created: {result['roles']}.",
                        "success",
                    )
                    return redirect(url_for("questions", role_slug=role_slug or ""))
                except Exception as exc:
                    flash(str(exc), "error")
        return render_template(
            "question_import.html",
            roles=roles,
            columns=QUESTION_IMPORT_COLUMNS,
            company_name=COMPANY_NAME,
        )


@app.route("/questions/<int:question_id>/edit", methods=["GET", "POST"])
@require_tab("question_bank")
def edit_question(question_id):
    return save_question(question_id)


def save_question(question_id=None):
    with get_db() as conn:
        roles = fetch_roles(conn)
        question = None
        selected_role_slug = request.args.get("role_slug", "").strip()
        if question_id:
            ensure_recycle_bin_table(conn)
            question = conn.execute("SELECT * FROM question_bank WHERE question_id = %s AND deleted_at IS NULL", (question_id,)).fetchone()
            if not question:
                flash("Question not found.", "error")
                return redirect(url_for("questions"))
            selected_role_slug = question["role_slug"]

        if request.method == "POST":
            role_slug = request.form.get("role_slug", "").strip()
            question_set = first_question_set(request.form.get("question_set", "Set 1"))
            section = request.form.get("section", "").strip()
            topic = request.form.get("topic", "").strip()
            question_code = request.form.get("question_code", "").strip() or None
            difficulty = request.form.get("difficulty", "Medium").strip()
            question_text = request.form.get("question_text", "").strip()
            correct_answer = request.form.get("correct_answer", "").strip()
            options = parse_lines(request.form.get("options", ""))
            keywords = parse_lines(request.form.get("keywords", ""))
            marks = int(request.form.get("marks", 5) or 5)
            time_limit_seconds = int(request.form.get("time_limit_seconds", 90) or 90)
            active = bool(request.form.get("active"))

            if not all([role_slug, section, topic, question_text, correct_answer]):
                flash("Role, section, topic, question, and answer are required.", "error")
            elif question_id:
                conn.execute(
                    """
                    UPDATE question_bank
                    SET question_code = %s, role_slug = %s, question_set = %s, section = %s, topic = %s,
                        difficulty = %s, question_text = %s, options = %s, correct_answer = %s,
                        keywords = %s, marks = %s, time_limit_seconds = %s, active = %s, updated_at = now()
                    WHERE question_id = %s
                    """,
                    (
                        question_code,
                        role_slug,
                        question_set,
                        section,
                        topic,
                        difficulty,
                        question_text,
                        Jsonb(options),
                        correct_answer,
                        Jsonb(keywords),
                        marks,
                        time_limit_seconds,
                        active,
                        question_id,
                    ),
                )
                flash("Question updated.", "success")
                return redirect(url_for("questions", role_slug=role_slug, question_set=question_set, section=section))
            else:
                conn.execute(
                    """
                    INSERT INTO question_bank
                        (question_code, role_slug, question_set, section, topic, difficulty, question_text,
                         options, correct_answer, keywords, marks, time_limit_seconds, active, updated_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now())
                    """,
                    (
                        question_code,
                        role_slug,
                        question_set,
                        section,
                        topic,
                        difficulty,
                        question_text,
                        Jsonb(options),
                        correct_answer,
                        Jsonb(keywords),
                        marks,
                        time_limit_seconds,
                        active,
                    ),
                )
                flash("Question created.", "success")
                return redirect(url_for("questions", role_slug=role_slug, question_set=question_set, section=section))

    return render_template(
        "question_form.html",
        question=question,
        roles=roles,
        selected_role_slug=selected_role_slug,
        sections=SECTION_COUNTS,
        company_name=COMPANY_NAME,
    )


@app.post("/questions/<int:question_id>/toggle")
@require_tab("question_bank")
def toggle_question(question_id):
    with get_db() as conn:
        ensure_recycle_bin_table(conn)
        row = conn.execute("SELECT active FROM question_bank WHERE question_id = %s AND deleted_at IS NULL", (question_id,)).fetchone()
        if row:
            conn.execute("UPDATE question_bank SET active = %s, updated_at = now() WHERE question_id = %s", (not row["active"], question_id))
            flash("Question status changed.", "success")
    return redirect(request.referrer or url_for("questions"))


@app.post("/questions/<int:question_id>/delete")
@require_tab("question_bank")
def delete_question(question_id):
    if not session.get("hr_is_admin"):
        flash("Only the main HR admin can archive questions.", "error")
        return redirect(request.referrer or url_for("questions"))
    with get_db() as conn:
        ensure_recycle_bin_table(conn)
        question = conn.execute("SELECT * FROM question_bank WHERE question_id = %s AND deleted_at IS NULL", (question_id,)).fetchone()
        if not question:
            flash("Question not found.", "error")
        else:
            add_to_recycle_bin(conn, "Question", question_id, question["topic"], dict(question))
            conn.execute(
                """
                UPDATE question_bank
                SET active = FALSE, deleted_at = now(), deleted_by = %s, updated_at = now()
                WHERE question_id = %s
                """,
                (session.get("hr_username", ""), question_id),
            )
            flash("Question archived. It will be removed from the Archive after 1 month.", "success")
    return redirect(request.referrer or url_for("questions"))


@app.route("/recycle-bin")
@require_admin
def recycle_bin():
    with get_db() as conn:
        ensure_recycle_bin_table(conn)
        purge_expired_recycle_bin(conn)
        rows = conn.execute(
            """
            SELECT recycle_id, item_type, item_id, display_name, deleted_by, deleted_at, purge_after
            FROM recycle_bin
            ORDER BY deleted_at DESC
            """
        ).fetchall()
    return render_template(
        "recycle_bin.html",
        items=rows,
        company_name=COMPANY_NAME,
    )


@app.post("/recycle-bin/<int:recycle_id>/restore")
@require_admin
def restore_from_recycle_bin(recycle_id):
    with get_db() as conn:
        item, error = restore_recycle_item(conn, recycle_id)
    if error:
        flash(error, "error")
    else:
        flash(f"{item['item_type']} restored successfully.", "success")
    return redirect(url_for("recycle_bin"))


@app.post("/recycle-bin/restore-selected")
@require_admin
def restore_selected_from_recycle_bin():
    selected_ids = request.form.getlist("recycle_ids")
    if not selected_ids:
        flash("Select at least one archived item to restore.", "error")
        return redirect(url_for("recycle_bin"))

    restored = 0
    failed = []
    with get_db() as conn:
        for recycle_id in dict.fromkeys(selected_ids):
            item, error = restore_recycle_item(conn, recycle_id)
            if error:
                failed.append(error)
            elif item:
                restored += 1
    if restored:
        flash(f"Restored {restored} archived item(s).", "success")
    for error in failed[:3]:
        flash(error, "error")
    return redirect(url_for("recycle_bin"))


@app.post("/recycle-bin/<int:recycle_id>/delete")
@require_admin
def delete_from_recycle_bin(recycle_id):
    with get_db() as conn:
        deleted = conn.execute("DELETE FROM recycle_bin WHERE recycle_id = %s", (recycle_id,)).rowcount
    if deleted:
        flash("Archived item permanently deleted.", "success")
    else:
        flash("Archive item was not found.", "error")
    return redirect(url_for("recycle_bin"))


@app.post("/recycle-bin/delete-selected")
@require_admin
def delete_selected_from_recycle_bin():
    selected_ids = [int(item) for item in request.form.getlist("recycle_ids") if str(item).isdigit()]
    if not selected_ids:
        flash("Select at least one archived item to delete.", "error")
        return redirect(url_for("recycle_bin"))
    with get_db() as conn:
        deleted = conn.execute(
            "DELETE FROM recycle_bin WHERE recycle_id = ANY(%s)",
            (list(dict.fromkeys(selected_ids)),),
        ).rowcount
    flash(f"Permanently deleted {deleted} archived item(s).", "success")
    return redirect(url_for("recycle_bin"))


@app.route("/download/report/<interview_id>")
@require_tab("candidates")
def download_report(interview_id):
    with get_db() as conn:
        row = conn.execute("SELECT report_path FROM interviews WHERE interview_id = %s", (interview_id,)).fetchone()
    path = safe_project_file(row["report_path"] if row else "", REPORT_DIR)
    if not path:
        flash("Report file is not available.", "error")
        return redirect(url_for("candidates"))
    return send_file(path, as_attachment=True)


@app.route("/view/report/<interview_id>")
@require_tab("candidates")
def view_report(interview_id):
    report, path, preview_text = artifact_context(interview_id, "report")
    if not report or not path:
        flash("Report file is not available.", "error")
        return redirect(url_for("candidates"))
    return render_template(
        "artifact_view.html",
        artifact_type="report",
        title="Candidate Report",
        item=report,
        file_path=path,
        preview_text=preview_text,
        inline_url=url_for("inline_report", interview_id=interview_id),
        download_url=url_for("download_report", interview_id=interview_id),
        company_name=COMPANY_NAME,
    )


@app.route("/candidates/<interview_id>/mark-splitup")
@require_tab("candidates")
def candidate_mark_splitup(interview_id):
    with get_db() as conn:
        report = fetch_report_detail(conn, interview_id)
        splitup = fetch_mark_splitup(conn, interview_id) if report else None
    if not report:
        flash("Candidate interview is not available.", "error")
        return redirect(url_for("candidates"))
    return render_template(
        "candidate_mark_splitup.html",
        item=enrich_candidate_reports([report])[0],
        splitup=splitup,
        company_name=COMPANY_NAME,
    )


@app.route("/download/ai-interview-report/<interview_id>")
@require_tab("candidates")
def download_ai_interview_report(interview_id):
    with get_db() as conn:
        row = conn.execute("SELECT ai_interview_report_path FROM interviews WHERE interview_id = %s", (interview_id,)).fetchone()
    path = safe_project_file(row["ai_interview_report_path"] if row else "", REPORT_DIR)
    if not path:
        flash("AI HR interview report file is not available.", "error")
        return redirect(url_for("candidates"))
    return send_file(path, as_attachment=True)


@app.route("/view/ai-interview-report/<interview_id>")
@require_tab("candidates")
def view_ai_interview_report(interview_id):
    report, path, preview_text = artifact_context(interview_id, "ai_interview_report")
    if not report or not path:
        flash("AI HR interview report file is not available.", "error")
        return redirect(url_for("candidates"))
    return render_template(
        "artifact_view.html",
        artifact_type="ai_interview_report",
        title="AI HR Interview Report",
        item=report,
        file_path=path,
        preview_text=preview_text,
        inline_url=url_for("inline_ai_interview_report", interview_id=interview_id),
        download_url=url_for("download_ai_interview_report", interview_id=interview_id),
        company_name=COMPANY_NAME,
    )


@app.route("/inline/report/<interview_id>")
@require_tab("candidates")
def inline_report(interview_id):
    _, path, _ = artifact_context(interview_id, "report")
    if not path:
        flash("Report file is not available.", "error")
        return redirect(url_for("candidates"))
    return send_file(path, as_attachment=False)


@app.route("/inline/ai-interview-report/<interview_id>")
@require_tab("candidates")
def inline_ai_interview_report(interview_id):
    _, path, _ = artifact_context(interview_id, "ai_interview_report")
    if not path:
        flash("AI HR interview report file is not available.", "error")
        return redirect(url_for("candidates"))
    return send_file(path, as_attachment=False)


@app.route("/download/ai-interview-audio/<interview_id>")
@require_tab("candidates")
def download_ai_interview_audio(interview_id):
    with get_db() as conn:
        row = conn.execute("SELECT ai_interview_audio_path FROM interviews WHERE interview_id = %s", (interview_id,)).fetchone()
    path = safe_project_file(row["ai_interview_audio_path"] if row else "", REPORT_DIR)
    if not path:
        flash("AI HR candidate audio file is not available.", "error")
        return redirect(url_for("candidates"))
    return send_file(path, as_attachment=True)


@app.route("/view/ai-interview-audio/<interview_id>")
@require_tab("candidates")
def view_ai_interview_audio(interview_id):
    report, path, preview_text = artifact_context(interview_id, "ai_interview_audio")
    if not report or not path:
        flash("AI HR candidate audio file is not available.", "error")
        return redirect(url_for("candidates"))
    return render_template(
        "artifact_view.html",
        artifact_type="ai_interview_audio",
        title="AI HR Candidate Audio Recording",
        item=report,
        file_path=path,
        preview_text=preview_text,
        inline_url=url_for("inline_ai_interview_audio", interview_id=interview_id),
        download_url=url_for("download_ai_interview_audio", interview_id=interview_id),
        company_name=COMPANY_NAME,
    )


@app.route("/inline/ai-interview-audio/<interview_id>")
@require_tab("candidates")
def inline_ai_interview_audio(interview_id):
    _, path, _ = artifact_context(interview_id, "ai_interview_audio")
    if not path:
        flash("AI HR candidate audio file is not available.", "error")
        return redirect(url_for("candidates"))
    return send_file(path, as_attachment=False)


@app.route("/download/resume/<interview_id>")
@require_tab("candidates")
def download_resume(interview_id):
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT u.resume_path
            FROM interviews i
            JOIN users u ON u.user_id = i.user_id
            WHERE i.interview_id = %s
            """,
            (interview_id,),
        ).fetchone()
    path = safe_project_file(row["resume_path"] if row else "", RESUME_DIR)
    if not path:
        flash("Resume file is not available.", "error")
        return redirect(url_for("candidates"))
    return send_file(path, as_attachment=True)


@app.route("/view/resume/<interview_id>")
@require_tab("candidates")
def view_resume(interview_id):
    report, path, preview_text = artifact_context(interview_id, "resume")
    if not report or not path:
        flash("Resume file is not available.", "error")
        return redirect(url_for("candidates"))
    return render_template(
        "artifact_view.html",
        artifact_type="resume",
        title="Candidate Resume",
        item=report,
        file_path=path,
        preview_text=preview_text,
        inline_url=url_for("inline_resume", interview_id=interview_id),
        download_url=url_for("download_resume", interview_id=interview_id),
        company_name=COMPANY_NAME,
    )


@app.route("/inline/resume/<interview_id>")
@require_tab("candidates")
def inline_resume(interview_id):
    _, path, _ = artifact_context(interview_id, "resume")
    if not path:
        flash("Resume file is not available.", "error")
        return redirect(url_for("candidates"))
    return send_file(path, as_attachment=False)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", "5050")), debug=True)
