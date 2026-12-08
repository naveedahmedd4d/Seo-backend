from sqlalchemy import Column, DateTime, ForeignKey, Integer, JSON, String, Text
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.database import Base


class ReelVideo(Base):
    """Job tracking for Reel Studio video generation."""

    __tablename__ = "reel_videos"

    id = Column(String(128), primary_key=True)  # Reel Studio video id
    user_id = Column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    agency_id = Column(Text, nullable=True)
    website_url = Column(Text, nullable=True)
    title = Column(Text, nullable=True)
    status = Column(String(32), nullable=False, default="queued", server_default="queued")
    error = Column(Text, nullable=True)
    video_url = Column(Text, nullable=True)
    design = Column(JSON, nullable=True)
    publish_results = Column(JSON, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    user = relationship("User")
