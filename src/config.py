import os
from dataclasses import dataclass

from dotenv import load_dotenv


@dataclass(frozen=True)
class Config:
    telegram_bot_token: str
    litellm_api_base: str
    litellm_api_key: str
    litellm_model: str
    whisper_model: str
    log_level: str
    data_dir: str
    webapp_port: int
    webapp_url: str

    @classmethod
    def from_env(cls) -> "Config":
        load_dotenv()
        webapp_port = int(os.getenv("WEBAPP_PORT", "8443"))
        webapp_url = os.getenv("WEBAPP_URL", "")
        return cls(
            telegram_bot_token=os.environ["TELEGRAM_BOT_TOKEN"],
            litellm_api_base=os.environ["LITELLM_API_BASE"],
            litellm_api_key=os.getenv("LITELLM_API_KEY", ""),
            litellm_model=os.getenv("LITELLM_MODEL", "gpt-4"),
            whisper_model=os.getenv("WHISPER_MODEL", "whisper-1"),
            log_level=os.getenv("LOG_LEVEL", "INFO"),
            data_dir=os.getenv("DATA_DIR", "data"),
            webapp_port=webapp_port,
            webapp_url=webapp_url,
        )
