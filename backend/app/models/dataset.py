from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


class Dataset(Base):
    __tablename__ = "datasets"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("agent_projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)

    versions: Mapped[list["DatasetVersion"]] = relationship(
        back_populates="dataset", cascade="all, delete-orphan"
    )


class DatasetVersion(Base):
    __tablename__ = "dataset_versions"
    __table_args__ = (UniqueConstraint("dataset_id", "version_tag", name="uk_dataset_version"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    dataset_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("datasets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    version_tag: Mapped[str] = mapped_column(String(64), nullable=False)
    is_frozen: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    case_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)

    dataset: Mapped["Dataset"] = relationship(back_populates="versions")
    cases: Mapped[list["TestCase"]] = relationship(
        back_populates="dataset_version", cascade="all, delete-orphan"
    )


class TestCase(Base):
    __tablename__ = "test_cases"
    __table_args__ = (Index("idx_dataset_priority", "dataset_version_id", "priority"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    dataset_version_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("dataset_versions.id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(256), nullable=False)
    case_type: Mapped[str] = mapped_column(String(32), nullable=False, default="single")
    priority: Mapped[str] = mapped_column(String(8), nullable=False, default="P1")
    default_trials: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    tags: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    input_payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    mock_fixtures: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    fault_injection: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    expected_tools: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)
    assertions: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)
    golden_answer: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_badcase_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)

    dataset_version: Mapped["DatasetVersion"] = relationship(back_populates="cases")
