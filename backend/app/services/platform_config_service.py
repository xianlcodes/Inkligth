"""平台 AI 配置：管理员在后台「系统配置」页可视化管理的免费额度凭据。

六个 SystemConfig 键（category=platform，运行时生效，无需重启）：
- platform_ai_key:             平台兜底 API Key（**Fernet 加密存储**，接口只回掩码）
- platform_ai_base_url:        兜底服务地址（默认智谱）
- platform_ai_model:           免费档模型（默认 glm-4.7-flash；勿填付费模型以免消耗余额）
- platform_quota_unlimited:    不限量开关（开启后免费额度不限次数，每月次数设置失效）
- platform_free_translations:  每用户每月免费翻译次数（不限量未开启时生效；默认 3）
- platform_invite_reward_quota: 邀请奖励——每成功邀请一位新用户注册，邀请者获得的次数（默认 2）

解析优先级：SystemConfig 后台值（非空时）→ .env 环境变量 → 内置默认。
后台保存行为（platform_ai_key 特殊处理）：
- 提交为空 / 含掩码 **** → 保留现有 Key 不变；
- 提交新值 → Fernet 加密后入库；
- 清空配置（删除该键或值置空且无环境变量）→ 平台免费额度停用。
"""
import json
import logging

from sqlalchemy import select, update

from app.core.config import settings
from app.db.database import AlibabaSessionLocal
from app.models.admin import SystemConfig
from app.services.ai_engine_service import decrypt_api_key, encrypt_api_key, mask_api_key

logger = logging.getLogger(__name__)

SECRET_KEY_NAME = "platform_ai_key"

# 不限量开关：开启后免费额度不限次数（每月次数设置失效）
UNLIMITED_KEY = "platform_quota_unlimited"

# 邀请奖励：每成功邀请一位新用户注册，邀请者获得的翻译次数
INVITE_REWARD_KEY = "platform_invite_reward_quota"

# 配置项在管理页的分组归属：其余键归入「平台免费额度」卡片
RECALL_SWITCH_KEY = "recall_emails_enabled"

PROVIDER_PRESETS_KEY = "provider_presets"

DEFAULT_PROVIDER_PRESETS = [
    {"provider": "glm", "label": "GLM (智谱)", "base_url": "https://open.bigmodel.cn/api/paas/v4",
     "model": "glm-4.7-flash", "free": True, "note": "glm-4.7-flash 完全免费，注册即可用"},
    {"provider": "siliconflow", "label": "硅基流动 SiliconFlow", "base_url": "https://api.siliconflow.cn/v1",
     "model": "Qwen/Qwen2.5-7B-Instruct", "free": True, "note": "免费档含多个开源模型，见官网模型中心"},
    {"provider": "openrouter", "label": "OpenRouter", "base_url": "https://openrouter.ai/api/v1",
     "model": "openrouter/free", "free": True, "note": "免费模型加 :free 后缀，或用 openrouter/free 自动路由"},
    {"provider": "qwen", "label": "Qwen (通义千问)", "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
     "model": "qwen-plus", "free": False, "note": "新用户各模型赠 100 万 tokens（90 天有效，需实名认证）"},
    {"provider": "deepseek", "label": "DeepSeek", "base_url": "https://api.deepseek.com",
     "model": "deepseek-chat", "free": False, "note": "按量付费，非高峰时段约半价"},
    {"provider": "kimi", "label": "Kimi (月之暗面)", "base_url": "https://api.moonshot.cn/v1",
     "model": "moonshot-v1-8k", "free": False, "note": "按量付费"},
    {"provider": "agnes", "label": "Agnes", "base_url": "https://apihub.agnes-ai.com/v1",
     "model": "agnes-2.0-flash", "free": True, "note": ""},
]


_CONFIG_LABELS = {
    "recall_no_upload_subject": "召回邮件标题：未上传提醒",
    "recall_no_upload_body": "召回邮件正文：未上传提醒（HTML）",
    "recall_inactive_subject": "召回邮件标题：长期未登录",
    "recall_inactive_body": "召回邮件正文：长期未登录（HTML）",
    "recall_emails_enabled": "自动召回邮件",
    PROVIDER_PRESETS_KEY: "供应商预设列表",
    "platform_ai_key": "平台兜底 API Key",
    "platform_ai_base_url": "平台兜底服务地址",
    "platform_ai_model": "平台兜底模型（免费档）",
    UNLIMITED_KEY: "开启不限量额度",
    "platform_free_translations": "每用户每月免费翻译次数",
    INVITE_REWARD_KEY: "邀请奖励翻译次数",
}

