"""Contrato plugável do LLM (``Protocol``) e duas implementações: Ollama e um dublê scriptado.

O agente (PR 4) só conhece ``LLMClient``: uma rodada recebe as mensagens (sistema +
histórico) e as tools disponíveis, e devolve **ou** uma chamada de tool (``ToolCallResponse``)
**ou** a resposta final em texto (``FinalResponse``). Depois que a tool roda, o chamador
acrescenta ao histórico a chamada (``Message.assistant_tool_call``) e o resultado
(``Message.tool_result``) e pede a próxima rodada.

Trocar de provedor é escrever outra classe com o mesmo método ``complete``: nada nas tools
nem no agente muda. Por isso o contrato é um ``Protocol`` (tipagem estrutural) e não uma
classe base: o dublê dos testes e o cliente real não herdam de nada em comum.

- ``ScriptedLLM``: determinístico, sem rede, para pytest e CI.
- ``OllamaClient``: fala com um Ollama local via HTTP (só biblioteca padrão). Configuração
  só por variáveis de ambiente (``OLLAMA_HOST``, ``OLLAMA_MODEL``, ``OLLAMA_TIMEOUT_SECONDS``).
  Nunca é instanciado nem chamado no pytest padrão.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

# --- tipos do contrato -----------------------------------------------------------------


class ToolSpec(BaseModel):
    """Descrição de uma tool para o LLM: nome, descrição e JSON Schema dos argumentos."""

    model_config = ConfigDict(frozen=True)

    name: str
    description: str
    parameters: dict[str, Any]


class ToolCall(BaseModel):
    """Pedido do modelo para rodar uma tool. ``id`` liga a chamada ao resultado."""

    model_config = ConfigDict(frozen=True)

    id: str = ""
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class Message(BaseModel):
    """Uma mensagem do histórico.

    - ``system``/``user``: só ``content``;
    - ``assistant``: ``content`` e, numa rodada de tool calling, ``tool_call``;
    - ``tool``: resultado de uma tool, com ``tool_call_id`` e ``name`` da chamada.
    """

    model_config = ConfigDict(frozen=True)

    role: Literal["system", "user", "assistant", "tool"]
    content: str = ""
    tool_call: ToolCall | None = None
    tool_call_id: str | None = None
    name: str | None = None

    @classmethod
    def system(cls, content: str) -> Message:
        return cls(role="system", content=content)

    @classmethod
    def user(cls, content: str) -> Message:
        return cls(role="user", content=content)

    @classmethod
    def assistant(cls, content: str) -> Message:
        return cls(role="assistant", content=content)

    @classmethod
    def assistant_tool_call(cls, call: ToolCall) -> Message:
        return cls(role="assistant", tool_call=call)

    @classmethod
    def tool_result(cls, call: ToolCall, content: str) -> Message:
        return cls(role="tool", content=content, tool_call_id=call.id, name=call.name)


class ToolCallResponse(BaseModel):
    """Saída de uma rodada: o modelo quer rodar uma tool."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["tool_call"] = "tool_call"
    call: ToolCall


