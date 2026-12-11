"""LLM 调用封装（OpenAI 兼容协议，支持多模态与 function calling）。

零第三方依赖，直接用标准库 urllib 调用 /chat/completions。
通过环境变量配置，兼容 OpenAI / DeepSeek / 通义 / GLM 等 OpenAI 兼容接口：

    LLM_BASE_URL  接口地址，默认 https://api.openai.com/v1
    LLM_API_KEY   必填
    LLM_MODEL     模型名，默认 gpt-4o-mini（诊断需多模态，请选支持视觉的模型）
    LLM_TIMEOUT   超时秒数，默认 60

未配置 LLM_API_KEY 时，AI 相关接口返回 503，提示先配置。
"""

import json
import os
import urllib.error
import urllib.request

BASE_URL = os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/")
API_KEY = os.environ.get("LLM_API_KEY", "")
MODEL = os.environ.get("LLM_MODEL", "gpt-4o-mini")
TIMEOUT = float(os.environ.get("LLM_TIMEOUT", "60") or "60")


class LLMNotConfigured(RuntimeError):
    """未配置 LLM 环境变量。"""


def image_url(b64_jpeg: str) -> dict:
    """构造多模态消息里的 image_url 内容块（base64，不含 data: 前缀）。"""
    return {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64_jpeg}"}}


class LLMClient:
    """OpenAI 兼容 LLM 客户端。可实例化多个（多模型路由/降级）。"""

    def __init__(self, base_url: str, api_key: str, model: str, timeout: float = 60):
        self.base_url = (base_url or "").rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout

    def is_configured(self) -> bool:
        return bool(self.api_key and self.model)

    def _request(self, payload: dict) -> dict:
        if not self.is_configured():
            raise LLMNotConfigured(
                "未配置 LLM：请设置环境变量 LLM_API_KEY（及可选 LLM_BASE_URL / LLM_MODEL）"
            )
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=body,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "ignore")
            raise RuntimeError(f"LLM 调用失败 HTTP {exc.code}: {detail[:300]}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"LLM 网络错误: {exc.reason}") from exc
        except TimeoutError as exc:
            raise RuntimeError(f"LLM 调用超时（{self.timeout}s）") from exc

    def chat(self, messages, temperature=0.2, max_tokens=2048):
        """调用一次 chat completion，返回模型文本输出。"""
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        data = self._request(payload)
        try:
            return data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise RuntimeError(
                f"LLM 返回格式异常: {json.dumps(data, ensure_ascii=False)[:300]}"
            ) from exc

    def chat_with_tools(self, messages, tools, temperature=0.2, max_tokens=2048):
        """带 function calling 的调用，返回完整 message dict（含 content 与 tool_calls）。

        供自主执行/自愈 Agent 使用：模型决定调用哪些「动作工具」。
        """
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "tools": tools,
        }
        data = self._request(payload)
        try:
            return data["choices"][0]["message"]
        except (KeyError, IndexError, TypeError) as exc:
            raise RuntimeError(
                f"LLM 返回格式异常: {json.dumps(data, ensure_ascii=False)[:300]}"
            ) from exc

    def stream(self, messages, temperature=0.2, max_tokens=2048):
        """流式输出（预留，阶段 E 实现前端逐步展示）。当前降级为非流式。"""
        return self.chat(messages, temperature=temperature, max_tokens=max_tokens)


# 模块级默认客户端（向后兼容：llm.chat / llm.is_configured 等）
_client = LLMClient(BASE_URL, API_KEY, MODEL, TIMEOUT)


def is_configured() -> bool:
    return _client.is_configured()


def chat(messages, temperature=0.2, max_tokens=2048):
    return _client.chat(messages, temperature=temperature, max_tokens=max_tokens)


def chat_with_tools(messages, tools, temperature=0.2, max_tokens=2048):
    return _client.chat_with_tools(messages, tools, temperature=temperature, max_tokens=max_tokens)
