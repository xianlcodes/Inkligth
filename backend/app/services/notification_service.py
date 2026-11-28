"""站内通知：邀请成功、系统公告等（类型可扩展）。

表缺失时自动补建（幂等）；数量不大，不做分页，默认返回最近 50 条。
"""
import logging
import uuid
from datetime import datetime

from sqlalchemy import select, update, func

from app.db.database import AlibabaBase, AlibabaSessionLocal
from app.models.notification import Notification

logger = logging.getLogger(__name__)

_table_ready = False


async def _ensure_table() -> None:
    """确保 notifications 表存在（新表，create_all 幂等即可，无需 ALTER）。"""
    global _table_ready
    if _table_ready:
        return
    from app.db.database import alibaba_engine
    async with alibaba_engine.begin() as conn:
        await conn.run_sync(
            AlibabaBase.metadata.create_all, tables=[Notification.__table__]
        )
    _table_ready = True


class NotificationService:
    @staticmethod
    async def notify(user_id: str, type_: str, title: str, content: str | None = None) -> None:
        """写入一条通知。失败只记日志，绝不影响调用方的业务流程。"""
        try:
            await _ensure_table()
            async with AlibabaSessionLocal() as session:
                session.add(Notification(
                    id=str(uuid.uuid4()),
                    user_id=user_id,
                    type=type_,
                    title=title[:100],
                    content=content[:500] if content else None,
                ))
                await session.commit()
        except Exception:
            logger.warning("站内通知写入失败: user=%s type=%s", user_id, type_, exc_info=True)

    @staticmethod
    async def list_for_user(user_id: str, limit: int = 50) -> dict:
        """返回 {items, unread_count}，items 按时间倒序。"""
        await _ensure_table()
        async with AlibabaSessionLocal() as session:
            items = (await session.execute(
                select(Notification)
                .where(Notification.user_id == user_id)
                .order_by(Notification.created_at.desc())
                .limit(limit)
            )).scalars().all()
            unread = (await session.execute(
                select(func.count(Notification.id)).where(
                    Notification.user_id == user_id,
                    Notification.is_read == False,
                )
            )).scalar_one()
            return {
                "items": [
                    {
                        "id": n.id,
                        "type": n.type,
                        "title": n.title,
                        "content": n.content,
                        "is_read": bool(n.is_read),
                        "created_at": n.created_at,
                    }
                    for n in items
                ],
                "unread_count": int(unread or 0),
            }

    @staticmethod
    async def mark_read(user_id: str, notification_id: str) -> None:
        await _ensure_table()
        async with AlibabaSessionLocal() as session:
            await session.execute(
                update(Notification)
                .where(
                    Notification.id == notification_id,
                    Notification.user_id == user_id,
                )
                .values(is_read=True)
            )
            await session.commit()

    @staticmethod
    async def mark_all_read(user_id: str) -> None:
        await _ensure_table()
        async with AlibabaSessionLocal() as session:
            await session.execute(
                update(Notification)
                .where(Notification.user_id == user_id)
                .values(is_read=True)
            )
            await session.commit()
