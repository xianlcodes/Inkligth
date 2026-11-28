import uuid
from datetime import datetime
from sqlalchemy import Column, String, DateTime, Boolean, Index
from app.db.database import AlibabaBase


class Notification(AlibabaBase):
    """站内通知：邀请成功、系统公告等（type 字段可扩展新类型）。"""
    __tablename__ = "notifications"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, nullable=False)
    type = Column(String(30), nullable=False)          # invite_success / welcome / system ...
    title = Column(String(100), nullable=False)
    content = Column(String(500), nullable=True)
    is_read = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime, default=datetime.utcnow)

Index("ix_notifications_user_id", Notification.user_id)
