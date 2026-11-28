from fastapi import APIRouter, Depends
from pydantic import BaseModel
from app.core.deps import get_current_user
from app.services.notification_service import NotificationService

router = APIRouter()


@router.get("")
async def list_notifications(current_user: dict = Depends(get_current_user)):
    """当前用户的通知列表 + 未读数。"""
    return await NotificationService.list_for_user(str(current_user.id))


@router.post("/{notification_id}/read")
async def mark_read(notification_id: str, current_user: dict = Depends(get_current_user)):
    await NotificationService.mark_read(str(current_user.id), notification_id)
    return {"ok": True}


@router.delete("/{notification_id}")
async def delete_notification(notification_id: str, current_user: dict = Depends(get_current_user)):
    """删除自己的通知（已读未读均可删）。"""
    await NotificationService.delete_for_user(str(current_user.id), notification_id)
    return {"ok": True}


@router.post("/read-all")
async def mark_all_read(current_user: dict = Depends(get_current_user)):
    await NotificationService.mark_all_read(str(current_user.id))
    return {"ok": True}
