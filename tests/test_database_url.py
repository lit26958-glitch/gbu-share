from campusshare.config import normalize_sqlalchemy_database_url


def test_standard_postgresql_dsn_uses_psycopg_driver_for_sqlalchemy():
    assert normalize_sqlalchemy_database_url(
        "postgresql://user:pass@postgres:5432/campusshare"
    ) == "postgresql+psycopg://user:pass@postgres:5432/campusshare"


def test_non_postgresql_database_url_is_unchanged():
    assert normalize_sqlalchemy_database_url("sqlite:///campus_notes.db") == (
        "sqlite:///campus_notes.db"
    )

