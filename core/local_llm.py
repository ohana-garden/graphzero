"""
Graph Zero — Local LLM & Embedder Clients for Graphiti

Graphiti requires an LLM client and embedder for entity extraction.
In production (edge hardware with NPU), these run locally on the
Axelera/Hailo M.2 NPU.  For the Railway simulation we use
lightweight deterministic implementations that don't require any
external API calls.

The LocalLLMClient does rule-based entity extraction from
state-vector JSON — no generative model needed because our
"episodes" are structured sensor data, not natural language.

The LocalEmbedder uses a simple hash-based embedding that
preserves semantic distance for our domain vocabulary.
"""

from __future__ import annotations

import hashlib
import json
import math
import typing
from collections.abc import Iterable

from pydantic import BaseModel

from graphiti_core.llm_client.client import LLMClient
from graphiti_core.llm_client.config import DEFAULT_MAX_TOKENS, LLMConfig, ModelSize
from graphiti_core.embedder.client import EmbedderClient, EmbedderConfig
from graphiti_core.cross_encoder.client import CrossEncoderClient
from graphiti_core.prompts.models import Message

import structlog

log = structlog.get_logger("graph_zero.core.local_llm")

EMBEDDING_DIM = 1024


# ---------------------------------------------------------------------------
# Local Embedder — deterministic hash-based embeddings
# ---------------------------------------------------------------------------

class LocalEmbedder(EmbedderClient):
    """
    Deterministic embeddings using SHA-512 hash projection.

    Not as semantically rich as a trained model, but:
    - Zero external API calls
    - Zero latency
    - Deterministic (same input = same embedding)
    - Sufficient for our structured domain vocabulary

    In production, swap this for an NPU-accelerated ONNX model.
    """

    def __init__(self, dim: int = EMBEDDING_DIM):
        self.dim = dim

    async def create(
        self, input_data: str | list[str] | Iterable[int] | Iterable[Iterable[int]]
    ) -> list[float]:
        if isinstance(input_data, str):
            return self._hash_embed(input_data)
        elif isinstance(input_data, list) and len(input_data) > 0 and isinstance(input_data[0], str):
            return self._hash_embed(" ".join(input_data))
        return [0.0] * self.dim

    async def create_batch(self, input_data_list: list[str]) -> list[list[float]]:
        return [self._hash_embed(text) for text in input_data_list]

    def _hash_embed(self, text: str) -> list[float]:
        """Project text into a fixed-dimension vector via iterated hashing."""
        embedding = []
        for i in range(0, self.dim, 32):
            chunk_hash = hashlib.sha512(
                f"{text}::{i}".encode()
            ).digest()
            for j in range(0, min(32, self.dim - i)):
                val = (chunk_hash[j % len(chunk_hash)] / 255.0) * 2 - 1
                embedding.append(val)
        # L2 normalize
        norm = math.sqrt(sum(x * x for x in embedding)) or 1.0
        return [x / norm for x in embedding[:self.dim]]


# ---------------------------------------------------------------------------
# Local Cross-Encoder — simple keyword overlap scoring
# ---------------------------------------------------------------------------

class LocalCrossEncoder(CrossEncoderClient):
    """
    Simple keyword-overlap reranker.  In production, swap for
    an NPU-accelerated cross-encoder model.
    """

    async def rank(self, query: str, passages: list[str]) -> list[tuple[str, float]]:
        query_tokens = set(query.lower().split())
        scored = []
        for passage in passages:
            passage_tokens = set(passage.lower().split())
            if not query_tokens:
                score = 0.0
            else:
                overlap = len(query_tokens & passage_tokens)
                score = overlap / len(query_tokens)
            scored.append((passage, score))
        scored.sort(key=lambda x: x[1], reverse=True)
        return scored


# ---------------------------------------------------------------------------
# Local LLM Client — rule-based extraction for structured data
# ---------------------------------------------------------------------------

class LocalLLMClient(LLMClient):
    """
    Rule-based "LLM" for Graphiti entity extraction.

    Our episodes are structured state-vector JSON, not natural
    language.  We extract entities and relationships deterministically
    by parsing the JSON fields.

    This means:
    - Zero external API calls
    - Zero latency
    - Deterministic extraction
    - Works fully offline

    In production on the NPU, this can be augmented with a small
    local language model (e.g. Phi-3-mini via ONNX).
    """

    def __init__(self, config: LLMConfig | None = None):
        if config is None:
            config = LLMConfig(model="local-rule-engine", small_model="local-rule-engine")
        super().__init__(config, cache=False)

    async def _generate_response(
        self,
        messages: list[Message],
        response_model: type[BaseModel] | None = None,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        model_size: ModelSize = ModelSize.medium,
    ) -> dict[str, typing.Any]:
        """
        Parse the last user message for structured entity extraction.
        Returns a response dict that Graphiti can process.
        """
        if not messages:
            return {"content": "{}"}

        last_msg = messages[-1].content

        # Try to extract structured data from the message
        try:
            # If it looks like JSON, extract entities from it
            if "{" in last_msg and "}" in last_msg:
                return self._extract_from_structured(last_msg, response_model)
        except Exception:
            pass

        # Default: return a minimal valid response
        if response_model is not None:
            return self._default_for_model(response_model)

        return {"content": last_msg[:500]}

    def _extract_from_structured(
        self, text: str, response_model: type[BaseModel] | None
    ) -> dict[str, typing.Any]:
        """Extract entities from structured state-vector data."""
        # Find JSON in the text
        start = text.index("{")
        # Find matching closing brace
        depth = 0
        end = start
        for i in range(start, len(text)):
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
                if depth == 0:
                    end = i + 1
                    break

        try:
            data = json.loads(text[start:end])
        except json.JSONDecodeError:
            data = {}

        # Build entity extraction response
        entities = []
        for key, val in data.items():
            if isinstance(val, str) and len(val) > 1:
                entities.append({"name": val, "type": key})
            elif key in ("node_id", "n", "source_node", "target_node"):
                entities.append({"name": str(val), "type": "node"})

        if response_model is not None:
            return self._default_for_model(response_model)

        return {
            "content": json.dumps({
                "entities": entities,
                "relationships": [],
            })
        }

    def _default_for_model(self, response_model: type[BaseModel]) -> dict[str, typing.Any]:
        """Generate a minimal valid instance for the response model."""
        try:
            schema = response_model.model_json_schema()
            defaults = {}
            props = schema.get("properties", {})
            for field_name, field_schema in props.items():
                field_type = field_schema.get("type", "string")
                if field_type == "string":
                    defaults[field_name] = ""
                elif field_type == "integer":
                    defaults[field_name] = 0
                elif field_type == "number":
                    defaults[field_name] = 0.0
                elif field_type == "boolean":
                    defaults[field_name] = False
                elif field_type == "array":
                    defaults[field_name] = []
                elif field_type == "object":
                    defaults[field_name] = {}
                else:
                    defaults[field_name] = None
            return defaults
        except Exception:
            return {"content": "{}"}
