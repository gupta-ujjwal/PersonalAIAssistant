import logging
import tempfile
from pathlib import Path

import httpx

logger = logging.getLogger(__name__)


class Transcriber:
    """Transcribes audio files using the OpenAI-compatible /audio/transcriptions endpoint."""

    def __init__(self, api_base: str, api_key: str, model: str = "whisper-1") -> None:
        self._api_base = api_base.rstrip("/")
        self._api_key = api_key
        self._model = model

    async def transcribe(self, audio_data: bytes, filename: str = "voice.ogg") -> str:
        """Transcribe audio bytes and return the text.

        Args:
            audio_data: Raw audio file bytes.
            filename: Original filename (used for MIME type detection).

        Returns:
            Transcribed text string.

        Raises:
            TranscriptionError: If transcription fails.
        """
        url = f"{self._api_base}/audio/transcriptions"
        headers: dict[str, str] = {}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        async with httpx.AsyncClient(timeout=120) as client:
            response = await client.post(
                url,
                headers=headers,
                files={"file": (filename, audio_data)},
                data={"model": self._model},
            )
            response.raise_for_status()
            result = response.json()

        text = result.get("text", "").strip()
        if not text:
            raise TranscriptionError("Transcription returned empty text")
        return text


class TranscriptionError(Exception):
    pass
