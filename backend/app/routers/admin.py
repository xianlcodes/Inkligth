import logging
from typing import Optional
from datetime import datetime
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, status, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import get_user_db as get_db, get_tencent_db
from app.core.deps import get_current_user
from app.models.user import User
from app.schemas.admin import (
    StatsOverview,
    TimeSeriesStats,
    UserListItem,
    UserListResponse,
    UserUpdateAdmin,
    OperationLogItem,
    OperationLogListResponse,
    SystemConfigItem,
    SystemConfigListResponse,
    SystemConfigCreate,
    SystemConfigUpdate,
    ConfigChangeLogItem,
    ConfigChangeLogListResponse,
    SystemLogFileStats,
    SystemLogContentResponse,
    SystemLogStatsResponse,
    SystemLogLevelResponse,
    SystemLogLevelUpdate,
    SystemLogNameRequest,
    SystemLogClearResponse,
)
from app.services.admin_service import AdminService
from app.services.log_viewer_service import LogViewerService
from app.services.platform_config_service import PlatformConfigService, SECRET_KEY_NAME
from app.models.recall_email_log import RecallEmailLog
from app.services.email_service import _send_email
from app.services.notification_service import NotificationService
from app.services.user_service import UserService

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/admin", tags=["admin"])


def _check_admin(current_user: User):
    if not current_user.is_admin:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="仅管理员可执行此操作")


def _day_range(value_from: str | None, value_to: str | None):
    """把前端传入的 YYYY-MM-DD（北京时间日界）转成 UTC naive 的 [起, 止] 时间区间。"""
    from datetime import date as _date, datetime as _dt, time as _time
    from app.utils.timezone import bjt_to_utc

    def _parse(v):
        if not v:
            return None
        try:
            return _date.fromisoformat(str(v)[:10])
        except ValueError:
            return None

    d_from, d_to = _parse(value_from), _parse(value_to)
    start = bjt_to_utc(_dt.combine(d_from, _time.min)) if d_from else None
    end = bjt_to_utc(_dt.combine(d_to, _time.max)) if d_to else None
    return start, end


# ---------------------------------------------------------------------------
# 站内通知群发（铃铛收件箱）：全站 / 指定邮箱 / 按类型筛选
# ---------------------------------------------------------------------------
class NotificationBroadcastRequest(BaseModel):
    target: str                                    # all | users | segment
    emails: list[str] = []                         # target=users 时的邮箱列表
    segment: Optional[str] = None                  # no_engine | has_engine | never_used
    title: str
    content: Optional[str] = None


@router.post("/notifications/preview")
async def preview_notification_broadcast(
    data: NotificationBroadcastRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """预览群发将触达的用户人数（不写入）。"""
    _check_admin(current_user)
    ids = await NotificationService.resolve_recipient_ids(db, data.target, data.emails, data.segment)
    return {"count": len(ids)}


@router.post("/notifications/broadcast")
async def broadcast_notification(
    data: NotificationBroadcastRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _check_admin(current_user)
    title = (data.title or "").strip()
    if not title:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="通知标题不能为空")
    ids = await NotificationService.resolve_recipient_ids(db, data.target, data.emails, data.segment)
    if not ids:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="没有匹配的接收用户，请检查发送范围")
    count = await NotificationService.broadcast(title, (data.content or "").strip() or None, ids)
    await AdminService.create_log(
        db, user_id=str(current_user.id), user_email=current_user.email,
        action="broadcast_notification", resource="notification", resource_id=None,
        detail=f"向 {count} 位用户发送站内通知: {title}",
        ip_address=request.client.host if request.client else None,
    )
    logger.info("站内通知群发: by=%s count=%d title=%s", current_user.email, count, title)
    return {"count": count}


