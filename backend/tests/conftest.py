from __future__ import annotations

import email
import io
import os
import socketserver
import threading
import uuid
from collections.abc import Generator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session, sessionmaker

from alembic import command
from app.core.clock import set_clock_override
from app.core.config import PROJECT_ROOT, get_settings
from app.core.database import configure_engine, get_db
from app.core.security import hash_password, rate_limiter
from app.main import app
from app.models import User
from app.services.checklist import ensure_room_types_seeded
from app.services.storage import LocalPrivateStorage, set_storage_override


def _load_dotenv_map() -> dict[str, str]:
    env_file = PROJECT_ROOT / ".env"
    mapping: dict[str, str] = {}
    if env_file.is_file():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            mapping[k.strip()] = v.strip()
    return mapping


@dataclass
class CapturedEmail:
    mail_from: str
    rcpt_to: list[str]
    raw_bytes: bytes
    parsed: email.message.EmailMessage


@dataclass
class LocalSmtpSink:
    port: int
    messages: list[CapturedEmail] = field(default_factory=list)
    fail_mode: str | None = None  # None | "reject" | "disconnect_after_data"
    _server: socketserver.TCPServer | None = None
    _thread: threading.Thread | None = None

    def clear(self) -> None:
        self.messages.clear()


def _start_smtp_sink() -> LocalSmtpSink:
    sink = LocalSmtpSink(port=0)

    class Handler(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            self.wfile.write(b"220 local-mailpit-sink ESMTP ready\r\n")
            self.wfile.flush()
            mail_from = ""
            rcpts: list[str] = []
            while True:
                line = self.rfile.readline()
                if not line:
                    break
                cmd = line.decode("utf-8", errors="replace").strip()
                upper = cmd.upper()
                if upper.startswith("EHLO") or upper.startswith("HELO"):
                    self.wfile.write(b"250-local-mailpit-sink\r\n250 OK\r\n")
                elif upper.startswith("MAIL FROM:"):
                    mail_from = cmd[10:].strip(" <>")
                    self.wfile.write(b"250 OK\r\n")
                elif upper.startswith("RCPT TO:"):
                    if sink.fail_mode == "reject":
                        self.wfile.write(b"550 5.1.1 Mailbox unavailable\r\n")
                    else:
                        rcpts.append(cmd[8:].strip(" <>"))
                        self.wfile.write(b"250 OK\r\n")
                elif upper == "DATA":
                    self.wfile.write(b"354 End data with <CR><LF>.<CR><LF>\r\n")
                    self.wfile.flush()
                    buf = bytearray()
                    while True:
                        dline = self.rfile.readline()
                        if not dline or dline in (b".\r\n", b".\n"):
                            break
                        if dline.startswith(b".."):
                            dline = dline[1:]
                        buf.extend(dline)
                    if sink.fail_mode == "disconnect_after_data":
                        # Simulate connection lost right after DATA before 250 ACK
                        self.connection.close()
                        break
                    raw = bytes(buf)
                    parsed = email.message_from_bytes(raw, policy=email.policy.default)
                    sink.messages.append(
                        CapturedEmail(
                            mail_from=mail_from,
                            rcpt_to=list(rcpts),
                            raw_bytes=raw,
                            parsed=parsed,
                        )
                    )
                    mail_from = ""
                    rcpts = []
                    self.wfile.write(b"250 2.0.0 Message accepted\r\n")
                elif upper == "RSET":
                    mail_from = ""
                    rcpts = []
                    self.wfile.write(b"250 OK\r\n")
                elif upper == "QUIT":
                    self.wfile.write(b"221 Bye\r\n")
                    self.wfile.flush()
                    break
                else:
                    self.wfile.write(b"250 OK\r\n")
                self.wfile.flush()

    class ThreadedTCPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
        allow_reuse_address = True
        daemon_threads = True

    server = ThreadedTCPServer(("127.0.0.1", 0), Handler)
    sink.port = server.server_address[1]
    sink._server = server
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    sink._thread = t
    return sink


def make_synthetic_jpeg(label: str, color: tuple[int, int, int], width: int = 800, height: int = 600) -> bytes:
    img = Image.new("RGB", (width, height), color)
    draw = ImageDraw.Draw(img)
    draw.rectangle([(20, 20), (width - 20, height - 20)], outline=(255, 255, 255), width=6)
    draw.text((40, 40), f"{label} [{uuid.uuid4().hex[:6]}]", fill=(255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


@pytest.fixture(scope="session")
def smtp_sink() -> Generator[LocalSmtpSink, None, None]:
    sink = _start_smtp_sink()
    os.environ["SMTP_HOST"] = "127.0.0.1"
    os.environ["SMTP_PORT"] = str(sink.port)
    os.environ["SMTP_SECURITY"] = "none"
    os.environ["SMTP_USERNAME"] = ""
    os.environ["SMTP_PASSWORD"] = ""
    os.environ["SMTP_FROM"] = "reports@example.test"
    os.environ["APP_ENV"] = "test"
    get_settings.cache_clear()
    try:
        yield sink
    finally:
        if sink._server:
            sink._server.shutdown()
            sink._server.server_close()


@pytest.fixture(scope="session")
def test_engine(smtp_sink: LocalSmtpSink):
    env_map = _load_dotenv_map()
    app_db = env_map.get("POSTGRES_DB", "digi_room_inspect")
    test_db = os.environ.get("TEST_DB_NAME", env_map.get("TEST_DB_NAME", "digi_room_inspect_test"))
    test_user = os.environ.get("TEST_DB_USER", env_map.get("TEST_DB_USER", "dri_test"))
    test_pw = os.environ.get("TEST_DB_PASSWORD", env_map.get("TEST_DB_PASSWORD", ""))
    db_host = os.environ.get("DB_HOST", env_map.get("DB_HOST", "127.0.0.1"))
    db_port = int(os.environ.get("DB_PORT", env_map.get("DB_PORT", "55432")))

    # Fail closed if test connection points at the application database
    if test_db == app_db:
        raise RuntimeError(f"Refusing to run tests against application database '{app_db}'")

    os.environ["POSTGRES_DB"] = test_db
    os.environ["POSTGRES_USER"] = test_user
    os.environ["POSTGRES_PASSWORD"] = test_pw
    os.environ["DB_HOST"] = db_host
    os.environ["DB_PORT"] = str(db_port)
    os.environ["COOKIE_SECURE"] = "false"
    os.environ["RATE_LIMIT_ENABLED"] = "false"
    get_settings.cache_clear()

    url = URL.create(
        "postgresql+psycopg",
        username=test_user,
        password=test_pw,
        host=db_host,
        port=db_port,
        database=test_db,
    )
    engine = create_engine(url, future=True, pool_pre_ping=True)
    configure_engine(engine)

    alembic_cfg = Config(str(PROJECT_ROOT / "backend" / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(PROJECT_ROOT / "backend" / "alembic"))
    with engine.begin() as conn:
        alembic_cfg.attributes["connection"] = conn
        command.upgrade(alembic_cfg, "head")

    yield engine
    engine.dispose()


@pytest.fixture()
def db_session(test_engine, tmp_path: Path, smtp_sink: LocalSmtpSink) -> Generator[Session, None, None]:
    # Clean database between tests using TRUNCATE ... CASCADE (triggers don't block TRUNCATE)
    tables = [
        "deliveries",
        "daily_dispatches",
        "reports",
        "annotations",
        "photos",
        "answers",
        "issues",
        "inspections",
        "roster",
        "shifts",
        "room_versions",
        "rooms",
        "checklist_versions",
        "report_recipients",
        "assignments",
        "property_versions",
        "properties",
        "idempotency_keys",
        "jobs",
        "audit_events",
        "worker_heartbeats",
        "account_tokens",
        "sessions",
        "users",
        "room_types",
    ]
    with test_engine.begin() as conn:
        conn.execute(text(f"TRUNCATE TABLE {', '.join(tables)} RESTART IDENTITY CASCADE"))

    rate_limiter.reset()
    smtp_sink.clear()
    smtp_sink.fail_mode = None
    set_clock_override(lambda: datetime(2026, 12, 19, 8, 30, 0, tzinfo=UTC))

    storage = LocalPrivateStorage(tmp_path / "private")
    set_storage_override(storage)

    factory = sessionmaker(bind=test_engine, autoflush=False, autocommit=False, expire_on_commit=False)
    session = factory()
    ensure_room_types_seeded(session)
    session.commit()
    try:
        yield session
    finally:
        session.close()
        set_clock_override(None)
        set_storage_override(None)


@pytest.fixture()
def make_client(test_engine):
    factory = sessionmaker(bind=test_engine, autoflush=False, autocommit=False, expire_on_commit=False)

    def _override_db():
        s = factory()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = _override_db
    clients: list[TestClient] = []

    def _create() -> TestClient:
        c = TestClient(app)
        clients.append(c)
        return c

    yield _create
    app.dependency_overrides.pop(get_db, None)
    for c in clients:
        c.close()


def seed_user(
    db: Session,
    *,
    name: str,
    email_addr: str,
    password: str,
    role: str,
    verified: bool = True,
) -> User:
    u = User(
        name=name,
        email=email_addr.lower(),
        password_hash=hash_password(password),
        role=role,
        active=True,
        verified_at=datetime(2026, 12, 19, 7, 0, 0, tzinfo=UTC) if verified else None,
    )
    db.add(u)
    db.commit()
    return u


def login_client(client: TestClient, email_addr: str, password: str) -> tuple[dict, str]:
    resp = client.post("/api/v1/auth/login", json={"email": email_addr, "password": password})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    return data["user"], data["csrf_token"]
