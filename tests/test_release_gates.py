from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent


def test_ai_interface_is_guarded_by_server_configuration():
    base = (ROOT / "templates" / "base.html").read_text(encoding="utf-8")
    post_detail = (ROOT / "templates" / "post_detail.html").read_text(
        encoding="utf-8"
    )
    script = (ROOT / "static" / "site.js").read_text(encoding="utf-8")
    assert "data-ai-enabled" in base
    assert "{% if config.AI_ENABLED %}" in post_detail
    assert 'document.body.dataset.aiEnabled !== "1"' in script


def test_flash_messages_do_not_bypass_jinja_escaping():
    offenders = []
    for template in (ROOT / "templates").glob("*.html"):
        text = template.read_text(encoding="utf-8")
        if "message | safe" in text or "message|safe" in text:
            offenders.append(template.name)
    assert offenders == []


def test_app_factory_normalizes_database_url_from_environment():
    source = (ROOT / "campusshare" / "__init__.py").read_text(encoding="utf-8")
    assert "normalize_sqlalchemy_database_url" in source
    assert "app.config[\"SQLALCHEMY_DATABASE_URI\"] = normalize_sqlalchemy_database_url" in source


def test_entrypoint_reads_database_secret_from_environment():
    source = (ROOT / "deploy" / "entrypoint.sh").read_text(encoding="utf-8")
    assert "os.environ['DATABASE_URL']" in source
    assert "psycopg.connect('${DATABASE_URL}'" not in source


def test_postgres_18_persistence_and_restore_mounts_are_safe():
    compose = (ROOT / "deploy" / "docker-compose.yml").read_text(encoding="utf-8")
    assert "postgres:18.4-bookworm" in compose
    assert "postgres_data:/var/lib/postgresql\n" in compose
    assert "postgres_data:/var/lib/postgresql/data" not in compose
    backup_section = compose.split("  backup:", 1)[1].split("  restore:", 1)[0]
    assert "postgres_data:" not in backup_section
    assert "public_uploads:/app/static/uploads:ro" in backup_section
    restore_section = compose.split("  restore:", 1)[1]
    assert "public_uploads:/app/static/uploads:rw" in restore_section


def test_backup_and_restore_use_one_manifested_batch():
    backup = (ROOT / "deploy" / "backup.sh").read_text(encoding="utf-8")
    restore = (ROOT / "deploy" / "restore.sh").read_text(encoding="utf-8")
    assert 'BATCH_DIR="${WORK_DIR}/batch-${TS}"' in backup
    assert "manifest.env" in backup
    assert 'restic backup \\\n        --tag campusshare \\\n        "$BATCH_DIR"' in backup
    assert "select_backup_batch" in restore
    assert "必须且只能包含一个备份批次" in restore


def test_mobile_release_basics_and_load_gate_are_present():
    base = (ROOT / "templates" / "base.html").read_text(encoding="utf-8")
    css = (ROOT / "static" / "style.css").read_text(encoding="utf-8")
    load = (ROOT / "tests" / "load" / "k6_smoke.js").read_text(
        encoding="utf-8"
    )
    assert 'name="viewport"' in base
    assert "@media" in css and "max-width" in css
    assert 'rate: 10' in load and 'duration: "10m"' in load
    assert 'preAllocatedVUs: 50' in load
    assert 'http_req_failed: ["rate<0.01"]' in load
    assert 'http_req_duration: ["p(95)<1000"]' in load
