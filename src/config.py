import os
from dataclasses import dataclass

from dotenv import load_dotenv


def parse_alexa_user_map(raw: str) -> dict[str, int]:
    """Parse the ALEXA_USER_MAP env value into {alexa_user_id: telegram_user_id}.

    Format: comma- or newline-separated ``alexaUserId:telegramUserId`` pairs.
    Malformed entries are skipped rather than raising — a misconfigured pair
    surfaces later as an "unmapped userId" WARNING at request time.
    """
    mapping: dict[str, int] = {}
    for entry in raw.replace("\n", ",").split(","):
        entry = entry.strip()
        if not entry:
            continue
        # rpartition on the last ':' — Alexa userIds themselves contain no ':'.
        alexa_id, sep, tg_id = entry.rpartition(":")
        if not sep or not alexa_id.strip() or not tg_id.strip():
            continue
        try:
            mapping[alexa_id.strip()] = int(tg_id.strip())
        except ValueError:
            continue
    return mapping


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
    alexa_user_map: dict[str, int]
    alexa_skill_id: str
    alexa_response_deadline: float

    @property
    def alexa_enabled(self) -> bool:
        """The Alexa endpoint is enabled only when at least one user is mapped."""
        return bool(self.alexa_user_map)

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
            alexa_user_map=parse_alexa_user_map(os.getenv("ALEXA_USER_MAP", "")),
            alexa_skill_id=os.getenv("ALEXA_SKILL_ID", ""),
            alexa_response_deadline=float(os.getenv("ALEXA_RESPONSE_DEADLINE", "7.0")),
        )