# ---------------------------------------------------------------------------
# Statistics
# ---------------------------------------------------------------------------
@router.get("/stats/overview", response_model=StatsOverview)
async def get_stats_overview(
    db: AsyncSession = Depends(get_db),
    tencent_db: AsyncSession = Depends(get_tencent_db),
    current_user: User = Depends(get_current_user),
):
    _check_admin(current_user)
    data = await AdminService.get_overview(db, tencent_db=tencent_db)
    return StatsOverview(**data)


@router.get("/stats/timeseries", response_model=TimeSeriesStats)
async def get_stats_timeseries(
    period: str = Query("day", pattern="^(day|week|month|year)$"),
    db: AsyncSession = Depends(get_db),
    tencent_db: AsyncSession = Depends(get_tencent_db),
    current_user: User = Depends(get_current_user),
):
    _check_admin(current_user)
    data = await AdminService.get_timeseries_stats(db, period, tencent_db=tencent_db)
    return TimeSeriesStats(**data)


# ---------------------------------------------------------------------------
# User management
# ---------------------------------------------------------------------------
@router.get("/users", response_model=UserListResponse)
async def list_users(
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    search: str = Query(""),
    segment: str = Query("", description="受众筛选：never_logged_in/inactive_30_60/logged_no_upload/no_upload/no_api_key/has_api_key"),
    min_lits: int | None = Query(None, description="最少文献数"),
    max_lits: int | None = Query(None, description="最多文献数"),
    created_from: str | None = Query(None, description="注册起始日 YYYY-MM-DD"),
    created_to: str | None = Query(None, description="注册截止日 YYYY-MM-DD"),
    login_from: str | None = Query(None, description="最后登录起始日 YYYY-MM-DD"),
    login_to: str | None = Query(None, description="最后登录截止日 YYYY-MM-DD"),
    db: AsyncSession = Depends(get_db),
    tencent_db: AsyncSession = Depends(get_tencent_db),
    current_user: User = Depends(get_current_user),
):
    _check_admin(current_user)
    c_from, c_to = _day_range(created_from, created_to)
    l_from, l_to = _day_range(login_from, login_to)
    total, items = await AdminService.list_users(
        db, tencent_db=tencent_db, skip=skip, limit=limit, search=search, segment=segment,
        min_lits=min_lits, max_lits=max_lits,
        created_from=c_from, created_to=c_to,
        login_from=l_from, login_to=l_to,
    )
    return UserListResponse(
        total=total,
        items=[UserListItem(**item) for item in items],
    )


@router.patch("/users/{user_id}")
async def update_user_admin(
    user_id: str,
    data: UserUpdateAdmin,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _check_admin(current_user)
    target = await UserService.get_user_by_id(db, user_id)
    if not target:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="用户不存在")
    if target.id == current_user.id and data.is_admin is False:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="不能取消自己的管理员权限")

    updated = await AdminService.update_user(db, target, data.model_dump(exclude_unset=True))

    await AdminService.create_log(
        db,
        user_id=str(current_user.id),
        user_email=current_user.email,
        action="update_user",
        resource="user",
        resource_id=user_id,
        detail=f"Updated user {target.email}: {data.model_dump(exclude_unset=True)}",
        ip_address=request.client.host if request.client else None,
    )

    return {"message": "用户已更新"}


