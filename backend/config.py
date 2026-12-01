"""配置：从 backend/.env 读取，缺省值兜底。"""
import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

# 国内行情/日历源一律直连，不走系统代理（2026-11-18 事故）：
# Python 的 getproxies() 读系统 HTTP 代理，且忽略系统 ExceptionsList，于是
# tushare/东财/腾讯请求全被塞进代理隧道；代理一抖动就是 30s ReadTimeout。
# requests 用 endswith 匹配，按后缀列即可；境外聚合源（newsnow）保留代理。
_DIRECT_HOSTS = (
    "127.0.0.1,localhost,.eastmoney.com,.gtimg.cn,.qq.com,.waditu.com,"
    ".tushare.pro,.chinabond.com.cn,.10jqka.com.cn,.jin10.com,.wallstcn.com,.tgb.cn"
)
for _var in ("NO_PROXY", "no_proxy"):
    _current = os.environ.get(_var, "").strip()
    os.environ[_var] = f"{_current},{_DIRECT_HOSTS}" if _current else _DIRECT_HOSTS

# Tushare token（可选；留空则自动使用免费公开行情接口，部分历史全市场/资金流/份额接口需自行注册并充值积分后填入）
TUSHARE_TOKEN = os.getenv("TUSHARE_TOKEN", "").strip()
TUSHARE_ENABLED = bool(TUSHARE_TOKEN)

# SQLite 数据库文件路径（相对路径统一以 backend 目录为基准）
_configured_db_path = Path(os.getenv("DB_PATH", "reviews.db")).expanduser()
DB_PATH = str(
    _configured_db_path
    if _configured_db_path.is_absolute()
    else (BASE_DIR / _configured_db_path).resolve()
)

# 接口缓存时长（秒），行情类接口缓存 1 小时，避免重复消耗 Tushare 积分
CACHE_TTL = int(os.getenv("CACHE_TTL_SECONDS", "3600"))

# AI 复盘简报（可选）：模型只做信息整理，不给交易指令。
# 未配置时不影响其他功能，/api/ai/briefing 返回 503。
AI_ENABLED = os.getenv("AI_ENABLED", "").strip().lower() in ("1", "true", "yes")
AI_BASE_URL = os.getenv("AI_BASE_URL", "").strip().rstrip("/")
AI_MODEL = os.getenv("AI_MODEL", "").strip()
AI_API_KEY = os.getenv("AI_API_KEY", "").strip()
