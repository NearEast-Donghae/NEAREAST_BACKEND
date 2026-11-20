import json

import httpx
from pydantic import ValidationError


class AiFailure(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def strictSchema(model):
    schema = model.model_json_schema()

    def visit(node):
        if isinstance(node, dict):
            node.pop("default", None)
            if node.get("type") == "object":
                node["additionalProperties"] = False
                node["required"] = list(node.get("properties", {}))
            for value in node.values():
                visit(value)
        elif isinstance(node, list):
            for item in node:
                visit(item)

    visit(schema)
    return schema


class OpenAiClient:
    def __init__(self, settings):
        self.settings = settings
        # Tokens of the most recent call, for batch jobs that report what they spent.
        self.lastUsage = {"inputTokens": 0, "outputTokens": 0}

    def generate(
        self,
        responseModel,
        instructions,
        context,
        imageUrl=None,
        imageDetail="high",
        temperature=None,
    ):
        key = self.settings.openaiApiKey.get_secret_value()
        if not key:
            raise AiFailure("openai_key_missing")
        content = [
            {"type": "input_text", "text": json.dumps(context, ensure_ascii=False, default=str)}
        ]
        if imageUrl:
            content.append({"type": "input_image", "image_url": imageUrl, "detail": imageDetail})
        try:
            response = httpx.post(
                "https://api.openai.com/v1/responses",
                headers={"Authorization": "Bearer " + key},
                json={
                    "model": self.settings.aiModel,
                    "store": False,
                    "instructions": instructions,
                    "input": [{"role": "user", "content": content}],
                    "max_output_tokens": 5000,
                    # Sent only when asked for: some models accept no temperature at all.
                    **({} if temperature is None else {"temperature": temperature}),
                    "text": {
                        "format": {
                            "type": "json_schema",
                            "name": responseModel.__name__,
                            "strict": True,
                            "schema": strictSchema(responseModel),
                        }
                    },
                },
                timeout=self.settings.aiTimeoutSeconds,
            )
            if response.status_code == 429:
                raise AiFailure("openai_quota_or_rate_limit")
            if response.status_code >= 400:
                raise AiFailure(f"openai_http_{response.status_code}")
            payload = response.json()
            usage = payload.get("usage") or {}
            self.lastUsage = {
                "inputTokens": int(usage.get("input_tokens") or 0),
                "outputTokens": int(usage.get("output_tokens") or 0),
            }
            if payload.get("status") != "completed":
                reason = (payload.get("incomplete_details") or {}).get("reason")
                if reason in {"max_output_tokens", "content_filter"}:
                    raise AiFailure("openai_" + reason)
                raise AiFailure("openai_incomplete_response")
            outputs = [
                part for item in payload.get("output", []) for part in item.get("content", [])
            ]
            if any(part.get("type") == "refusal" for part in outputs):
                raise AiFailure("openai_refusal")
            text = "".join(
                part.get("text", "") for part in outputs if part.get("type") == "output_text"
            )
            return responseModel.model_validate_json(text)
        except httpx.TimeoutException:
            raise AiFailure("openai_timeout") from None
        except ValidationError:
            raise AiFailure("openai_schema_validation_failed") from None
        except (httpx.HTTPError, ValueError):
            raise AiFailure("openai_response_or_connection_error") from None

    def converse(self, instructions, transcript, tools, replyModel, timeoutSeconds=None, model=None):
        """One model step of a tool-using conversation.

        The transcript is provider-neutral: user and assistant texts, assistant tool calls and
        tool results. The model answers either with tool calls or with a final replyModel.
        """
        key = self.settings.openaiApiKey.get_secret_value()
        if not key:
            raise AiFailure("openai_key_missing")
        items = []
        for entry in transcript:
            if entry["role"] == "tool":
                items.append(
                    {
                        "type": "function_call_output",
                        "call_id": entry["toolCallId"],
                        "output": entry["content"],
                    }
                )
            elif entry.get("toolCalls"):
                items.extend(
                    {
                        "type": "function_call",
                        "call_id": call["id"],
                        "name": call["name"],
                        "arguments": json.dumps(call["arguments"], ensure_ascii=False),
                    }
                    for call in entry["toolCalls"]
                )
            else:
                kind = "output_text" if entry["role"] == "assistant" else "input_text"
                items.append(
                    {"role": entry["role"], "content": [{"type": kind, "text": entry["content"]}]}
                )
        try:
            response = httpx.post(
                "https://api.openai.com/v1/responses",
                headers={"Authorization": "Bearer " + key},
                json={
                    "model": model or self.settings.aiModel,
                    "store": False,
                    "instructions": instructions,
                    "input": items,
                    "tools": [
                        {
                            "type": "function",
                            "name": tool["name"],
                            "description": tool["description"],
                            "parameters": tool["parameters"],
                            "strict": True,
                        }
                        for tool in tools
                    ],
                    "parallel_tool_calls": True,
                    "max_output_tokens": 1500,
                    "text": {
                        "format": {
                            "type": "json_schema",
                            "name": replyModel.__name__,
                            "strict": True,
                            "schema": strictSchema(replyModel),
                        }
                    },
                },
                timeout=timeoutSeconds or self.settings.aiTimeoutSeconds,
            )
            if response.status_code == 429:
                raise AiFailure("openai_quota_or_rate_limit")
            if response.status_code >= 400:
                raise AiFailure(f"openai_http_{response.status_code}")
            payload = response.json()
            if payload.get("status") != "completed":
                reason = (payload.get("incomplete_details") or {}).get("reason")
                if reason in {"max_output_tokens", "content_filter"}:
                    raise AiFailure("openai_" + reason)
                raise AiFailure("openai_incomplete_response")
            toolCalls, texts = [], []
            for item in payload.get("output", []):
                if item.get("type") == "function_call":
                    arguments = json.loads(item.get("arguments") or "{}")
                    if not isinstance(arguments, dict):
                        raise AiFailure("openai_schema_validation_failed")
                    toolCalls.append(
                        {"id": item["call_id"], "name": item["name"], "arguments": arguments}
                    )
                for part in item.get("content") or []:
                    if part.get("type") == "refusal":
                        raise AiFailure("openai_refusal")
                    if part.get("type") == "output_text":
                        texts.append(part.get("text", ""))
            usage = payload.get("usage") or {}
            reply = None
            if not toolCalls:
                reply = replyModel.model_validate_json("".join(texts))
            return {
                "toolCalls": toolCalls,
                "reply": reply,
                "usage": {
                    "inputTokens": int(usage.get("input_tokens") or 0),
                    "outputTokens": int(usage.get("output_tokens") or 0),
                },
            }
        except httpx.TimeoutException:
            raise AiFailure("openai_timeout") from None
        except ValidationError:
            raise AiFailure("openai_schema_validation_failed") from None
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            raise AiFailure("openai_response_or_connection_error") from None

    def embed(self, texts, model, dimensions, timeoutSeconds=None):
        """Embedding vectors for the given texts, in order, with the tokens it cost."""
        key = self.settings.openaiApiKey.get_secret_value()
        if not key:
            raise AiFailure("openai_key_missing")
        try:
            response = httpx.post(
                "https://api.openai.com/v1/embeddings",
                headers={"Authorization": "Bearer " + key},
                json={
                    "model": model,
                    "input": texts,
                    "dimensions": dimensions,
                    "encoding_format": "float",
                },
                timeout=timeoutSeconds or self.settings.aiTimeoutSeconds,
            )
            if response.status_code == 429:
                raise AiFailure("openai_quota_or_rate_limit")
            if response.status_code >= 400:
                raise AiFailure(f"openai_http_{response.status_code}")
            payload = response.json()
            rows = sorted(payload["data"], key=lambda row: row["index"])
            vectors = [[float(value) for value in row["embedding"]] for row in rows]
            if len(vectors) != len(texts) or any(len(vector) != dimensions for vector in vectors):
                raise AiFailure("openai_embedding_shape_mismatch")
            return {
                "vectors": vectors,
                "tokens": int((payload.get("usage") or {}).get("total_tokens") or 0),
            }
        except httpx.TimeoutException:
            raise AiFailure("openai_timeout") from None
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            raise AiFailure("openai_response_or_connection_error") from None
