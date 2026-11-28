"""无需登录的公开元信息（营销页展示用，只暴露非敏感数字）。"""
from fastapi import APIRouter

from app.services.platform_config_service import PlatformConfigService

router = APIRouter()


@router.get("/quota-info")
async def public_quota_info():
    """营销页展示的免费额度数字（不含任何用户/密钥信息）。"""
    monthly_limit, _unlimited = await PlatformConfigService.get_monthly_free_quota()
    reward = await PlatformConfigService.get_invite_reward_quota()
    return {
        "monthly_free_quota": monthly_limit,
        "invite_reward_quota": reward,
    }
