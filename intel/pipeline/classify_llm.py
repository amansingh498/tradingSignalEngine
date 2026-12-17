"""
Optional LLM Classifier Interface (Spec Section 3.5 & P9).
- Temperature 0, strict JSON schema output (type, direction, entities, numbers, confidence).
- Cached by raw_hash and stored with model name.
- Rules ALWAYS win on conflict for T1 sources.
- Disabled cleanly unless OPENAI_API_KEY or GEMINI_API_KEY is configured.
"""
from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Optional

import httpx
from pydantic import BaseModel, Field

from intel.models import RawDocument


class LlmExtractionResult(BaseModel):
    event_type: str
    direction: int = Field(ge=-1, le=1)
    magnitude: float = Field(ge=0.0, le=100.0)
    entities: List[str] = Field(default_factory=list)
    numbers: Dict[str, Any] = Field(default_factory=dict)
    confidence: float = Field(ge=0.0, le=1.0)
    is_rumour: bool = False
    model_name: str = "none"


class LlmClassifier:
    """Optional schema-validated LLM parser with raw_hash cache."""

    def __init__(self, model_name: Optional[str] = None):
        self.api_key = (
            os.environ.get("GEMINI_API_KEY", "").strip()
            or os.environ.get("OPENAI_API_KEY", "").strip()
        )
        self.provider = "gemini" if os.environ.get("GEMINI_API_KEY") else "openai"
        self.model_name = model_name or (
            "gemini-2.0-flash" if self.provider == "gemini" else "gpt-4o-mini"
        )
        self._cache: Dict[str, LlmExtractionResult] = {}

    @property
    def is_enabled(self) -> bool:
        return bool(self.api_key)

    def parse_json_payload(self, raw_json: str) -> Optional[LlmExtractionResult]:
        """Validates raw LLM JSON string strictly against LlmExtractionResult schema."""
        try:
            data = json.loads(raw_json)
            if "model_name" not in data:
                data["model_name"] = self.model_name
            return LlmExtractionResult(**data)
        except Exception:
            return None

    async def classify(self, doc: RawDocument, allowed_types: List[str]) -> Optional[LlmExtractionResult]:
        if not self.is_enabled:
            return None
        if doc.raw_hash and doc.raw_hash in self._cache:
            return self._cache[doc.raw_hash]

        prompt = (
            "Extract a strict JSON object with keys: "
            "event_type (one of " + ", ".join(allowed_types) + "), "
            "direction (-1, 0, or 1), magnitude (0..100), entities (list of NSE symbols), "
            "numbers (dict), confidence (0..1), is_rumour (bool). "
            f"Title: {doc.title}\nBody: {doc.body[:1200]}"
        )

        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                if self.provider == "openai":
                    resp = await client.post(
                        "https://api.openai.com/v1/chat/completions",
                        headers={"Authorization": f"Bearer {self.api_key}"},
                        json={
                            "model": self.model_name,
                            "temperature": 0,
                            "response_format": {"type": "json_object"},
                            "messages": [{"role": "user", "content": prompt}],
                        },
                    )
                    resp.raise_for_status()
                    text = resp.json()["choices"][0]["message"]["content"]
                else:
                    resp = await client.post(
                        f"https://generativelanguage.googleapis.com/v1beta/models/{self.model_name}:generateContent?key={self.api_key}",
                        json={
                            "contents": [{"parts": [{"text": prompt}]}],
                            "generationConfig": {"temperature": 0, "responseMimeType": "application/json"},
                        },
                    )
                    resp.raise_for_status()
                    text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]

            parsed = self.parse_json_payload(text)
            if parsed and doc.raw_hash:
                self._cache[doc.raw_hash] = parsed
            return parsed
        except Exception:
            return None
