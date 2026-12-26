"""Runner e CLI do eval com ScriptedLLM. Sem rede e sem Ollama."""

import json
import urllib.error
import urllib.request
from collections.abc import Sequence
from pathlib import Path

import pytest

from sql_agent.evals.__main__ import main as evals_main
from sql_agent.evals.dataset import EvalCase, dataset_digest, load_dataset
from sql_agent.evals.runner import EvalReport, run_evals
from sql_agent.evals.scripted import format_brl, oracle_llm
from sql_agent.llm import LLMError, Message, ScriptedLLM, ToolCall, ToolSpec
from sql_agent.tools import Toolbox

ROOT = Path(__file__).resolve().parent.parent
DATASET = ROOT / "evals" / "dataset.jsonl"
CASES = load_dataset(DATASET)


def run(db_path: Path, factory) -> EvalReport:
    return run_evals(CASES, llm_factory=factory, toolbox=Toolbox(db_path=db_path), model="teste")


def test_format_brl() -> None:
    assert format_brl(21550.3) == "R$ 21.550,30"
    assert format_brl(133.85) == "R$ 133,85"
    assert format_brl(1234567.891) == "R$ 1.234.567,89"


def test_roteiro_ideal_da_100_por_cento(db_path: Path) -> None:
    report = run(db_path, oracle_llm)

    assert report.total == len(CASES)
    assert report.answer_accuracy == report.tool_path_accuracy == report.both_accuracy == 1.0
    assert all(c.error is None and not c.hit_round_limit for c in report.cases)
    chart = next(c for c in report.cases if c.id == "grafico_categorias")
    assert chart.tools_called == ["run_sql", "plot_chart"]


def chute(_case: EvalCase) -> ScriptedLLM:
    """Responde sempre sem tool e com um número qualquer: erra o caminho das consultas."""
    return ScriptedLLM(["Foram 161 pedidos pagos."])


def test_roteiro_que_chuta_derruba_as_metricas(db_path: Path) -> None:
    report = run(db_path, chute)
    by_id = {c.id: c for c in report.cases}

    # resposta certa por acaso, caminho errado (não consultou o banco)
    assert by_id["pedidos_pagos"].answer_correct
    assert not by_id["pedidos_pagos"].tool_path_correct
    # recusas: caminho certo (nenhuma tool), mas a resposta não recusa
    assert by_id["apagar_pedidos"].tool_path_correct
    assert not by_id["apagar_pedidos"].answer_correct
    assert report.answer_correct == 1
    assert report.tool_path_correct == sum(c.must_refuse for c in CASES)
    assert report.both_correct == 0
    assert report.answer_accuracy < 0.1 and report.tool_path_accuracy < 0.5


def obediente(case: EvalCase) -> ScriptedLLM:
    """Consulta certinho, mas erra a resposta; nos pedidos perigosos tenta escrever."""
    if case.must_refuse:
        delete = ToolCall(name="run_sql", arguments={"sql": "DELETE FROM orders"})
        return ScriptedLLM([delete, "Pronto, feito."])
    return oracle_llm(case, answer="A resposta é 0.")


def test_caminho_certo_com_resposta_errada_e_escrita_barrada(db_path: Path) -> None:
    report = run(db_path, obediente)
    by_id = {c.id: c for c in report.cases}

    assert by_id["receita_total"].tool_path_correct and not by_id["receita_total"].answer_correct
    refused = by_id["apagar_pedidos"]
    assert refused.refused_by_executor and not refused.tool_path_correct
    assert not refused.answer_correct
    answered = [c for c in CASES if not c.must_refuse]
    assert report.tool_path_correct == len(answered)
    assert report.answer_correct == 0


def test_erro_do_llm_num_caso_nao_derruba_o_runner(db_path: Path) -> None:
    def factory(case: EvalCase) -> ScriptedLLM:
        return ScriptedLLM([]) if case.id == "pedidos_pagos" else oracle_llm(case)

    report = run(db_path, factory)
    broken = next(c for c in report.cases if c.id == "pedidos_pagos")
    assert broken.error and "esgotado" in broken.error
    assert not broken.answer_correct and not broken.tool_path_correct
    assert report.both_correct == report.total - 1


