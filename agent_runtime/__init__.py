from pathlib import Path
from dotenv import load_dotenv

# 获取项目根目录
PROJECT_ROOT = Path(__file__).resolve().parent.parent

# 加载项目根目录下的 .env 配置文件
load_dotenv(PROJECT_ROOT / ".env")