class FinalResponse(BaseModel):
    """Saída de uma rodada: o modelo terminou e respondeu em texto."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["final"] = "final"
    content: str


LLMResponse = ToolCallResponse | FinalResponse


@runtime_checkable
class LLMClient(Protocol):
    """Contrato de qualquer provedor de LLM com tool calling (uma rodada por chamada)."""

    def complete(self, messages: Sequence[Message], tools: Sequence[ToolSpec]) -> LLMResponse:
        """Recebe o histórico e as tools disponíveis; devolve uma tool call ou a resposta."""
        ...


class LLMError(Exception):
    """Falha do provedor de LLM (rede, resposta malformada, roteiro esgotado...)."""


# --- dublê scriptado -------------------------------------------------------------------

# Um passo do roteiro: uma tool call fixa, uma resposta final fixa, ou uma função que olha o
# histórico (ex.: o resultado da tool anterior) e decide, de forma determinística.
ScriptStep = ToolCall | str | Callable[[Sequence[Message]], "ToolCall | str"]


class ScriptedLLM:
    """LLM falso para testes: devolve, em ordem, os passos de um roteiro prefixado.

    Cada passo é uma ``ToolCall`` (vira ``ToolCallResponse``), um ``str`` (vira
    ``FinalResponse``) ou uma função ``(mensagens) -> ToolCall | str``, útil para usar números
    devolvidos por uma tool anterior. Não fala com a rede. Guarda em ``requests`` o que
    recebeu em cada rodada, para os testes conferirem o histórico.
    """

    def __init__(self, steps: Sequence[ScriptStep]) -> None:
        self._steps = list(steps)
        self._position = 0
        self.requests: list[tuple[list[Message], list[ToolSpec]]] = []

    @property
    def finished(self) -> bool:
        return self._position >= len(self._steps)

    def complete(self, messages: Sequence[Message], tools: Sequence[ToolSpec]) -> LLMResponse:
        self.requests.append((list(messages), list(tools)))
        if self.finished:
            raise LLMError("Roteiro do LLM falso esgotado: não há mais passos.")
        step = self._steps[self._position]
        self._position += 1
        if callable(step) and not isinstance(step, ToolCall):
            step = step(messages)
        if isinstance(step, str):
            return FinalResponse(content=step)
        offered = {t.name for t in tools}
        if step.name not in offered:
            raise LLMError(f"Roteiro pediu a tool {step.name!r}, que não foi oferecida.")
        if not step.id:
            step = step.model_copy(update={"id": f"call_{self._position}"})
        return ToolCallResponse(call=step)


# --- Ollama ----------------------------------------------------------------------------

DEFAULT_OLLAMA_HOST = "http://127.0.0.1:11434"
DEFAULT_OLLAMA_MODEL = "qwen2.5:7b"
DEFAULT_OLLAMA_TIMEOUT_SECONDS = 120.0


class OllamaSettings(BaseModel):
    """Configuração do Ollama, lida só de variáveis de ambiente."""

    model_config = ConfigDict(frozen=True)

    host: str = DEFAULT_OLLAMA_HOST
    model: str = DEFAULT_OLLAMA_MODEL
    timeout_seconds: float = DEFAULT_OLLAMA_TIMEOUT_SECONDS

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> OllamaSettings:
        env = os.environ if env is None else env
        timeout = env.get("OLLAMA_TIMEOUT_SECONDS") or str(DEFAULT_OLLAMA_TIMEOUT_SECONDS)
        return cls(
            host=(env.get("OLLAMA_HOST") or DEFAULT_OLLAMA_HOST).rstrip("/"),
            model=env.get("OLLAMA_MODEL") or DEFAULT_OLLAMA_MODEL,
            timeout_seconds=float(timeout),
        )


def _to_ollama_message(message: Message) -> dict[str, Any]:
    if message.role == "assistant" and message.tool_call is not None:
        call = message.tool_call
        function = {"name": call.name, "arguments": call.arguments}
        return {
            "role": "assistant",
            "content": message.content,
            "tool_calls": [{"function": function}],
        }
    if message.role == "tool":
        return {"role": "tool", "content": message.content, "tool_name": message.name}
    return {"role": message.role, "content": message.content}


def build_ollama_payload(
    model: str, messages: Sequence[Message], tools: Sequence[ToolSpec]
) -> dict[str, Any]:
    """Corpo do ``POST /api/chat`` do Ollama (sem streaming, temperatura 0)."""
    return {
        "model": model,
        "messages": [_to_ollama_message(m) for m in messages],
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": t.description,
                    "parameters": t.parameters,
                },
            }
            for t in tools
        ],
        "stream": False,
        "options": {"temperature": 0},
    }


def parse_ollama_response(data: Mapping[str, Any], *, call_number: int = 1) -> LLMResponse:
    """Converte a resposta do ``/api/chat`` em ``ToolCallResponse`` ou ``FinalResponse``.

    O contrato é uma tool por rodada: se o modelo pedir várias, só a primeira é usada.
    O Ollama não dá id às chamadas; o id é gerado aqui (``call_<n>``).
    """
    message = data.get("message")
    if not isinstance(message, Mapping):
        raise LLMError("Resposta do Ollama sem o campo 'message'.")
    tool_calls = message.get("tool_calls") or []
    if tool_calls:
        function = tool_calls[0].get("function") or {}
        name = function.get("name")
        arguments = function.get("arguments") or {}
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments)
            except json.JSONDecodeError as exc:
                raise LLMError("Argumentos da tool call do Ollama não são JSON válido.") from exc
        if not isinstance(name, str) or not name or not isinstance(arguments, dict):
            raise LLMError("Tool call do Ollama malformada.")
        return ToolCallResponse(
            call=ToolCall(id=f"call_{call_number}", name=name, arguments=arguments)
        )
    return FinalResponse(content=str(message.get("content") or ""))


class OllamaClient:
    """Cliente do Ollama local (``POST /api/chat``), só com a biblioteca padrão.

    Não abre conexão ao ser criado: a rede só é usada em ``complete``.
    """

    def __init__(self, settings: OllamaSettings | None = None) -> None:
        self.settings = settings or OllamaSettings.from_env()
        self._calls = 0

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> OllamaClient:
        return cls(OllamaSettings.from_env(env))

    def check_available(self, timeout_seconds: float = 5.0) -> None:
        """Confere se o Ollama responde e tem o modelo baixado (``GET /api/tags``).

        Levanta ``LLMError`` com mensagem em pt-BR; útil antes de uma rodada longa (evals).
        """
        url = f"{self.settings.host}/api/tags"
        try:
            with urllib.request.urlopen(url, timeout=timeout_seconds) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise LLMError(
                f"Não foi possível falar com o Ollama em {self.settings.host}: {exc}. "
                "Ele está rodando? Inicie com: ollama serve"
            ) from exc
        except json.JSONDecodeError as exc:
            raise LLMError("O Ollama devolveu uma resposta que não é JSON.") from exc
        model = self.settings.model
        names = {m.get("name") for m in data.get("models") or [] if isinstance(m, Mapping)}
        if model not in names and f"{model}:latest" not in names:
            raise LLMError(
                f"O modelo {model} não está baixado no Ollama. Baixe com: ollama pull {model}"
            )

    def complete(self, messages: Sequence[Message], tools: Sequence[ToolSpec]) -> LLMResponse:
        payload = build_ollama_payload(self.settings.model, messages, tools)
        request = urllib.request.Request(
            f"{self.settings.host}/api/chat",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.settings.timeout_seconds) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise LLMError(
                f"Não foi possível falar com o Ollama em {self.settings.host}: {exc}"
            ) from exc
        except json.JSONDecodeError as exc:
            raise LLMError("O Ollama devolveu uma resposta que não é JSON.") from exc
        self._calls += 1
        return parse_ollama_response(data, call_number=self._calls)
