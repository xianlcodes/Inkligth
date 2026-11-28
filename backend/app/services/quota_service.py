"""平台免费翻译额度服务。

额度规则（2026-11 定稿，月度额度版）：
- platform_free_translations > 0：每人每月 N 次「PDF 文献翻译」免费额度，
  按北京时间月界每月自动重置（monthly_month != 本月即懒重置，无需定时任务）；
- 月度次数用完后，回退消耗 free_translations 奖励余额（邀请奖励、
  签到里程碑等运营场景发放），两者都为 0 才判定额度不足；
- 后台不限量开关开启：不扣减任何余额，仅记录 used_count 供运营统计；
- 仅 PDF 原位翻译任务消耗额度；用户自配 AI 引擎时不消耗（无限量）；
- 扣减用 UPDATE ... WHERE 余额充足 + RETURNING 校验，保证并发下不会超发；
- 任务因 AI 失败而中止时返还额度；用户主动取消不返还（已发生的调用无法撤回）。
"""
import asyncio
import logging
from datetime import datetime

from sqlalchemy import text, update
from sqlalchemy.exc import IntegrityError

from app.db.database import AlibabaSessionLocal
from app.models.user_quota import UserQuota
from app.utils.timezone import now_bjt

logger = logging.getLogger(__name__)

# 单 worker 部署（uvicorn --workers 1）：进程内锁让扣减完全串行化。
# RETURNING 校验是第二层保险：即使未来扩多实例，也能通过
# 「返回值必须 >= 0」拦截任何快照语义差异导致的超发。
_consume_lock = asyncio.Lock()


_table_ready = False


async def _ensure_quota_table() -> None:
    """确保 user_quotas 表与新增列存在（幂等，仅首次或检测到缺失时执行）。"""
    global _table_ready
    if _table_ready:
        return
    from app.db.database import alibaba_engine, AlibabaBase
    async with alibaba_engine.begin() as conn:
        await conn.run_sync(
            AlibabaBase.metadata.create_all, tables=[UserQuota.__table__]
        )

    # 列自愈：create_all 不会给已存在的表加新列，这里补 ALTER。
    # ⚠️ 每条 ALTER 必须用独立事务：PostgreSQL 事务内任一语句失败会中止整个
    # 事务，后续语句全部报 InFailedSQLTransactionError——曾因此导致补列永远
    # 失败（第一条 prefer_free 撞"已存在"被吞掉后，事务已中止），/users/me
    # 的额度查询持续报错、额度信息始终回退默认值 0。
    # ADD COLUMN IF NOT EXISTS 幂等，列已存在时不再报错。
    heals = [
        ("prefer_free", "BOOLEAN NOT NULL DEFAULT FALSE"),
        ("monthly_used", "INTEGER NOT NULL DEFAULT 0"),
        ("monthly_month", "VARCHAR(7)"),
    ]
    for column, ddl in heals:
        async with alibaba_engine.begin() as conn:
            try:
                await conn.execute(text(
                    f"ALTER TABLE user_quotas ADD COLUMN IF NOT EXISTS {column} {ddl}"
                ))
            except Exception as e:
                # 非 PostgreSQL 方言不支持 IF NOT EXISTS 时的兜底：重复列忽略
                if 'duplicate column' not in str(e).lower() and 'already exists' not in str(e).lower():
                    raise
    _table_ready = True
    logger.warning("user_quotas 表/列已自动补建（建议补跑 migrations/006、007、008）")