_CONFIG_DESCRIPTIONS = {
    "recall_no_upload_subject": "发给「注册后一直没有使用」用户的邮件标题。留空使用内置默认文案。",
    "recall_no_upload_body": "发给「注册后一直没有使用」用户的邮件正文（HTML）。留空使用内置默认文案。",
    "recall_inactive_subject": "发给「30~60 天未登录」用户的邮件标题。留空使用内置默认文案。",
    "recall_inactive_body": "发给「30~60 天未登录」用户的邮件正文（HTML）。留空使用内置默认文案。",
    "recall_emails_enabled": (
        "每天 10:00 自动发送提醒邮件：注册满 3 天未上传文献的用户，以及 30~60 天未登录的用户。"
        "每个用户每种邮件最多收到一封，不会重复骚扰。"
    ),
    PROVIDER_PRESETS_KEY: (
        "用户 AI 设置页下拉的预置供应商（JSON 数组）。"
        '每项格式：{"provider":"英文标识","label":"显示名","base_url":"API地址","model":"默认模型","free":true/false,"note":"说明"}。'
        "修改保存后用户端立即生效。"
    ),
    "platform_ai_key": "新用户免费翻译使用的服务 Key。保存后立即生效；列表中只显示掩码，提交含****的值表示不修改。",
    "platform_ai_base_url": "平台免费额度调用的服务地址（OpenAI 兼容）。",
    "platform_ai_model": "平台免费额度调用的模型。务必使用免费档模型（如 glm-4.7-flash），填付费模型会消耗账户余额！",
    UNLIMITED_KEY: "开启后所有用户的平台免费翻译不再限次数（下方每月次数设置不再生效）。关闭时按每月次数限额。",
    "platform_free_translations": "不限量未开启时，每个用户每月可用的平台免费 PDF 翻译次数，每月 1 日自动重置。设为 0 停用免费额度。邀请奖励、签到里程碑的赠送余额在每月次数用完后自动启用。",
    INVITE_REWARD_KEY: "每成功邀请一位新用户注册，邀请者获得的额外翻译次数（加入奖励余额，月度次数用完后可用）。设为 0 关闭邀请奖励。",
}

_BUILTIN_DEFAULTS = {
    "recall_no_upload_subject": "你的免费文献翻译额度还在，上传第一篇文献试试",
    "recall_no_upload_body": "<div style=\"font-family:-apple-system,'Segoe UI',Roboto,Arial,sans-serif;max-width:560px;margin:0 auto;color:#1e293b;\"><h2 style=\"color:#2e7d4f;\">hi，欢迎来到研墨</h2><p>你的账号还没有上传过文献。</p><p>账号里赠送的 <strong>1 篇文献免费翻译额度</strong> 仍然有效——上传一篇 PDF，就能得到保留原排版的双语对照译文。</p><p style=\"margin:24px 0;\"><a href=\"https://www.inklight.cn/literature\" style=\"background:#2e7d4f;color:#fff;padding:10px 22px;border-radius:8px;text-decoration:none;\">上传文献并翻译</a></p><p style=\"color:#64748b;font-size:13px;\">如果不想再收到此类邮件，请回复本邮件告知，我们会为你关闭。</p></div>",
    "recall_inactive_subject": "好久不见，研墨的新变化等你回来",
    "recall_inactive_body": "<div style=\"font-family:-apple-system,'Segoe UI',Roboto,Arial,sans-serif;max-width:560px;margin:0 auto;color:#1e293b;\"><h2 style=\"color:#2e7d4f;\">好久不见</h2><p>你已经有一段时间没有登录研墨了。</p><p>这阵子我们改进了文献翻译（保留原排版的双语对照）、AI 精读问答和组会 PPT 生成，上传一篇 PDF 就能直接用。</p><p style=\"margin:24px 0;\"><a href=\"https://www.inklight.cn/dashboard\" style=\"background:#2e7d4f;color:#fff;padding:10px 22px;border-radius:8px;text-decoration:none;\">回到研墨</a></p><p style=\"color:#64748b;font-size:13px;\">如果不想再收到此类邮件，请回复本邮件告知，我们会为你关闭。</p></div>",
    "recall_emails_enabled": "false",
    PROVIDER_PRESETS_KEY: json.dumps(DEFAULT_PROVIDER_PRESETS, ensure_ascii=False, indent=2),
    "platform_ai_key": "",  # 默认无：未配置时平台免费额度停用
    "platform_ai_base_url": "https://open.bigmodel.cn/api/paas/v4",
    "platform_ai_model": "glm-4.7-flash",
    UNLIMITED_KEY: "false",
    "platform_free_translations": "3",
    INVITE_REWARD_KEY: "2",
}

