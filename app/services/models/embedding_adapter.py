# -*- coding: utf-8 -*-
# @Time    : 2026-11-03 11:48:47
# @Author  : yangyuexiong
# @File    : embedding_adapter.py

"""独立于聊天模型的有界嵌入适配、响应校验与用量计量。"""

import asyncio
import json
import math
from contextlib import closing
from dataclasses import dataclass
from decimal import Decimal
from urllib.parse import quote

import httpx
from boto3.session import Session
from botocore.config import Config
from botocore.exceptions import (
    BotoCoreError,
    ClientError,
    ConnectTimeoutError,
    CredentialRetrievalError,
    NoCredentialsError,
    PartialCredentialsError,
    ReadTimeoutError,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_config
from app.core.enums import KnowledgeFailure, ModelCapability, ProviderKind
from app.models.models.model_catalog import ModelCatalog
from app.models.models.provider_connection import ProviderConnection
from app.services.models.bedrock_probe import bedrock_failure
from app.services.knowledge.knowledge_parser import KnowledgeProcessingError
from app.services.models.provider_probe import provider_request_headers
from app.services.models.retry_policy import RETRYABLE_HTTP_STATUSES, retry_after_seconds

MAX_EMBEDDING_DIMENSIONS = 4096
EMBEDDING_BATCH_SIZE = 16
MAX_EMBEDDING_INPUT_BYTES = 8192
BEDROCK_TITAN_V2 = "amazon.titan-embed-text-v2:0"
MAX_EMBEDDING_RESPONSE_BYTES = 4 * 1024 * 1024


class EmbeddingTemporaryError(KnowledgeProcessingError):
    """携带嵌入 API 明确返回的短暂状态与重试提示。"""

    def __init__(self, code: KnowledgeFailure, status: int, retry_after: float) -> None:
        """保存脱敏状态和等待秒数，不保存上游正文。"""
        super().__init__(code)
        self.status_code = status
        self.retry_after = retry_after
        self.allow_requeue = True


@dataclass(frozen=True)
class EmbeddingResult:
    """已校验的单位向量与可核对的上游用量。"""

    vectors: list[list[float]]
    tokens: int | None
    cost: Decimal | None


async def load_embedding_model(db: AsyncSession, model_id: int, *, verified: bool = True) -> tuple[ModelCatalog, ProviderConnection]:
    """只接受启用的受支持供应商和独立探测通过的嵌入模型。"""
    model = await db.get(ModelCatalog, model_id)
    provider = await db.get(ProviderConnection, model.provider_id) if model is not None else None
    if (
        model is None
        or provider is None
        or model.is_deleted != 0
        or provider.is_deleted != 0
        or model.status != 1
        or provider.status != 1
        or provider.kind not in {
            ProviderKind.OPENAI,
            ProviderKind.OPENAI_COMPATIBLE,
            ProviderKind.OLLAMA,
            ProviderKind.AZURE_OPENAI,
            ProviderKind.GEMINI,
            ProviderKind.BEDROCK,
        }
        or provider.kind == ProviderKind.BEDROCK and (not provider.region or model.external_id != BEDROCK_TITAN_V2)
        or verified
        and (ModelCapability.EMBEDDING not in (model.verified_capabilities or []) or not model.embedding_dimensions)
    ):
        raise KnowledgeProcessingError(KnowledgeFailure.MODEL_UNAVAILABLE)
    return model, provider


def embedding_identity(model: ModelCatalog, provider: ProviderConnection) -> dict:
    """固定模型、维度及连接身份，凭据轮换不改变向量空间身份。"""
    return {
        "model_id": model.id,
        "external_id": model.external_id,
        "dimensions": model.embedding_dimensions,
        "provider_id": provider.id,
        "provider_kind": provider.kind,
        "base_url": provider.base_url,
        "api_version": provider.api_version,
    }


def normalize_vectors(raw: object, count: int, dimensions: int | None) -> list[list[float]]:
    """严格校验批量、固定维度、有限数值和非零范数，禁止静默截断向量。"""
    if not isinstance(raw, list) or len(raw) != count:
        raise KnowledgeProcessingError(KnowledgeFailure.INVALID_EMBEDDING)
    result = []
    for vector in raw:
        if not isinstance(vector, list) or not 1 <= len(vector) <= MAX_EMBEDDING_DIMENSIONS:
            raise KnowledgeProcessingError(KnowledgeFailure.INVALID_EMBEDDING)
        if dimensions is None:
            dimensions = len(vector)
        if len(vector) != dimensions or any(type(value) not in (int, float) for value in vector):
            raise KnowledgeProcessingError(KnowledgeFailure.INVALID_EMBEDDING)
        try:
            if any(not math.isfinite(value) for value in vector):
                raise KnowledgeProcessingError(KnowledgeFailure.INVALID_EMBEDDING)
            norm = math.sqrt(sum(value * value for value in vector))
        except OverflowError:
            raise KnowledgeProcessingError(KnowledgeFailure.INVALID_EMBEDDING) from None
        if not math.isfinite(norm) or norm <= 0:
            raise KnowledgeProcessingError(KnowledgeFailure.INVALID_EMBEDDING)
        result.append([value / norm for value in vector])
    return result


def _embedding_result(model: ModelCatalog, texts: list[str], dimensions: int | None, raw: object, tokens: int | None) -> EmbeddingResult:
    """使用同一套向量与计量规则校验不同供应商的结果。"""
    vectors = normalize_vectors(raw, len(texts), dimensions)
    if tokens is not None and (type(tokens) is not int or tokens < 0):
        raise KnowledgeProcessingError(KnowledgeFailure.INVALID_EMBEDDING)
    cost = Decimal(tokens) * model.input_price / Decimal(1000000) if tokens is not None and model.input_price is not None else None
    return EmbeddingResult(vectors, tokens, cost)


def _bedrock_embeddings(model: ModelCatalog, provider: ProviderConnection, text: str, timeout: float) -> tuple[list, int | None]:
    """用部署环境的 AWS 凭据签名，调用 Titan Text Embeddings V2。"""
    if model.external_id != BEDROCK_TITAN_V2 or not provider.region:
        raise KnowledgeProcessingError(KnowledgeFailure.MODEL_UNAVAILABLE)
    config = Config(connect_timeout=timeout, read_timeout=timeout, retries=dict(total_max_attempts=1))
    try:
        with closing(Session().client("bedrock-runtime", region_name=provider.region, config=config)) as bedrock:
            response = bedrock.invoke_model(
                modelId=model.external_id,
                contentType="application/json",
                accept="application/json",
                body=json.dumps(dict(inputText=text, dimensions=1024, normalize=True)),
            )
            with response["body"] as body:
                raw = body.read(MAX_EMBEDDING_RESPONSE_BYTES + 1)
        if len(raw) > MAX_EMBEDDING_RESPONSE_BYTES:
            raise KnowledgeProcessingError(KnowledgeFailure.SIZE_LIMIT)
        data = json.loads(raw)
        count = data.get("inputTextTokenCount")
        if count is not None and (type(count) is not int or count < 0):
            raise KnowledgeProcessingError(KnowledgeFailure.INVALID_EMBEDDING)
        return data["embedding"], count
    except ClientError as exc:
        metadata = exc.response.get("ResponseMetadata", {})
        status, failure = bedrock_failure(exc)
        headers = metadata.get("HTTPHeaders", {})
        code = {
            "authentication": KnowledgeFailure.AUTHENTICATION,
            "rate_limit": KnowledgeFailure.RATE_LIMIT,
        }.get(failure, KnowledgeFailure.UPSTREAM)
        permanent = exc.response.get("Error", {}).get("Code") == "ServiceQuotaExceededException"
        if not permanent and status in RETRYABLE_HTTP_STATUSES and headers.get("x-should-retry", "").lower() != "false":
            raise EmbeddingTemporaryError(code, status, retry_after_seconds(headers)) from None
        raise KnowledgeProcessingError(code) from None
    except (ConnectTimeoutError, ReadTimeoutError):
        raise KnowledgeProcessingError(KnowledgeFailure.TIMEOUT) from None
    except (NoCredentialsError, PartialCredentialsError, CredentialRetrievalError):
        raise KnowledgeProcessingError(KnowledgeFailure.AUTHENTICATION) from None
    except BotoCoreError:
        raise KnowledgeProcessingError(KnowledgeFailure.UPSTREAM) from None


async def embed_texts(
    model: ModelCatalog,
    provider: ProviderConnection,
    texts: list[str],
    *,
    dimensions: int | None,
    client: httpx.AsyncClient | None = None,
    timeout_limit: int | None = None,
) -> EmbeddingResult:
    """批量输入有界且关闭隐式截断，网络及响应错误只公开脱敏类别。"""
    if not 1 <= len(texts) <= EMBEDDING_BATCH_SIZE or any(not value.strip() or len(value.encode()) > MAX_EMBEDDING_INPUT_BYTES for value in texts):
        raise KnowledgeProcessingError(KnowledgeFailure.SIZE_LIMIT)
    if timeout_limit is None:
        timeout_limit = get_config().KNOWLEDGE_EMBEDDING_TIMEOUT_SECONDS
    timeout = min(provider.timeout_seconds, timeout_limit)
    if provider.kind == ProviderKind.BEDROCK:
        try:
            async with asyncio.timeout(timeout):
                # 每次只提交一个上游请求，批量超时后不再发出后续请求。
                vectors = []
                counts = []
                for item in texts:
                    vector, tokens = await asyncio.to_thread(_bedrock_embeddings, model, provider, item, timeout)
                    vectors.append(vector)
                    counts.append(tokens)
            return _embedding_result(model, texts, dimensions, vectors, sum(counts) if None not in counts else None)
        except TimeoutError:
            raise KnowledgeProcessingError(KnowledgeFailure.TIMEOUT) from None
        except (ValueError, TypeError, KeyError, AttributeError):
            raise KnowledgeProcessingError(KnowledgeFailure.INVALID_EMBEDDING) from None
    base = httpx.URL(provider.base_url)
    headers = {
        **provider_request_headers(provider),
        "Accept-Encoding": "identity",
    }
    if provider.kind == ProviderKind.GEMINI:
        resource = f"models/{model.external_id.removeprefix('models/')}"
        path = f"/{provider.api_version or 'v1beta'}/models/{quote(resource.removeprefix('models/'), safe='')}:batchEmbedContents"
        url = base.copy_with(path=path)
        payload = {
            "requests": [dict(model=resource, content=dict(parts=[dict(text=text)])) for text in texts],
        }
    elif provider.kind == ProviderKind.OLLAMA:
        path = base.path.rstrip("/")
        if path.endswith("/v1"):
            path = path[:-3]
        url = base.copy_with(path=f"{path}/api/embed")
        payload = {
            "model": model.external_id,
            "input": texts,
            "truncate": False,
        }
    elif provider.kind == ProviderKind.AZURE_OPENAI:
        url = base.copy_with(path=f"{base.path.rstrip('/')}/openai/deployments/{quote(model.external_id, safe='')}/embeddings")
        url = url.copy_add_param("api-version", provider.api_version)
        payload = {
            "input": texts,
        }
    else:
        url = base.copy_with(path=f"{base.path.rstrip('/')}/embeddings")
        payload = {
            "model": model.external_id,
            "input": texts,
            "encoding_format": "float",
        }
    owned = client is None
    if owned:
        client = httpx.AsyncClient(
            timeout=timeout,
            trust_env=False,
            follow_redirects=False,
        )
    try:
        async with asyncio.timeout(timeout):
            async with client.stream("POST", url, headers=headers, json=payload) as response:
                if response.status_code != 200:
                    code = (
                        KnowledgeFailure.AUTHENTICATION
                        if response.status_code in (401, 403)
                        else KnowledgeFailure.RATE_LIMIT
                        if response.status_code == 429
                        else KnowledgeFailure.UPSTREAM
                    )
                    if response.status_code in RETRYABLE_HTTP_STATUSES and response.headers.get("x-should-retry", "").lower() != "false":
                        raise EmbeddingTemporaryError(code, response.status_code, retry_after_seconds(response.headers))
                    raise KnowledgeProcessingError(code)
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise KnowledgeProcessingError(KnowledgeFailure.INVALID_EMBEDDING)
                output = bytearray()
                async for part in response.aiter_bytes():
                    output.extend(part)
                    if len(output) > MAX_EMBEDDING_RESPONSE_BYTES:
                        raise KnowledgeProcessingError(KnowledgeFailure.SIZE_LIMIT)
        data = json.loads(output)
        if provider.kind == ProviderKind.GEMINI:
            raw, tokens = [item["values"] for item in data["embeddings"]], None
        elif provider.kind == ProviderKind.OLLAMA:
            raw, tokens = data.get("embeddings"), data.get("prompt_eval_count")
        else:
            records = data.get("data")
            if not isinstance(records, list) or sorted(item.get("index", -1) for item in records) != list(range(len(texts))):
                raise KnowledgeProcessingError(KnowledgeFailure.INVALID_EMBEDDING)
            raw = [item.get("embedding") for item in sorted(records, key=lambda item: item["index"])]
            tokens = data.get("usage", {}).get("prompt_tokens")
        return _embedding_result(model, texts, dimensions, raw, tokens)
    except (httpx.TimeoutException, TimeoutError):
        raise KnowledgeProcessingError(KnowledgeFailure.TIMEOUT) from None
    except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError) as exc:
        if isinstance(exc, KnowledgeProcessingError):
            raise
        raise KnowledgeProcessingError(KnowledgeFailure.INVALID_EMBEDDING) from None
    finally:
        if owned:
            await client.aclose()
