"""Real PostgreSQL release gate; enabled only by CI or explicit local opt-in."""

from __future__ import annotations

import os
import sys
import threading
from datetime import datetime, timedelta
from pathlib import Path

import pytest


PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))


pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_POSTGRES_RELEASE_TESTS") != "1",
    reason="requires a disposable PostgreSQL release-test database",
)


def test_postgresql_closed_beta_and_content_lifecycle():
    from campusshare import create_app
    from campusshare.extensions import db
    from campusshare.models.comment import Comment, CommentVisibility
    from campusshare.models.report import Report
    from campusshare.services.comment_service import create_comment, delete_comment
    from campusshare.services.invite_service import create_admin_invite_code
    from campusshare.services.like_service import like_post
    from campusshare.services.moderation_service import purge_deleted
    from campusshare.services.post_service import create_post
    from campusshare.services.report_service import create_report, mark_report_in_review
    from campusshare.services.user_service import (
        INVITE_ROLE_USER,
        create_user,
        get_user_by_student_no,
        register_user,
    )

    app = create_app("testing")
    app.config["REGISTRATION_MODE"] = "invite_only"

    with app.app_context():
        admin_id = create_user("25100081", "PG管理员", "Test@1234")
        second_admin_id = create_user("25100082", "PG管理员2", "Test@1234")
        shared_code = create_admin_invite_code(
            admin_id, "25100010", INVITE_ROLE_USER, 24
        )

    barrier = threading.Barrier(2)
    outcomes: list[str] = []
    registration_errors: list[str] = []
    lock = threading.Lock()

    def register_same_student(suffix: str):
        barrier.wait()
        try:
            with app.app_context():
                register_user(
                    "25100010", f"PG并发用户{suffix}", "Test@1234", shared_code
                )
            outcome = "success"
        except ValueError:
            outcome = "failure"
        except Exception as error:  # surface thread failures in the main assertion
            with lock:
                registration_errors.append(repr(error))
            return
        with lock:
            outcomes.append(outcome)

    threads = [
        threading.Thread(target=register_same_student, args=("A",)),
        threading.Thread(target=register_same_student, args=("B",)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert registration_errors == []
    assert sorted(outcomes) == ["failure", "success"]

    with app.app_context():
        first_user = get_user_by_student_no("25100010")
        second_code = create_admin_invite_code(
            admin_id, "25100020", INVITE_ROLE_USER, 24
        )
        second_id = register_user(
            "25100020", "PG被提及用户", "Test@1234", second_code
        )
        post_id = create_post(
            first_user["id"], "PG发布门禁", "正文", tags=["校园生活"]
        )
        comment_id = create_comment(
            post_id,
            first_user["id"],
            "仅被提及者可见",
            private_to_mentions=True,
            mention_user_ids=[second_id],
        )
        comment = db.session.get(Comment, comment_id)
        assert comment.visibility == CommentVisibility.mentioned_only
        assert {item.user_id for item in comment.mentions} == {second_id}

        report_id = create_report("comment", comment_id, second_id, "PG举报门禁")

    def run_concurrently(operation):
        start = threading.Barrier(2)
        results = []
        result_lock = threading.Lock()

        def attempt(value):
            start.wait()
            with app.app_context():
                result = operation(value)
            with result_lock:
                results.append(result)

        workers = [threading.Thread(target=attempt, args=(value,)) for value in (0, 1)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=30)
        return results

    like_results = run_concurrently(lambda _: like_post(post_id, second_id))
    assert sorted(like_results) == [False, True]

    claim_results = run_concurrently(
        lambda index: mark_report_in_review(
            report_id, admin_id if index == 0 else second_admin_id
        )
    )
    assert sorted(claim_results) == [False, True]

    with app.app_context():
        from campusshare.models.interaction import PostLike

        like_count = db.session.query(PostLike).filter_by(
            post_id=post_id, user_id=second_id
        ).count()
        assert like_count == 1
        delete_comment(comment_id, deleted_by=admin_id)
        db.session.execute(
            db.update(Comment)
            .where(Comment.id == comment_id)
            .values(deleted_at=datetime.utcnow() - timedelta(days=31))
        )
        db.session.commit()
        assert purge_deleted(dry_run=False)["comments_purged"] == 1
        report = db.session.get(Report, report_id)
        assert report.comment_id is None
        assert report.target_type_snapshot == "comment"
        assert report.target_id_snapshot == comment_id

        # Simulate application-container replacement: dispose every app connection,
        # build a fresh app, and verify PostgreSQL still owns the data.
        db.engine.dispose()

    replacement_app = create_app("testing")
    with replacement_app.app_context():
        persisted = get_user_by_student_no("25100020")
        assert persisted is not None
