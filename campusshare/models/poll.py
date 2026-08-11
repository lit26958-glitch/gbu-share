"""投票模型。

包含 ``polls``（投票主表，一对一关联帖子）、
``poll_options``（选项）、``poll_votes``（投票记录，每用户每投票仅一票）。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import String, Text, Integer, ForeignKey, DateTime, func, Index, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from campusshare.extensions import db


class Poll(db.Model):
    """投票主表。

    与 ``posts`` 一对一关联（``post_id`` UNIQUE）。
    一个帖子最多关联一个投票。
    """

    __tablename__ = "polls"

    id: Mapped[int] = mapped_column(primary_key=True)
    post_id: Mapped[int] = mapped_column(
        ForeignKey("posts.id", ondelete="CASCADE"), unique=True, nullable=False,
    )
    question: Mapped[str] = mapped_column(String(500), nullable=False)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=func.now(), server_default=func.now(),
    )

    # ---- 关系 ----
    post: Mapped["Post"] = relationship(back_populates="poll")
    options: Mapped[list["PollOption"]] = relationship(
        back_populates="poll", cascade="all, delete-orphan",
        order_by="PollOption.sort_order",
    )
    votes: Mapped[list["PollVote"]] = relationship(
        back_populates="poll", cascade="all, delete-orphan",
    )

    def __repr__(self) -> str:
        return f"<Poll #{self.id} post_id={self.post_id}>"


class PollOption(db.Model):
    """投票选项表。"""

    __tablename__ = "poll_options"
    __table_args__ = (
        Index("idx_poll_options_poll_id", "poll_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    poll_id: Mapped[int] = mapped_column(
        ForeignKey("polls.id", ondelete="CASCADE"), nullable=False,
    )
    option_text: Mapped[str] = mapped_column(Text, nullable=False)
    sort_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )

    # ---- 关系 ----
    poll: Mapped["Poll"] = relationship(back_populates="options")
    votes: Mapped[list["PollVote"]] = relationship(
        back_populates="option", cascade="all, delete-orphan",
    )

    def __repr__(self) -> str:
        return f"<PollOption #{self.id} poll_id={self.poll_id}>"


class PollVote(db.Model):
    """投票记录表。

    每个用户对每个投票只能投一次（``UNIQUE(poll_id, user_id)``）。
    """

    __tablename__ = "poll_votes"
    __table_args__ = (
        UniqueConstraint("poll_id", "user_id", name="uq_poll_votes_poll_user"),
        Index("idx_poll_votes_poll_id", "poll_id"),
        Index("idx_poll_votes_option_id", "option_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    poll_id: Mapped[int] = mapped_column(
        ForeignKey("polls.id", ondelete="CASCADE"), nullable=False,
    )
    option_id: Mapped[int] = mapped_column(
        ForeignKey("poll_options.id", ondelete="CASCADE"), nullable=False,
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=func.now(), server_default=func.now(),
    )

    # ---- 关系 ----
    poll: Mapped["Poll"] = relationship(back_populates="votes")
    option: Mapped["PollOption"] = relationship(back_populates="votes")
    user: Mapped["User"] = relationship()

    def __repr__(self) -> str:
        return f"<PollVote poll_id={self.poll_id} option_id={self.option_id} user_id={self.user_id}>"