class QuotaService:
    @staticmethod
    async def _get_or_create(session, user_id: str) -> UserQuota:
        """取额度记录；不存在则按平台配置赠送额度懒创建（幂等，防并发重复插入）。

        表缺失（未跑迁移）时自动建表后重试一次，避免线上 500。
        """
        try:
            return await QuotaService._get_or_create_inner(session, user_id)
        except Exception as e:
            msg = str(e).lower()
            if 'does not exist' in msg or 'undefinedtable' in msg or 'no such table' in msg:
                await _ensure_quota_table()
                # 原会话可能已失效，换一个新会话重试
                from app.db.database import AlibabaSessionLocal as _factory
                async with _factory() as fresh:
                    return await QuotaService._get_or_create_inner(fresh, user_id)
            raise

    @staticmethod
    async def _get_or_create_inner(session, user_id: str) -> UserQuota:
        quota = await session.get(UserQuota, user_id)
        if quota:
            return quota
        # 新用户不预发奖励余额：月度额度按 platform_free_translations 配置
        # 逐月生效（懒创建 + 跨月懒重置），余额由运营场景（邀请奖励/签到）累加
        quota = UserQuota(
            user_id=user_id,
            free_translations=0,
            used_count=0,
        )
        session.add(quota)
        try:
            await session.commit()
        except IntegrityError:
            # 并发下别的请求已创建：回滚后取已有记录
            await session.rollback()
            quota = await session.get(UserQuota, user_id)
            if quota is None:
                raise
        await session.refresh(quota)
        return quota

    @staticmethod
    async def get_summary(user_id: str) -> dict:
        """返回 {remaining, used, total_granted, prefer_free, unlimited, monthly_limit}。

        remaining = 本月剩余次数 + 奖励余额，与 consume 的扣减顺序对应，
        前端展示与准入判断统一用这个口径。
        """
        from app.services.platform_config_service import PlatformConfigService
        monthly_limit, unlimited = await PlatformConfigService.get_monthly_free_quota()
        month = now_bjt().strftime("%Y-%m")
        async with AlibabaSessionLocal() as session:
            quota = await QuotaService._get_or_create(session, user_id)
            if quota.monthly_month == month:
                monthly_remaining = max(monthly_limit - quota.monthly_used, 0)
            else:
                # 计数月份不是本月：月度次数已随月界重置
                monthly_remaining = monthly_limit
            balance = max(quota.free_translations, 0)
            remaining = monthly_remaining + balance
            return {
                "remaining": remaining,
                "used": quota.used_count,
                "total_granted": remaining + quota.used_count,
                "prefer_free": bool(quota.prefer_free),
                "unlimited": unlimited,
                "monthly_limit": monthly_limit,
            }

    @staticmethod
    async def set_preference(user_id: str, prefer_free: bool) -> None:
        """设置翻译通道偏好：True = 优先使用平台免费额度。"""
        async with AlibabaSessionLocal() as session:
            await QuotaService._get_or_create(session, user_id)
            await session.execute(
                update(UserQuota)
                .where(UserQuota.user_id == user_id)
                .values(
                    prefer_free=bool(prefer_free),
                    updated_at=datetime.utcnow(),
                )
            )
            await session.commit()
        logger.info("翻译通道偏好更新: user=%s prefer_free=%s", user_id, prefer_free)

    @staticmethod
    async def remaining(user_id: str) -> int:
        summary = await QuotaService.get_summary(user_id)
        return summary["remaining"]

    @staticmethod
    async def consume(user_id: str) -> bool:
        """原子扣减 1 次。返回 False 表示额度不足。

        扣减顺序与 get_summary 的 remaining 口径一致：
        1. 本月免费次数（月度额度模式，跨月懒重置）；
        2. 次数用完 → 奖励余额（邀请奖励、签到里程碑等运营场景发放）。

        不限量模式（后台开关开启）：不扣减任何余额直接放行，
        仅 used_count +1 记账供运营统计；此时永远返回 True。

        并发双保险（生产为单 worker 部署）：
        1. 进程内 _consume_lock 串行化扣减；
        2. UPDATE ... WHERE 余额充足 + RETURNING 校验——若任何数据库
           快照语义差异导致超发，回滚并视为额度不足。
        """
        from app.services.platform_config_service import PlatformConfigService
        monthly_limit, unlimited = await PlatformConfigService.get_monthly_free_quota()

        if unlimited:
            async with AlibabaSessionLocal() as session:
                await QuotaService._get_or_create(session, user_id)
                await session.execute(
                    update(UserQuota)
                    .where(UserQuota.user_id == user_id)
                    .values(
                        used_count=UserQuota.used_count + 1,
                        updated_at=datetime.utcnow(),
                    )
                )
                await session.commit()
            logger.info("平台额度不限量模式，仅记账不扣减: user=%s", user_id)
            return True

        async with _consume_lock:
            async with AlibabaSessionLocal() as session:
                quota = await QuotaService._get_or_create(session, user_id)
                month = now_bjt().strftime("%Y-%m")

                # 跨月懒重置：计数月份不是本月 → 月度次数已随月界恢复
                if quota.monthly_month != month:
                    await session.execute(
                        update(UserQuota)
                        .where(UserQuota.user_id == user_id)
                        .values(
                            monthly_used=0,
                            monthly_month=month,
                            updated_at=datetime.utcnow(),
                        )
                    )
                    quota.monthly_used = 0

                # 1) 本月免费次数
                if quota.monthly_used < monthly_limit:
                    result = await session.execute(
                        update(UserQuota)
                        .where(
                            UserQuota.user_id == user_id,
                            UserQuota.monthly_month == month,
                            UserQuota.monthly_used < monthly_limit,
                        )
                        .values(
                            monthly_used=UserQuota.monthly_used + 1,
                            used_count=UserQuota.used_count + 1,
                            updated_at=datetime.utcnow(),
                        )
                        .returning(UserQuota.monthly_used)
                    )
                    row = result.first()
                    if row is not None and 0 < row[0] <= monthly_limit:
                        await session.commit()
                        logger.info(
                            "月度免费额度扣减: user=%s 本月已用 %d/%d",
                            user_id, row[0], monthly_limit,
                        )
                        return True
                    # 并发抢额失败（理论上单 worker + 锁不会发生）：回滚并视为不足
                    await session.rollback()
                    logger.warning("月度额度扣减校验失败，视为额度不足: user=%s", user_id)
                    return False

                # 2) 本月次数用完 → 奖励余额兜底
                result = await session.execute(
                    update(UserQuota)
                    .where(
                        UserQuota.user_id == user_id,
                        UserQuota.free_translations > 0,
                    )
                    .values(
                        free_translations=UserQuota.free_translations - 1,
                        used_count=UserQuota.used_count + 1,
                        updated_at=datetime.utcnow(),
                    )
                    .returning(UserQuota.free_translations)
                )
                row = result.first()
                if row is not None and row[0] >= 0:
                    await session.commit()
                    logger.info("奖励余额扣减: user=%s 剩余=%d", user_id, row[0])
                    return True
                # 额度不足（或防御性拦截负值）：回滚本次写操作
                await session.rollback()
                if row is not None and row[0] < 0:
                    await session.execute(
                        update(UserQuota)
                        .where(UserQuota.user_id == user_id)
                        .values(free_translations=0)
                    )
                    await session.commit()
                    logger.error("检测到奖励余额负值并已钳制为 0: user=%s", user_id)
                logger.info("本月免费额度与奖励余额均不足: user=%s", user_id)
                return False

    @staticmethod
    async def refund(user_id: str) -> None:
        """返还 1 次（任务因 AI 失败中止时调用）。

        返还与 consume 的扣减顺序对应：本月仍有计数记录 → 回退本月次数；
        否则回退奖励余额（跨月边界下两者对用户可用量的效果等价）。
        不限量模式下余额未扣减过，只回退 used_count 记账。
        """
        from app.services.platform_config_service import PlatformConfigService
        _, unlimited = await PlatformConfigService.get_monthly_free_quota()

        if unlimited:
            async with AlibabaSessionLocal() as session:
                await QuotaService._get_or_create(session, user_id)
                await session.execute(
                    update(UserQuota)
                    .where(
                        UserQuota.user_id == user_id,
                        UserQuota.used_count > 0,
                    )
                    .values(
                        used_count=UserQuota.used_count - 1,
                        updated_at=datetime.utcnow(),
                    )
                )
                await session.commit()
            logger.info("平台额度不限量模式，返还仅回退记账: user=%s", user_id)
            return

        async with AlibabaSessionLocal() as session:
            quota = await QuotaService._get_or_create(session, user_id)
            month = now_bjt().strftime("%Y-%m")
            if quota.monthly_month == month and quota.monthly_used > 0:
                # 本月次数回退（used_count 已随扣减 +1，这里同步 -1）
                await session.execute(
                    update(UserQuota)
                    .where(
                        UserQuota.user_id == user_id,
                        UserQuota.monthly_month == month,
                        UserQuota.monthly_used > 0,
                    )
                    .values(
                        monthly_used=UserQuota.monthly_used - 1,
                        used_count=UserQuota.used_count - 1,
                        updated_at=datetime.utcnow(),
                    )
                )
            else:
                # 奖励余额回退（含跨月边界：本月前扣的月度次数按余额补回）
                await session.execute(
                    update(UserQuota)
                    .where(
                        UserQuota.user_id == user_id,
                        UserQuota.used_count > 0,
                    )
                    .values(
                        free_translations=UserQuota.free_translations + 1,
                        used_count=UserQuota.used_count - 1,
                        updated_at=datetime.utcnow(),
                    )
                )
            await session.commit()
        logger.info("平台额度返还: user=%s", user_id)

    @staticmethod
    async def add_free(user_id: str, amount: int, reason: str = "") -> None:
        """赠送额度（签到里程碑等运营场景），amount 必须 > 0。"""
        if amount <= 0:
            return
        async with AlibabaSessionLocal() as session:
            await QuotaService._get_or_create(session, user_id)
            await session.execute(
                update(UserQuota)
                .where(UserQuota.user_id == user_id)
                .values(
                    free_translations=UserQuota.free_translations + amount,
                    updated_at=datetime.utcnow(),
                )
            )
            await session.commit()
        logger.info("平台额度赠送: user=%s +%d（%s）", user_id, amount, reason)
