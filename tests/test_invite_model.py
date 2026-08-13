from datetime import datetime, timedelta, timezone

from campusshare.models.invite import InviteCode


def test_invite_expiry_accepts_naive_sqlite_datetime():
    invite = InviteCode(expires_at=datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=1))
    assert invite.is_expired is False


def test_invite_expiry_accepts_aware_postgresql_datetime():
    invite = InviteCode(expires_at=datetime.now(timezone.utc) + timedelta(hours=1))
    assert invite.is_expired is False