# ---------------------------------------------------------------------------
# Operation logs
# ---------------------------------------------------------------------------
@router.get("/logs", response_model=OperationLogListResponse)
async def list_operation_logs(
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    user_id: Optional[str] = Query(None),
    action: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _check_admin(current_user)
    total, items = await AdminService.list_logs(db, skip=skip, limit=limit, user_id=user_id, action=action)
    return OperationLogListResponse(
        total=total,
        items=[OperationLogItem.model_validate(log) for log in items],
    )


# ---------------------------------------------------------------------------
# System config
# ---------------------------------------------------------------------------
@router.get("/config", response_model=SystemConfigListResponse)
async def list_configs(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _check_admin(current_user)
    items = await AdminService.get_all_configs(db)
    # 平台 Key 属于机密：即便管理员可见也只回掩码，明文永不出库
    out = []
    for cfg in items:
        item = SystemConfigItem.model_validate(cfg)
        if cfg.key == SECRET_KEY_NAME:
            item.value = PlatformConfigService.mask_config_value(SECRET_KEY_NAME, cfg.value) or ""
        out.append(item)
    return SystemConfigListResponse(items=out)


@router.post("/config", response_model=SystemConfigItem, status_code=status.HTTP_201_CREATED)
async def create_config(
    data: SystemConfigCreate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _check_admin(current_user)
    data_dict = data.model_dump(exclude={"key"})
    if data.key == SECRET_KEY_NAME:
        normalized = PlatformConfigService.normalize_incoming_secret(data.key, data_dict.get("value"))
        data_dict["value"] = normalized
    cfg = await AdminService.upsert_config(
        db, key=data.key, data=data_dict, updated_by=current_user.email,
    )
    await AdminService.create_change_log(
        db, data.key, None,
        PlatformConfigService.mask_config_value(data.key, cfg.value), current_user.email,
    )
    await AdminService.create_log(
        db, user_id=str(current_user.id), user_email=current_user.email,
        action="create_config", resource="system_config", resource_id=data.key,
        detail=f"Created config {data.key}", ip_address=request.client.host if request.client else None,
    )
    return SystemConfigItem.model_validate(cfg)


@router.put("/config/{key}")
async def update_config(
    key: str,
    data: SystemConfigUpdate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _check_admin(current_user)
    existing = await AdminService.get_config(db, key)
    old_val = existing.value if existing else None

    data_dict = data.model_dump(exclude_unset=True)
    if key == SECRET_KEY_NAME:
        normalized = PlatformConfigService.normalize_incoming_secret(key, data_dict.get("value"))
        data_dict["value"] = normalized
    cfg = await AdminService.upsert_config(
        db, key=key, data=data_dict, updated_by=current_user.email,
    )
    if old_val != cfg.value:
        # 审计日志同样掩码化，机密明文绝不入库
        await AdminService.create_change_log(
            db, key,
            PlatformConfigService.mask_config_value(key, old_val),
            PlatformConfigService.mask_config_value(key, cfg.value),
            current_user.email,
        )
    await AdminService.create_log(
        db, user_id=str(current_user.id), user_email=current_user.email,
        action="update_config", resource="system_config", resource_id=key,
        detail=f"Updated config {key}: {PlatformConfigService.mask_config_value(key, cfg.value) or ''}",
        ip_address=request.client.host if request.client else None,
    )
    return SystemConfigItem.model_validate(cfg)


@router.delete("/config/{key}")
async def delete_config(
    key: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _check_admin(current_user)
    deleted = await AdminService.delete_config(db, key)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="配置项不存在")
    await AdminService.create_log(
        db, user_id=str(current_user.id), user_email=current_user.email,
        action="delete_config", resource="system_config", resource_id=key,
        detail=f"Deleted config {key}", ip_address=request.client.host if request.client else None,
    )
    return {"message": "配置已删除"}


@router.get("/config/{key}/history", response_model=ConfigChangeLogListResponse)
async def get_config_history(
    key: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _check_admin(current_user)
    logs = await AdminService.get_change_logs(db, config_key=key)
    return ConfigChangeLogListResponse(
        items=[ConfigChangeLogItem.model_validate(log) for log in logs],
    )


# ---------------------------------------------------------------------------
# System logs（应用运行日志在线查看；与操作审计 /logs 不同）
# ---------------------------------------------------------------------------
@router.get("/system-logs/content", response_model=SystemLogContentResponse)
async def read_system_log_content(
    name: str = Query(..., description="日志文件名，如 app.log"),
    lines: int = Query(500, ge=1, le=2000, description="返回最新 N 行"),
    level: Optional[str] = Query(None, description="按级别过滤：DEBUG/INFO/WARNING/ERROR"),
    keyword: Optional[str] = Query(None, max_length=200, description="关键词过滤（不区分大小写）"),
    current_user: User = Depends(get_current_user),
):
    """读取日志文件尾部，支持级别/关键词过滤（最新行在后）。"""
    _check_admin(current_user)
    try:
        return SystemLogContentResponse(**LogViewerService.read_tail(
            name=name, lines=lines, level=level, keyword=keyword,
        ))
    except FileNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="日志文件不存在")
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))


@router.get("/system-logs/download")
async def download_system_log(
    name: str = Query(..., description="日志文件名，如 app.log"),
    current_user: User = Depends(get_current_user),
):
    """下载完整日志文件（管理员排障用）。"""
    _check_admin(current_user)
    try:
        path = LogViewerService.resolve_log_file(name)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    if not path.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="日志文件不存在")
    encoded_name = quote(name, safe="")
    return FileResponse(
        path=path,
        media_type="text/plain; charset=utf-8",
        filename=name,
        headers={"Content-Disposition": f'attachment; filename="{encoded_name}"'},
    )


@router.get("/system-logs/stats", response_model=SystemLogStatsResponse)
async def get_system_log_stats(
    current_user: User = Depends(get_current_user),
):
    """日志概览：各文件的 ERROR/WARNING 计数 + 当前生效的日志级别。"""
    _check_admin(current_user)
    return SystemLogStatsResponse(
        files=[SystemLogFileStats.model_validate(f) for f in LogViewerService.get_stats()],
        log_level=LogViewerService.get_log_level(),
    )


@router.get("/system-logs/level", response_model=SystemLogLevelResponse)
async def get_system_log_level(
    current_user: User = Depends(get_current_user),
):
    """当前生效的日志级别（可能是运行时调整过的，与 .env 不一定一致）。"""
    _check_admin(current_user)
    return SystemLogLevelResponse(level=LogViewerService.get_log_level())


@router.post("/system-logs/level", response_model=SystemLogLevelResponse)
async def set_system_log_level(
    payload: SystemLogLevelUpdate,
    current_user: User = Depends(get_current_user),
):
    """运行时调整全局日志级别（立即生效，重启后回退到 .env 的 LOG_LEVEL）。"""
    _check_admin(current_user)
    try:
        level = LogViewerService.set_log_level(payload.level)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    return SystemLogLevelResponse(level=level)


@router.post("/system-logs/clear", response_model=SystemLogClearResponse)
async def clear_system_log(
    payload: SystemLogNameRequest,
    current_user: User = Depends(get_current_user),
):
    """清空指定日志文件内容（truncate，保留文件句柄）。"""
    _check_admin(current_user)
    try:
        cleared = LogViewerService.clear_log(payload.name)
    except FileNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="日志文件不存在")
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    return SystemLogClearResponse(name=payload.name, cleared_bytes=cleared)