# 供应商预设（用户 AI 设置页下拉动态读取；管理员可在系统配置 provider_presets 编辑 JSON）
# 信息核实于 2026-11（各平台官方文档），base_url 均为 OpenAI 兼容接口。
_ENV_FALLBACK = {
    "provider_presets": None,
    "platform_ai_key": "DEFAULT_AI_KEY",
    "platform_ai_base_url": "DEFAULT_AI_BASE_URL",
    "platform_ai_model": "PLATFORM_FALLBACK_MODEL",
    "platform_free_translations": "PLATFORM_FREE_TRANSLATIONS",
}


class PlatformConfigService:
    @staticmethod
    async def ensure_seeded() -> None:
        """启动时幂等写入 4 个配置行（带中文说明）；已存在的键不覆盖。"""
        try:
            async with AlibabaSessionLocal() as db:
                existing = (
                    await db.execute(
                        select(SystemConfig.key).where(
                            SystemConfig.key.in_(_CONFIG_LABELS.keys())
                        )
                    )
                ).scalars().all()
                missing = set(_CONFIG_LABELS) - set(existing)
                category_of = {
                    "recall_no_upload_subject": "notification",
                    "recall_no_upload_body": "notification",
                    "recall_inactive_subject": "notification",
                    "recall_inactive_body": "notification",
                    PROVIDER_PRESETS_KEY: "platform",
                    SECRET_KEY_NAME: "platform",
                    "platform_ai_base_url": "platform",
                    "platform_ai_model": "platform",
                    UNLIMITED_KEY: "platform",
                    "platform_free_translations": "platform",
                    INVITE_REWARD_KEY: "platform",
                    "recall_emails_enabled": "notification",
                }
                type_of = {
                    PROVIDER_PRESETS_KEY: "textarea",
                    UNLIMITED_KEY: "toggle",
                    "platform_free_translations": "number",
                    INVITE_REWARD_KEY: "number",
                    "recall_emails_enabled": "toggle",
                    "recall_no_upload_subject": "text",
                    "recall_inactive_subject": "text",
                    "recall_no_upload_body": "textarea",
                    "recall_inactive_body": "textarea",
                }
                for key in sorted(missing):
                    db.add(SystemConfig(
                        key=key,
                        value=_BUILTIN_DEFAULTS[key] if key != SECRET_KEY_NAME else None,
                        category=category_of.get(key, "general"),
                        config_type=type_of.get(key, "text"),
                        label=_CONFIG_LABELS[key],
                        description=_CONFIG_DESCRIPTIONS[key],
                        is_critical=key == SECRET_KEY_NAME,
                        requires_restart=False,
                        scope="admin",
                        default_value=_BUILTIN_DEFAULTS[key] or None,
                    ))
                if missing:
                    await db.commit()
                    logger.info("平台 AI 配置项已写入系统配置: %s", sorted(missing))
                # 语义变更时同步刷新说明/名称（仅 label/description，不覆盖管理员配置的 value）：
                # platform_free_translations 语义为「每人每月 N 次」，老库的旧文案看不到新语义提示
                await db.execute(
                    update(SystemConfig)
                    .where(SystemConfig.key == "platform_free_translations")
                    .values(
                        label=_CONFIG_LABELS["platform_free_translations"],
                        description=_CONFIG_DESCRIPTIONS["platform_free_translations"],
                    )
                )
                await db.commit()
        except Exception as e:
            logger.warning("平台 AI 配置种子写入失败（不影响启动）: %s", e)

    @staticmethod
    async def _get_raw(key: str) -> str | None:
        """读取后台配置原值（platform_ai_key 返回的是密文）。不存在/为空 → None。"""
        async with AlibabaSessionLocal() as db:
            row = (
                await db.execute(select(SystemConfig).where(SystemConfig.key == key))
            ).scalar_one_or_none()
        if row is None or row.value is None or str(row.value).strip() == "":
            return None
        return str(row.value).strip()

    @staticmethod
    async def get_monthly_free_quota() -> tuple[int, bool]:
        """解析月度免费额度配置（不解密兜底 Key，供额度服务高频调用）。

        返回 (monthly_limit, unlimited)：
        - platform_quota_unlimited 开关开启 → unlimited=True，monthly_limit 归 0，
          额度逻辑全部走不限量分支；
        - 关闭时 monthly_limit = platform_free_translations 值（每人每月次数，
          0 = 停用免费额度）。
        优先级：后台配置 → 环境变量 PLATFORM_FREE_TRANSLATIONS → 内置默认。
        """
        raw_toggle = await PlatformConfigService._get_raw(UNLIMITED_KEY)
        unlimited = bool(raw_toggle) and raw_toggle.strip().lower() in ("true", "1")
        if unlimited:
            # 不限量：monthly_limit 归 0，所有额度判断走 unlimited 分支
            return 0, True

        raw = await PlatformConfigService._get_raw("platform_free_translations")
        raw = raw or str(settings.PLATFORM_FREE_TRANSLATIONS)
        try:
            val = int(raw)
        except ValueError:
            logger.warning("platform_free_translations 配置非法（%r），回退默认 3", raw)
            return 3, False
        return max(0, val), False

    @staticmethod
    async def get_invite_reward_quota() -> int:
        """邀请奖励次数：每成功邀请一位新用户注册，邀请者获得的次数（0 = 关闭）。"""
        raw = await PlatformConfigService._get_raw(INVITE_REWARD_KEY)
        try:
            return max(0, int(raw)) if raw else 2
        except ValueError:
            logger.warning("platform_invite_reward_quota 配置非法（%r），回退默认 2", raw)
            return 2

    @staticmethod
    async def resolve() -> dict:
        """解析平台兜底凭据：DB 优先 → 环境变量 → 内置默认。

        返回 {key, base_url, model, free_translations, unlimited, configured}；
        key 为解密后的明文，仅供服务端调用使用。
        """
        # key：后台密文 → 解密；失败视为未配置（防止改坏后全站报错）
        key = None
        encrypted = await PlatformConfigService._get_raw(SECRET_KEY_NAME)
        if encrypted:
            try:
                key = decrypt_api_key(encrypted)
            except Exception as e:
                logger.error("platform_ai_key 解密失败，平台免费额度停用: %s", e)
        if not key:
            key = settings.DEFAULT_AI_KEY or None

        # base_url / model：后台值 → 环境变量 → 内置默认
        base_url = await PlatformConfigService._get_raw("platform_ai_base_url") \
            or settings.DEFAULT_AI_BASE_URL \
            or _BUILTIN_DEFAULTS["platform_ai_base_url"]

        model = await PlatformConfigService._get_raw("platform_ai_model") \
            or settings.PLATFORM_FALLBACK_MODEL \
            or _BUILTIN_DEFAULTS["platform_ai_model"]

        # 篇数：-1 = 不限量（复用轻量解析，避免重复读取）
        free_translations, unlimited = await PlatformConfigService.get_monthly_free_quota()

        return {
            "key": key,
            "base_url": base_url,
            "model": model,
            "free_translations": free_translations,
            "unlimited": unlimited,
            "configured": bool(key),
        }

    @staticmethod
    async def get_provider_presets() -> list[dict]:
        """读取供应商预设：解析后台 JSON；非法/为空时回退内置默认。

        每项字段：provider(标识)、label(显示名)、base_url、model、free(免费?)、note(说明)。
        缺少必填字段的项会被过滤，保证用户下拉不会出现坏数据。
        """
        try:
            raw = await PlatformConfigService._get_raw(PROVIDER_PRESETS_KEY)
        except Exception as e:
            logger.warning("provider_presets 读取失败，回退内置默认: %s", e)
            raw = None

        candidates = None
        if raw:
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, list):
                    candidates = parsed
            except json.JSONDecodeError as e:
                logger.warning("provider_presets JSON 解析失败，回退内置默认: %s", e)

        if candidates is None:
            candidates = DEFAULT_PROVIDER_PRESETS

        presets = []
        for item in candidates:
            if not isinstance(item, dict):
                continue
            provider = str(item.get("provider") or "").strip()
            label = str(item.get("label") or "").strip()
            base_url = str(item.get("base_url") or "").strip()
            model = str(item.get("model") or "").strip()
            if not (provider and label and base_url and model):
                continue
            presets.append({
                "provider": provider[:50],
                "label": label[:80],
                "base_url": base_url[:300],
                "model": model[:100],
                "free": bool(item.get("free")),
                "note": str(item.get("note") or "")[:200],
            })
        if not presets:
            return [dict(x) for x in DEFAULT_PROVIDER_PRESETS]
        return presets

    @staticmethod
    def mask_config_value(key: str, value: str | None) -> str | None:
        """对外展示/审计日志用的掩码：platform_ai_key 解密后掩码，其余原样。"""
        if key != SECRET_KEY_NAME:
            return value
        if not value:
            return None
        try:
            return mask_api_key(decrypt_api_key(value))
        except Exception:
            return "已配置（无法解析）"

    @staticmethod
    def normalize_incoming_secret(key: str, value: str | None) -> str | None:
        """后台提交 platform_ai_key 的规范化：空串/掩码 → None（保持现状），新值 → 加密。"""
        if key != SECRET_KEY_NAME:
            return value
        stripped = (value or "").strip()
        if not stripped or "****" in stripped:
            return None
        return encrypt_api_key(stripped)