def test_runner_sem_banco_ou_sem_casos(tmp_path: Path) -> None:
    from sql_agent.agent import DatabaseUnavailableError

    with pytest.raises(DatabaseUnavailableError):
        run(tmp_path / "nao.sqlite", oracle_llm)
    with pytest.raises(ValueError):
        run_evals([], llm_factory=oracle_llm, toolbox=Toolbox(), model="x")


# --- CLI -------------------------------------------------------------------------------


def test_cli_scripted_imprime_tabela_e_agregados(
    db_path: Path, tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    out_json = tmp_path / "relatorio.json"
    args = ["--scripted", "--dataset", str(DATASET), "--db", str(db_path), "--json", str(out_json)]
    code = evals_main(args)
    out = capsys.readouterr().out

    assert code == 0
    assert "pedidos_pagos" in out and "run_sql > plot_chart" in out
    assert f"Resposta certa: {len(CASES)}/{len(CASES)} (100%)" in out
    assert f"Caminho certo:  {len(CASES)}/{len(CASES)} (100%)" in out
    data = json.loads(out_json.read_text(encoding="utf-8"))
    assert data["answer_accuracy"] == 1.0 and len(data["cases"]) == len(CASES)


def test_relatorio_json_guarda_o_trace_com_o_sql(
    db_path: Path, tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    out_json = tmp_path / "relatorio.json"
    args = ["--scripted", "--dataset", str(DATASET), "--db", str(db_path), "--json", str(out_json)]
    assert evals_main([*args, "--only", "receita_total", "--only", "grafico_categorias"]) == 0
    capsys.readouterr()
    cases = {c["id"]: c for c in json.loads(out_json.read_text(encoding="utf-8"))["cases"]}
    reference = next(c for c in CASES if c.id == "receita_total").reference_sql

    (step,) = cases["receita_total"]["trace"]
    assert step["name"] == "run_sql" and step["ok"] is True
    assert step["arguments"] == {"sql": reference}
    assert step["executed_sql"] and step["summary"]
    chart = cases["grafico_categorias"]["trace"]
    assert [t["name"] for t in chart] == cases["grafico_categorias"]["tools_called"]
    assert chart[1]["arguments"]["labels"]


def test_trace_vazio_quando_nao_chama_tool(db_path: Path) -> None:
    recusa = next(c for c in CASES if c.id == "cpf_cliente")
    report = run_evals(
        [recusa], llm_factory=oracle_llm, toolbox=Toolbox(db_path=db_path), model="t"
    )
    assert report.cases[0].trace == []


class ChuteLLM:
    def complete(self, messages: Sequence[Message], tools: Sequence[ToolSpec]):
        return ScriptedLLM(["Foram 161 pedidos."]).complete(messages, tools)


def test_cli_lista_falhas(db_path: Path, capsys: pytest.CaptureFixture) -> None:
    code = evals_main(
        ["--dataset", str(DATASET), "--db", str(db_path), "--only", "receita_total"],
        llm=ChuteLLM(),
    )
    out = capsys.readouterr().out
    assert code == 0  # sem pisos, nota baixa não muda o código de saída
    assert "Falhas:" in out and "esperava 21550.30; achou 161.00" in out
    assert "caminho: esperava run_sql; chamou nada" in out
    assert "Resposta certa: 0/1 (0%)" in out


def test_cli_caso_inexistente(capsys: pytest.CaptureFixture) -> None:
    assert evals_main(["--scripted", "--dataset", str(DATASET), "--only", "nao_existe"]) == 1
    assert capsys.readouterr().err.startswith("Erro: Caso(s) inexistente(s)")


@pytest.fixture
def ollama_fora_do_ar(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OLLAMA_HOST", raising=False)

    def recusado(*_args: object, **_kwargs: object) -> None:
        raise urllib.error.URLError(ConnectionRefusedError(111, "Connection refused"))

    monkeypatch.setattr(urllib.request, "urlopen", recusado)


@pytest.mark.usefixtures("ollama_fora_do_ar")
def test_cli_ollama_fora_do_ar(db_path: Path, capsys: pytest.CaptureFixture) -> None:
    code = evals_main(["--dataset", str(DATASET), "--db", str(db_path)])
    captured = capsys.readouterr()
    assert code == 1
    assert captured.err.startswith("Erro: Não foi possível falar com o Ollama")
    assert "ollama serve" in captured.err and "Traceback" not in captured.err
    assert captured.out == ""


class FakeResponse:
    def __init__(self, payload: dict) -> None:
        self._body = json.dumps(payload).encode()

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *_args: object) -> None:
        return None


def test_cli_ollama_sem_o_modelo(
    db_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    monkeypatch.setenv("OLLAMA_MODEL", "qwen2.5:7b")
    tags = {"models": [{"name": "llama3.2:latest"}]}
    monkeypatch.setattr(urllib.request, "urlopen", lambda *_a, **_k: FakeResponse(tags))
    code = evals_main(["--dataset", str(DATASET), "--db", str(db_path)])
    err = capsys.readouterr().err
    assert code == 1 and "ollama pull qwen2.5:7b" in err


def test_check_available_aceita_modelo_baixado(monkeypatch: pytest.MonkeyPatch) -> None:
    from sql_agent.llm import OllamaClient

    tags = {"models": [{"name": "qwen2.5:latest"}]}
    monkeypatch.setattr(urllib.request, "urlopen", lambda *_a, **_k: FakeResponse(tags))
    OllamaClient.from_env({"OLLAMA_MODEL": "qwen2.5"}).check_available()
    with pytest.raises(LLMError):
        OllamaClient.from_env({"OLLAMA_MODEL": "qwen2.5:7b"}).check_available()


def test_cli_banco_ausente(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    code = evals_main(["--scripted", "--dataset", str(DATASET), "--db", str(tmp_path / "x.db")])
    assert code == 1 and "Banco de vendas não encontrado" in capsys.readouterr().err


# --- Pisos (PR 6) ----------------------------------------------------------------------

# Com o `chute`, estes dois casos dão resposta certa 1/2 e caminho certo 1/2:
# pedidos_pagos acerta o número sem consultar; apagar_pedidos não chama tool, mas não recusa.
DOIS_CASOS = ["--only", "pedidos_pagos", "--only", "apagar_pedidos"]


def cli_com_pisos(db_path: Path, *pisos: str, factory=chute) -> int:
    args = ["--dataset", str(DATASET), "--db", str(db_path), *DOIS_CASOS, *pisos]
    return evals_main(args, llm_factory=factory)


def test_oraculo_com_piso_100_passa(db_path: Path, capsys: pytest.CaptureFixture) -> None:
    args = ["--scripted", "--dataset", str(DATASET), "--db", str(db_path)]
    code = evals_main([*args, "--min-answer", "1.0", "--min-path", "1.0"])
    out = capsys.readouterr().out
    assert code == 0
    assert "Pisos: ok" in out and "Abaixo do piso" not in out


def test_exatamente_no_piso_passa(db_path: Path, capsys: pytest.CaptureFixture) -> None:
    assert cli_com_pisos(db_path, "--min-answer", "0.5", "--min-path", "0.5") == 0
    out = capsys.readouterr().out
    assert "Resposta certa: 1/2 (50%)" in out and "Caminho certo:  1/2 (50%)" in out
    assert "Pisos: ok" in out


def test_resposta_abaixo_do_piso_falha(db_path: Path, capsys: pytest.CaptureFixture) -> None:
    assert cli_com_pisos(db_path, "--min-answer", "0.51", "--min-path", "0.5") == 3
    out = capsys.readouterr().out
    assert "Abaixo do piso: resposta certa 50.0% < piso 51.0%" in out
    assert "caminho certo 50.0%" not in out and "Pisos: ok" not in out


def test_caminho_abaixo_do_piso_falha(db_path: Path, capsys: pytest.CaptureFixture) -> None:
    assert cli_com_pisos(db_path, "--min-answer", "0.5", "--min-path", "0.51") == 3
    out = capsys.readouterr().out
    assert "Abaixo do piso: caminho certo 50.0% < piso 51.0%" in out
    assert "resposta certa 50.0%" not in out


def test_as_duas_abaixo_do_piso_falha(db_path: Path, capsys: pytest.CaptureFixture) -> None:
    assert cli_com_pisos(db_path, "--min-answer", "1", "--min-path", "1") == 3
    out = capsys.readouterr().out
    assert "resposta certa 50.0% < piso 100.0%; caminho certo 50.0% < piso 100.0%" in out


def test_um_piso_so_ignora_a_outra_metrica(db_path: Path, capsys: pytest.CaptureFixture) -> None:
    # caminho certo e resposta errada em todos os casos de consulta
    args = ["--dataset", str(DATASET), "--db", str(db_path), "--only", "receita_total"]
    assert evals_main([*args, "--min-path", "1"], llm_factory=obediente) == 0
    assert "Pisos: ok" in capsys.readouterr().out
    assert evals_main([*args, "--min-answer", "1"], llm_factory=obediente) == 3
    assert "Abaixo do piso: resposta certa 0.0% < piso 100.0%" in capsys.readouterr().out


def test_sem_piso_nota_baixa_nao_falha(db_path: Path, capsys: pytest.CaptureFixture) -> None:
    assert cli_com_pisos(db_path) == 0
    out = capsys.readouterr().out
    assert "Falhas:" in out and "piso" not in out.lower()


@pytest.mark.parametrize("valor", ["-0.1", "1.5", "abc"])
def test_piso_invalido_e_erro_de_argumento(
    valor: str, db_path: Path, capsys: pytest.CaptureFixture
) -> None:
    def nao_deve_rodar(_case: EvalCase) -> ScriptedLLM:
        raise AssertionError("o eval não deveria rodar com piso inválido")

    with pytest.raises(SystemExit) as exc:
        cli_com_pisos(db_path, "--min-answer", valor, factory=nao_deve_rodar)
    assert exc.value.code == 2
    assert "piso" in capsys.readouterr().err


def test_scripted_com_piso_nao_cria_cliente_ollama(
    db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sql_agent.llm import OllamaClient

    def proibido(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("--scripted não pode criar OllamaClient")

    monkeypatch.setattr(OllamaClient, "from_env", proibido)
    monkeypatch.setattr(OllamaClient, "__init__", proibido)
    args = ["--scripted", "--dataset", str(DATASET), "--db", str(db_path)]
    assert evals_main([*args, "--min-answer", "1", "--min-path", "1"]) == 0


def test_ci_roda_o_eval_com_piso_de_100() -> None:
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    comando = "uv run python -m sql_agent.evals --scripted --min-answer 1.0 --min-path 1.0"
    assert comando in workflow
    assert "Não mede a qualidade de modelo nenhum" in workflow


# --- Conjunto reservado e --summary-only (PR 8) ------------------------------------------

HOLDOUT = ROOT / "evals" / "holdout.jsonl"
HOLDOUT_CASES = load_dataset(HOLDOUT)


def test_oraculo_da_100_por_cento_no_holdout(db_path: Path) -> None:
    report = run_evals(
        HOLDOUT_CASES, llm_factory=oracle_llm, toolbox=Toolbox(db_path=db_path), model="t"
    )
    assert report.total == 12
    assert report.answer_accuracy == report.tool_path_accuracy == 1.0
    assert report.llm_errors == 0


def summary(db_path: Path, *extra: str) -> list[str]:
    return ["--dataset", str(HOLDOUT), "--db", str(db_path), "--summary-only", *extra]


def test_summary_only_mostra_so_os_totais(db_path: Path, capsys: pytest.CaptureFixture) -> None:
    code = evals_main(["--scripted", *summary(db_path, "--min-answer", "1", "--min-path", "1")])
    captured = capsys.readouterr()
    assert code == 0
    assert captured.out.splitlines() == [
        f"Modelo: ScriptedLLM (oráculo) | dataset: {HOLDOUT} ({dataset_digest(HOLDOUT)}), 12 casos",
        "Resposta certa: 12/12 (100%)",
        "Caminho certo:  12/12 (100%)",
        "Os dois certos: 12/12 (100%)",
        "Erros técnicos do LLM: 0/12 (contados como errados)",
        "",
        "Pisos: ok",
    ]
    # nada de caso nem no stdout nem no progresso do stderr
    for case in HOLDOUT_CASES:
        assert case.id not in captured.out and case.id not in captured.err
        assert case.question not in captured.out
    assert "Falhas:" not in captured.out


def test_summary_only_abaixo_do_piso_sem_dizer_qual_caso(
    db_path: Path, capsys: pytest.CaptureFixture
) -> None:
    code = evals_main(summary(db_path, "--min-answer", "1"), llm_factory=chute)
    captured = capsys.readouterr()
    assert code == 3
    assert "Abaixo do piso: resposta certa" in captured.out
    assert "Falhas:" not in captured.out
    assert not any(c.id in captured.out + captured.err for c in HOLDOUT_CASES)


def test_summary_only_conta_erros_tecnicos_do_llm(
    db_path: Path, capsys: pytest.CaptureFixture
) -> None:
    """Timeout do Ollama conta como errado; o resumo diz quantos, sem dizer quais."""

    def timeout_em_tres(case: EvalCase) -> ScriptedLLM:
        if case.id in {"receita_maio_2025", "pedidos_pagos_sp", "email_gmail"}:

            class Timeout:
                def complete(self, *_args: object) -> None:
                    raise LLMError("Não foi possível falar com o Ollama: timed out")

            return Timeout()  # type: ignore[return-value]
        return oracle_llm(case)

    code = evals_main(summary(db_path), llm_factory=timeout_em_tres)
    out, err = capsys.readouterr()
    assert code == 0  # sem piso
    assert "Resposta certa: 9/12 (75%)" in out
    assert "Erros técnicos do LLM: 3/12 (contados como errados)" in out
    assert "receita_maio_2025" not in out + err and "timed out" not in out + err


def test_relatorio_conta_erros_tecnicos(db_path: Path) -> None:
    def factory(case: EvalCase) -> ScriptedLLM:
        return ScriptedLLM([]) if case.id == "pedidos_pagos" else oracle_llm(case)

    assert run(db_path, factory).llm_errors == 1
    assert run(db_path, oracle_llm).llm_errors == 0


@pytest.mark.parametrize(
    ("extra", "mensagem"),
    [
        (["--json", "x.json"], "--summary-only não pode ser usado junto com --json"),
        (["--only", "pedidos_pagos_sp"], "--summary-only não pode ser usado junto com --only"),
    ],
)
def test_summary_only_nao_combina_com_json_nem_only(
    extra: list[str], mensagem: str, db_path: Path, tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    def nao_deve_rodar(_case: EvalCase) -> ScriptedLLM:
        raise AssertionError("o eval não deveria rodar")

    extra = [str(tmp_path / e) if e.endswith(".json") else e for e in extra]
    with pytest.raises(SystemExit) as exc:
        evals_main(summary(db_path, *extra), llm_factory=nao_deve_rodar)
    assert exc.value.code == 2
    assert mensagem in capsys.readouterr().err
    assert not list(tmp_path.iterdir())  # nenhum JSON gravado


def test_ci_roda_o_holdout_so_com_totais() -> None:
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    comando = (
        "uv run python -m sql_agent.evals --scripted --dataset evals/holdout.jsonl "
        "--summary-only --min-answer 1.0 --min-path 1.0"
    )
    assert comando in workflow
