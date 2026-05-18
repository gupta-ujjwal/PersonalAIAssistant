import hashlib
import logging

import litellm

logger = logging.getLogger(__name__)


class Embedder:
    """Generate text embeddings via LiteLLM."""

    def __init__(self, api_base: str, api_key: str, model: str = "text-embedding-3-small") -> None:
        self._api_base = api_base
        self._api_key = api_key
        self._model = model

    async def embed(self, text: str) -> list[float]:
        """Get embedding vector for a text string."""
        response = await litellm.aembedding(
            model=self._model,
            input=[text],
            api_base=self._api_base,
            api_key=self._api_key,
        )
        return response.data[0]["embedding"]

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        """Get embedding vectors for multiple texts."""
        if not texts:
            return []
        response = await litellm.aembedding(
            model=self._model,
            input=texts,
            api_base=self._api_base,
            api_key=self._api_key,
        )
        return [item["embedding"] for item in response.data]

    @staticmethod
    def content_hash(text: str) -> str:
        return hashlib.md5(text.encode()).hexdigest()