@router.delete("/system-logs/{name}")
async def delete_system_log_file(
    name: str,
    current_user: User = Depends(get_current_user),
):
    """删除历史滚动日志文件（app.log 当前文件只允许清空，不可删除）。"""
    _check_admin(current_user)
    try:
        LogViewerService.delete_log(name)
    except FileNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="日志文件不存在")
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    return {"message": f"已删除 {name}"}


class RecallSendRequest(BaseModel):
    recall_type: str
    user_ids: list[str] = []
    # user_ids 为空时，按以下筛选条件解析收件人（与列表页筛选口径一致）
    segment: str | None = None
    search: str | None = None
    min_lits: int | None = None
    max_lits: int | None = None
    created_from: str | None = None
    created_to: str | None = None
    login_from: str | None = None
    login_to: str | None = None


async def _send_recall_batch(
    recall_type: str,
    recipients: list[tuple[str, str]],
    admin_email: str,
) -> None:
    """后台批量发送召回邮件：并发 6、单封 30s 超时，结果写日志与防重记录。

    放在后台执行，避免管理员在页面上长时间等待、乃至被网关 60s 超时打断。
    """
    import asyncio

    from app.db.database import AlibabaSessionLocal
    from app.services.email_service import _send_email
    from app.tasks.recall_email import render_recall_email

    try:
        subject, html, text = await render_recall_email(recall_type)
    except Exception:
        logger.error("召回邮件模板渲染失败 type=%s", recall_type, exc_info=True)
        return

    sem = asyncio.Semaphore(6)
    results: list[tuple[str, str, bool, str]] = []

    async def send_one(uid: str, email: str) -> None:
        async with sem:
            try:
                ok, msg = await asyncio.wait_for(
                    asyncio.to_thread(_send_email, email, subject, html, text),
                    timeout=30,
                )
            except Exception as e:
                ok, msg = False, str(e)[:80]
            results.append((uid, email, ok, msg))

    await asyncio.gather(*(send_one(uid, email) for uid, email in recipients))

    sent = sum(1 for _, _, ok, _ in results if ok)
    failed = len(results) - sent
    errors = [f"{email}: {msg[:80]}" for _, email, ok, msg in results if not ok]

    try:
        async with AlibabaSessionLocal() as db:
            for uid, _email, ok, _msg in results:
                if ok:
                    db.add(RecallEmailLog(user_id=uid, recall_type=recall_type))
            await AdminService.create_log(
                db, user_id="system", user_email=admin_email,
                action="send_recall_email", resource="recall_email", resource_id=recall_type,
                detail=f"后台批量发送召回邮件 type={recall_type} 目标={len(recipients)} 成功={sent} 失败={failed}",
                ip_address=None,
            )
            await db.commit()
    except Exception:
        logger.error("召回邮件发送结果落库失败", exc_info=True)

    logger.info("召回邮件批量发送完成: type=%s 目标=%d 成功=%d 失败=%d",
                recall_type, len(recipients), sent, failed)
    if errors:
        logger.warning("召回邮件失败明细: %s", "; ".join(errors[:20]))


