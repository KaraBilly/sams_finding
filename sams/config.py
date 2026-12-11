"""路径、阈值与关键词配置：所有模块共用。

数据与产物默认都落在项目内（data/、output/），可用环境变量改到别处。
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
ENV_FILE = PROJECT / ".env"
SOURCES_FILE = Path(os.getenv("SAMS_SOURCES_FILE", PROJECT / "config" / "sources.json"))
DATA_DIR = Path(os.getenv("SAMS_DATA_DIR", PROJECT / "data"))
OUT_DIR = Path(os.getenv("SAMS_OUT_DIR", PROJECT / "output"))
WORK_DIR = Path(os.getenv("SAMS_WORK_DIR", "/tmp/sams_monitor"))
CHECKPOINT = DATA_DIR / "checkpoint.json"
USAGE_LOG = DATA_DIR / "usage.jsonl"
STATE_DB = DATA_DIR / "state.sqlite"

XHS_MCP_BASE = os.getenv("XHS_MCP_BASE_URL", "http://localhost:18060")
OLLAMA_BASE = os.getenv("OLLAMA_URL", "http://localhost:11434")
OLLAMA_TRIAGE_MODEL = os.getenv("OLLAMA_TRIAGE_MODEL", "qwen2.5vl:3b")
WSA_URL = "https://api.wsa.cloud.tencent.com/SearchPro"
FEISHU_BASE = "https://open.feishu.cn/open-apis"

COLD_START_SECONDS = 86400
MAX_TOTAL_IMAGES = 40
MAX_ITEMS_PER_IMAGE = 12
MAX_REFINE = 20
VISION_WORKERS = 4
COLLAGE_MIN_TAGS = 3

DROP_WORDS = (
    "降价", "特价", "骨折价", "直降", "discount", "立省", "半价", "清仓",
    "秒杀", "到手价", "补贴", "大促", "好价", "捡漏",
)
PRICE_COMPARE = re.compile(
    r"原价\s*\d|[\d.]+\s*(?:元|块)?\s*(?:→|->|➜|降至|降到|现价)\s*[\d.]+"
)


def load_env(path: Path) -> None:
    """把 .env 里的键值读进环境变量（不覆盖已有值）。"""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def now_ts() -> int:
    """当前时间戳一律用 date +%s 取，不手写。"""
    out = subprocess.run(["date", "+%s"], capture_output=True, text=True, check=True)
    return int(out.stdout.strip())
