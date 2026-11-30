import logging
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, and_, extract

from app.models.user import User
from app.models.literature import Literature
from app.models.note import Note
from app.models.presentation import Presentation
from app.models.reading_record import ReadingRecord
from app.models.admin import OperationLog, SystemConfig, ConfigChangeLog
from app.models.user_quota import UserQuota
from app.models.ai_engine import AIEngine

logger = logging.getLogger(__name__)


class AdminService:

    # ------------------------------------------------------------------
    # Statistics
    # ------------------------------------------------------------------
    @staticmethod
    async def get_overview(db: AsyncSession, tencent_db: AsyncSession = None) -> dict:
        """Statistics overview. db=Alibaba for User, tencent_db=Tencent for Literature/Note/Presentation."""
        if tencent_db is None:
            tencent_db = db

        total_users_q = select(func.count(User.id))
        total_lit_q = select(func.count(Literature.id))
        read_q = select(func.count(Literature.id)).where(Literature.status == "read")
        unread_q = select(func.count(Literature.id)).where(Literature.status == "unread")
        reading_q = select(func.count(Literature.id)).where(Literature.status == "reading")
        notes_q = select(func.count(Note.id))
        pres_q = select(func.count(Presentation.id))

        total_users_r = await db.execute(total_users_q)
        total_lit_r = await tencent_db.execute(total_lit_q)
        read_r = await tencent_db.execute(read_q)
        unread_r = await tencent_db.execute(unread_q)
        reading_r = await tencent_db.execute(reading_q)
        notes_r = await tencent_db.execute(notes_q)
        pres_r = await tencent_db.execute(pres_q)

        # ---- 留存/激活/额度指标（2026-11 新增）----
        from datetime import datetime, timedelta
        now = datetime.utcnow()
        week_ago, month_ago = now - timedelta(days=7), now - timedelta(days=30)
        active_7d = await db.execute(
            select(func.count(User.id)).where(User.last_login_at >= week_ago)
        )
        active_30d = await db.execute(
            select(func.count(User.id)).where(User.last_login_at >= month_ago)
        )
        activated = await db.execute(
            select(func.count(User.id)).where(User.tutorial_completed.is_(True))
        )
        own_engine = await db.execute(
            select(func.count(func.distinct(AIEngine.user_id)))
        )
        # 额度汇总：SUM 可能因表不存在而失败（未跑迁移时），降级为 0
        try:
            quota_r = await db.execute(
                select(
                    func.coalesce(func.sum(UserQuota.free_translations), 0),
                    func.coalesce(func.sum(UserQuota.used_count), 0),
                )
            )
            quota_row = quota_r.one()
            quota_remaining_total, quota_used_total = int(quota_row[0]), int(quota_row[1])
        except Exception as e:
            logger.warning("Quota aggregate failed (migration 006 not applied?): %s", e)
            quota_remaining_total, quota_used_total = 0, 0

        return {
            "total_users": total_users_r.scalar() or 0,
            "total_literatures": total_lit_r.scalar() or 0,
            "total_read_literatures": read_r.scalar() or 0,
            "total_unread_literatures": unread_r.scalar() or 0,
            "total_reading_literatures": reading_r.scalar() or 0,
            "total_notes": notes_r.scalar() or 0,
            "total_presentations": pres_r.scalar() or 0,
            "active_users_7d": active_7d.scalar() or 0,
            "active_users_30d": active_30d.scalar() or 0,
            "activated_users": activated.scalar() or 0,
            "users_with_own_engine": own_engine.scalar() or 0,
            "free_quota_remaining_total": quota_remaining_total,
            "free_quota_used_total": quota_used_total,
        }

    @staticmethod
    async def get_timeseries_stats(db: AsyncSession, period: str = "day", tencent_db: AsyncSession = None) -> dict:
        """Time-series stats. db=Alibaba for User, tencent_db=Tencent for Literature/ReadingRecord."""
        if tencent_db is None:
            tencent_db = db
        trunc_field_map = {
            "day": "day",
            "week": "week",
            "month": "month",
            "year": "year",
        }
        trunc_field = trunc_field_map.get(period, "day")

        now = datetime.utcnow()
        if period == "day":
            since = now - timedelta(days=30)
        elif period == "week":
            since = now - timedelta(weeks=12)
        elif period == "month":
            since = now - timedelta(days=365)
        else:
            since = now - timedelta(days=365 * 3)

        new_users = await AdminService._trend_query(db, User, User.created_at, trunc_field, since)
        new_lits = await AdminService._trend_query(tencent_db, Literature, Literature.created_at, trunc_field, since)
        reading_act = await AdminService._trend_query(tencent_db, ReadingRecord, ReadingRecord.created_at, trunc_field, since)

        return {
            "new_users": new_users,
            "new_literatures": new_lits,
            "reading_activity": reading_act,
        }

    @staticmethod
    async def _trend_query(db, model, date_col, trunc_field: str, since: datetime) -> list[dict]:
        q = (
            select(
                func.date_trunc(trunc_field, date_col).label("date"),
                func.count().label("value"),
            )
            .where(date_col >= since)
            .group_by("date")
            .order_by("date")
        )
        result = await db.execute(q)
        rows = result.all()
        return [{"date": str(r.date), "value": r.value} for r in rows]

    # ------------------------------------------------------------------
    # User management
    # ------------------------------------------------------------------
    @staticmethod
    async def list_users(
        db: AsyncSession, skip: int = 0, limit: int = 50, search: str = "",
        tencent_db: AsyncSession = None, segment: str = "",
        min_lits: int | None = None, max_lits: int | None = None,
        created_from: datetime | None = None, created_to: datetime | None = None,
        login_from: datetime | None = None, login_to: datetime | None = None,
    ) -> tuple[int, list]:
        """List users with literature count. db=Alibaba for User, tencent_db=Tencent for Literature count.

        segment（召回邮件/站内通知的受众筛选）：
        - never_logged_in   从未登录
        - inactive_30_60    最近一次登录在 30~60 天前
        - logged_no_upload  登录过但从未上传文献
        - no_upload         从未上传文献（含从未登录）
        - no_api_key        未配置自有 AI Key
        - has_api_key       已配置自有 AI Key
        空字符串 = 全部用户。

        通用筛选（可与 segment 叠加，时间为 UTC naive）：
        - min_lits / max_lits：文献数区间
        - created_from / created_to：注册时间区间
        - login_from / login_to：最后登录时间区间（有该区间时自动排除从未登录用户）
        """
        if tencent_db is None:
            tencent_db = db

        # 文献数（腾讯库，跨库）
        lit_count_q = select(Literature.user_id, func.count(Literature.id).label("lit_count")).group_by(Literature.user_id)
        lit_count_res = await tencent_db.execute(lit_count_q)
        lit_counts = {row.user_id: row.lit_count for row in lit_count_res.all()}

        # 自有 AI Key 的用户（用户库）
        engine_user_ids = set(
            (await db.execute(select(AIEngine.user_id).distinct())).scalars().all()
        )

        # 每个用户已收到过的召回邮件类型（手发弹窗里标记“已收过”，总数很小）
        from app.models.recall_email_log import RecallEmailLog
        sent_map: dict[str, set[str]] = {}
        for uid, rtype in (await db.execute(
            select(RecallEmailLog.user_id, RecallEmailLog.recall_type)
        )).all():
            sent_map.setdefault(uid, set()).add(rtype)

        # 用户规模有限（数百级），一次性加载后在内存中完成受众筛选与分页
        base_q = select(
            User.id, User.email, User.username, User.is_admin,
            User.created_at, User.updated_at, User.last_login_at,
        )
        if search:
            base_q = base_q.where(User.email.ilike(f"%{search}%"))
        base_q = base_q.order_by(User.created_at.desc())
        rows = (await db.execute(base_q)).all()

        now = datetime.utcnow()

        def _in_segment(row) -> bool:
            if segment == "never_logged_in":
                return row.last_login_at is None
            if segment == "inactive_30_60":
                if not row.last_login_at:
                    return False
                days = (now - row.last_login_at).days
                return 30 <= days <= 60
            if segment == "logged_no_upload":
                return row.last_login_at is not None and lit_counts.get(row.id, 0) == 0
            if segment == "no_upload":
                return lit_counts.get(row.id, 0) == 0
            if segment == "no_api_key":
                return row.id not in engine_user_ids
            if segment == "has_api_key":
                return row.id in engine_user_ids
            return True

        def _in_ranges(row) -> bool:
            lits = lit_counts.get(row.id, 0)
            if min_lits is not None and lits < min_lits:
                return False
            if max_lits is not None and lits > max_lits:
                return False
            if created_from and (row.created_at is None or row.created_at < created_from):
                return False
            if created_to and (row.created_at is None or row.created_at > created_to):
                return False
            if login_from or login_to:
                if row.last_login_at is None:
                    return False
                if login_from and row.last_login_at < login_from:
                    return False
                if login_to and row.last_login_at > login_to:
                    return False
            return True

        filtered = [row for row in rows if _in_segment(row) and _in_ranges(row)]
        total = len(filtered)
        page_rows = filtered[skip:skip + limit]

        items = []
        for row in page_rows:
            items.append({
                "id": row.id,
                "email": row.email,
                "username": row.username,
                "is_admin": row.is_admin,
                "literature_count": lit_counts.get(row.id, 0),
                "last_login_at": row.last_login_at,
                "created_at": row.created_at,
                "updated_at": row.updated_at,
                "recall_sent_types": sorted(sent_map.get(row.id, set())),
            })
        return total, items

    @staticmethod
    async def update_user(db: AsyncSession, user: User, data: dict) -> User:
        if "is_admin" in data and data["is_admin"] is not None:
            user.is_admin = data["is_admin"]
        if data.get("password"):
            from app.core.security import get_password_hash
            user.hashed_password = get_password_hash(data["password"])
        await db.commit()
        await db.refresh(user)
        return user

    # ------------------------------------------------------------------
    # Operation logs
    # ------------------------------------------------------------------
    @staticmethod
    async def create_log(
        db: AsyncSession,
        user_id: Optional[str],
        user_email: Optional[str],
        action: str,
        resource: Optional[str] = None,
        resource_id: Optional[str] = None,
        detail: Optional[str] = None,
        ip_address: Optional[str] = None,
        status: str = "success",
    ) -> OperationLog:
        log = OperationLog(
            user_id=user_id,
            user_email=user_email,
            action=action,
            resource=resource,
            resource_id=resource_id,
            detail=detail,
            ip_address=ip_address,
            status=status,
        )
        db.add(log)
        await db.commit()
        await db.refresh(log)
        return log

    @staticmethod
    async def list_logs(
        db: AsyncSession,
        skip: int = 0,
        limit: int = 50,
        user_id: Optional[str] = None,
        action: Optional[str] = None,
    ) -> tuple[int, list[OperationLog]]:
        q = select(OperationLog)
        count_q = select(func.count(OperationLog.id))

        if user_id:
            q = q.where(OperationLog.user_id == user_id)
            count_q = count_q.where(OperationLog.user_id == user_id)
        if action:
            q = q.where(OperationLog.action == action)
            count_q = count_q.where(OperationLog.action == action)

        total_res = await db.execute(count_q)
        total = total_res.scalar() or 0

        q = q.order_by(OperationLog.created_at.desc()).offset(skip).limit(limit)
        items_res = await db.execute(q)
        return total, list(items_res.scalars().all())

    # ------------------------------------------------------------------
    # System config
    # ------------------------------------------------------------------
    @staticmethod
    async def get_all_configs(db: AsyncSession) -> list[SystemConfig]:
        q = select(SystemConfig).order_by(SystemConfig.key)
        result = await db.execute(q)
        return list(result.scalars().all())

    @staticmethod
    async def get_config(db: AsyncSession, key: str) -> Optional[SystemConfig]:
        q = select(SystemConfig).where(SystemConfig.key == key)
        result = await db.execute(q)
        return result.scalar_one_or_none()

    @staticmethod
    async def get_all_configs_by_category(db: AsyncSession) -> dict[str, list[SystemConfig]]:
        q = select(SystemConfig).order_by(SystemConfig.sort_order, SystemConfig.key)
        result = await db.execute(q)
        items = list(result.scalars().all())
        grouped: dict[str, list[SystemConfig]] = {}
        for item in items:
            grouped.setdefault(item.category or "general", []).append(item)
        return grouped

    @staticmethod
    async def upsert_config(
        db: AsyncSession,
        key: str,
        data: dict,
        updated_by: Optional[str] = None,
    ) -> SystemConfig:
        existing = await AdminService.get_config(db, key)
        if existing:
            for field, val in data.items():
                if val is not None:
                    setattr(existing, field, val)
            existing.updated_by = updated_by
            existing.updated_at = datetime.utcnow()
            await db.commit()
            await db.refresh(existing)
            return existing
        else:
            cfg = SystemConfig(key=key, updated_by=updated_by, **data)
            db.add(cfg)
            await db.commit()
            await db.refresh(cfg)
            return cfg

    @staticmethod
    async def delete_config(db: AsyncSession, key: str) -> bool:
        existing = await AdminService.get_config(db, key)
        if not existing:
            return False
        await db.delete(existing)
        await db.commit()
        return True

    @staticmethod
    async def create_change_log(
        db: AsyncSession,
        config_key: str,
        old_value: Optional[str],
        new_value: Optional[str],
        changed_by: Optional[str] = None,
    ) -> ConfigChangeLog:
        log = ConfigChangeLog(
            config_key=config_key,
            old_value=old_value,
            new_value=new_value,
            changed_by=changed_by,
        )
        db.add(log)
        await db.commit()
        await db.refresh(log)
        return log

    @staticmethod
    async def get_change_logs(db: AsyncSession, config_key: Optional[str] = None, limit: int = 100) -> list[ConfigChangeLog]:
        q = select(ConfigChangeLog)
        if config_key:
            q = q.where(ConfigChangeLog.config_key == config_key)
        q = q.order_by(ConfigChangeLog.changed_at.desc()).limit(limit)
        result = await db.execute(q)
        return list(result.scalars().all())

    @staticmethod
    async def set_config(db: AsyncSession, key: str, value: str, description: Optional[str] = None, updated_by: Optional[str] = None) -> SystemConfig:
        existing = await AdminService.get_config(db, key)
        if existing:
            existing.value = value
            if description is not None:
                existing.description = description
            existing.updated_by = updated_by
            existing.updated_at = datetime.utcnow()
            await db.commit()
            await db.refresh(existing)
            return existing
        else:
            cfg = SystemConfig(
                key=key,
                value=value,
                description=description,
                updated_by=updated_by,
            )
            db.add(cfg)
            await db.commit()
            await db.refresh(cfg)
            return cfg


