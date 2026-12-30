"""Chat client for any OpenAI-compatible server (Ollama, vLLM, OpenAI, ...)."""
import json

import httpx

from app.config import Settings


class LLMError(RuntimeError):
    pass


class LLMClient:
    def __init__(self, s: Settings, http: httpx.AsyncClient | None = None):
        self.s = s
        self.http = http or httpx.AsyncClient(timeout=s.llm_timeout_s)

    async def complete_json(self, system: str, user: str, schema: dict) -> dict:
        body = {
            "model": self.s.llm_model,
            "temperature": 0,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "response_format": {"type": "json_schema", "json_schema": {
                "name": "answer", "strict": True, "schema": schema}},
        }
        try:
            r = await self.http.post(f"{self.s.llm_base_url}/chat/completions", json=body,
                                     headers={"Authorization": f"Bearer {self.s.llm_api_key}"})
            r.raise_for_status()
            return json.loads(r.json()["choices"][0]["message"]["content"])
        except httpx.HTTPStatusError as e:
            raise LLMError(f"LLM returned {e.response.status_code}: {e.response.text[:200]}") from e
        except httpx.HTTPError as e:
            raise LLMError(f"LLM unreachable at {self.s.llm_base_url}: {e!r}") from e
        except (KeyError, IndexError, TypeError, ValueError) as e:
            raise LLMError("LLM did not return valid JSON") from e
