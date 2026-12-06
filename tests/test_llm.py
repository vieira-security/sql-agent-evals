"""Contrato do LLM: dublê scriptado e cliente Ollama, sem rede."""

import urllib.request

import pytest

from sql_agent.llm import (
    DEFAULT_OLLAMA_HOST,
    DEFAULT_OLLAMA_MODEL,
    FinalResponse,
    LLMClient,
    LLMError,
    Message,
    OllamaClient,
    OllamaSettings,
    ScriptedLLM,
    ToolCall,
    ToolCallResponse,
    ToolSpec,
    build_ollama_payload,
    parse_ollama_response,
)

SPEC = ToolSpec(name="run_sql", description="roda SQL", parameters={"type": "object"})
HISTORY = [Message.system("Você é um analista."), Message.user("Quantos pedidos?")]


# --- dublê scriptado -------------------------------------------------------------------


def test_scripted_segue_o_roteiro_e_termina_com_texto() -> None:
    llm = ScriptedLLM([ToolCall(name="run_sql", arguments={"sql": "SELECT 1"}), "Pronto."])
    first = llm.complete(HISTORY, [SPEC])
    assert isinstance(first, ToolCallResponse)
    assert first.call.name == "run_sql"
    assert first.call.arguments == {"sql": "SELECT 1"}
    assert first.call.id == "call_1"
    second = llm.complete([*HISTORY, Message.assistant_tool_call(first.call)], [SPEC])
    assert second == FinalResponse(content="Pronto.")
    assert llm.finished
    assert len(llm.requests) == 2
    assert llm.requests[1][0][-1].tool_call == first.call


def test_scripted_esgotado_levanta_erro() -> None:
    llm = ScriptedLLM(["só isso"])
    llm.complete(HISTORY, [])
    with pytest.raises(LLMError, match="esgotado"):
        llm.complete(HISTORY, [])


def test_scripted_recusa_tool_nao_oferecida() -> None:
    llm = ScriptedLLM([ToolCall(name="plot_chart")])
    with pytest.raises(LLMError, match="plot_chart"):
        llm.complete(HISTORY, [SPEC])


def test_scripted_passo_funcao_le_o_historico() -> None:
    llm = ScriptedLLM([lambda messages: f"Você perguntou: {messages[-1].content}"])
    assert llm.complete(HISTORY, []) == FinalResponse(content="Você perguntou: Quantos pedidos?")


def test_implementacoes_seguem_o_protocol() -> None:
    assert isinstance(ScriptedLLM([]), LLMClient)
    assert isinstance(OllamaClient(OllamaSettings()), LLMClient)


# --- Ollama, sem abrir socket ----------------------------------------------------------


def test_settings_padrao_e_por_env() -> None:
    padrao = OllamaSettings.from_env({})
    assert padrao.host == DEFAULT_OLLAMA_HOST
    assert padrao.model == DEFAULT_OLLAMA_MODEL
    custom = OllamaSettings.from_env(
        {
            "OLLAMA_HOST": "http://ollama.local:11434/",
            "OLLAMA_MODEL": "llama3.1:8b",
            "OLLAMA_TIMEOUT_SECONDS": "30",
        }
    )
    assert custom == OllamaSettings(
        host="http://ollama.local:11434", model="llama3.1:8b", timeout_seconds=30.0
    )


def test_criar_cliente_nao_chama_a_rede(monkeypatch: pytest.MonkeyPatch) -> None:
    def proibido(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("urlopen não deveria ser chamado")

    monkeypatch.setattr(urllib.request, "urlopen", proibido)
    client = OllamaClient.from_env({"OLLAMA_MODEL": "qwen2.5:7b"})
    assert client.settings.model == "qwen2.5:7b"


def test_payload_do_ollama() -> None:
    call = ToolCall(id="call_1", name="run_sql", arguments={"sql": "SELECT 1"})
    messages = [*HISTORY, Message.assistant_tool_call(call), Message.tool_result(call, '{"ok":1}')]
    payload = build_ollama_payload("qwen2.5:7b", messages, [SPEC])
    assert payload["model"] == "qwen2.5:7b"
    assert payload["stream"] is False
    assert payload["options"] == {"temperature": 0}
    assert payload["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "run_sql",
                "description": "roda SQL",
                "parameters": {"type": "object"},
            },
        }
    ]
    assert payload["messages"][0] == {"role": "system", "content": "Você é um analista."}
    assert payload["messages"][2]["tool_calls"] == [
        {"function": {"name": "run_sql", "arguments": {"sql": "SELECT 1"}}}
    ]
    assert payload["messages"][3] == {"role": "tool", "content": '{"ok":1}', "tool_name": "run_sql"}


@pytest.mark.parametrize("arguments", [{"sql": "SELECT 1"}, '{"sql": "SELECT 1"}'])
def test_parse_tool_call_do_ollama(arguments: object) -> None:
    data = {
        "message": {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"function": {"name": "run_sql", "arguments": arguments}}],
        }
    }
    response = parse_ollama_response(data, call_number=3)
    assert response == ToolCallResponse(
        call=ToolCall(id="call_3", name="run_sql", arguments={"sql": "SELECT 1"})
    )


def test_parse_resposta_final_do_ollama() -> None:
    data = {"message": {"role": "assistant", "content": "Foram 200 pedidos."}}
    assert parse_ollama_response(data) == FinalResponse(content="Foram 200 pedidos.")


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"message": {"tool_calls": [{"function": {"arguments": {}}}]}},
        {"message": {"tool_calls": [{"function": {"name": "x", "arguments": "{nao json"}}]}},
    ],
)
def test_parse_resposta_malformada(data: dict) -> None:
    with pytest.raises(LLMError):
        parse_ollama_response(data)