@router.post("/recall-emails/send")
async def send_recall_emails_manually(
    payload: RecallSendRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """管理员手动向指定用户发送召回邮件（立即返回，后台并发发送）。

    逐封发送可能持续数十秒到数分钟，同步等待会被网关超时打断，
    因此这里只做校验与收件人解析，然后转入后台任务。
    """
    _check_admin(current_user)
    from app.tasks.recall_email import RECALL_TYPES
    from app.utils.background import spawn_background

    if payload.recall_type not in RECALL_TYPES:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="未知的召回类型")

    user_ids = list(dict.fromkeys(uid for uid in payload.user_ids if uid))
    if not user_ids:
        # 未指定具体用户 → 按筛选条件解析（支持“发送给全部筛选结果”）
        c_from, c_to = _day_range(payload.created_from, payload.created_to)
        l_from, l_to = _day_range(payload.login_from, payload.login_to)
        total, rows = await AdminService.list_users(
            db, tencent_db=tencent_db, skip=0, limit=100000,
            search=(payload.search or "").strip(), segment=(payload.segment or ""),
            min_lits=payload.min_lits, max_lits=payload.max_lits,
            created_from=c_from, created_to=c_to,
            login_from=l_from, login_to=l_to,
        )
        user_ids = [r["id"] for r in rows]
    user_ids = user_ids[:500]
    if not user_ids:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="没有匹配的用户，请调整筛选条件")

    recipients: list[tuple[str, str]] = []
    missing = 0
    for uid in user_ids:
        user = await UserService.get_user_by_id(db, uid)
        if not user or not getattr(user, "email", None):
            missing += 1
            continue
        recipients.append((str(user.id), user.email))
    if not recipients:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="所选用户均无有效邮箱")

    spawn_background(
        _send_recall_batch(payload.recall_type, recipients, current_user.email),
        name="recall_email_batch",
    )
    logger.info("召回邮件后台任务已启动: by=%s type=%s 目标=%d 无邮箱=%d",
                current_user.email, payload.recall_type, len(recipients), missing)
    return {"queued": len(recipients), "skipped": missing, "total": len(user_ids)}
