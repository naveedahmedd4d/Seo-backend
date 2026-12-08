"""Durable social/campaign media blobs (survives ephemeral Render disks)."""

from sqlalchemy import Column, DateTime, Integer, LargeBinary, String, func

from app.database import Base


class SocialMediaBlob(Base):
    __tablename__ = "social_media_blobs"

    filename = Column(String(80), primary_key=True)
    content = Column(LargeBinary, nullable=False)
    content_type = Column(String(64), nullable=False, server_default="image/png")
    byte_size = Column(Integer, nullable=False, server_default="0")
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
