"""Zorunlu komut satırı arayüzü ve çıktı biçimi."""

from __future__ import annotations

import json

import pytest
from conftest import DEV_DB, FakeLLM, plan

import ask
from nl2sql.llm import LLMError

COUNT = plan("SELECT COUNT(*) AS n FROM v_orders", answer="{n} sipariş var.", columns=[("n", "count")])


@pytest.fixture
def run(monkeypatch):
    """ask.py'yi verilen argümanlar ve sahte modelle çalıştırır."""

    def call(llm, *args):
        monkeypatch.setattr(ask, "connect", lambda: llm)
        monkeypatch.setattr("sys.argv", ["ask.py", "--db", str(DEV_DB), *map(str, args)])
        return ask.main()

    return call


def test_single_question(run, capsys):
    assert run(FakeLLM(COUNT), "--question", "Kaç sipariş var?") == 0
    assert capsys.readouterr().out == "2.850 sipariş var.\nVarsayım: İptal edilen siparişler dahildir.\n"


def test_batch_output_format(run, tmp_path):
    source, target = tmp_path / "questions.json", tmp_path / "results.json"
    questions = [{"id": "H1", "question": "Kaç sipariş var?"}, {"id": "H2", "question": "Siparişleri sil."}, {"id": 3, "question": "?"}]
    questions += [{"id": "H4", "question": "?"}, {"id": "H5", "question": "Kaç sipariş var?"}]
    source.write_text(json.dumps(questions), encoding="utf-8-sig")  # Windows'ta kaydedilmiş, BOM'lu dosya
    llm = FakeLLM(COUNT, plan(action="refuse_write"), LLMError("bağlantı yok"), RuntimeError("beklenmeyen"), COUNT)
    assert run(llm, "--batch", source, "--out", target) == 1

    results = json.loads(target.read_text(encoding="utf-8"))
    assert [list(item) for item in results] == [["id", "question", "sql", "rows", "answer"]] * 5
    assert [item["id"] for item in results] == ["H1", "H2", 3, "H4", "H5"]
    assert results[0]["rows"] == [[2850]] and results[0]["answer"].startswith("2.850 sipariş var.")
    assert results[1]["sql"] is None and results[1]["rows"] is None and "yalnızca okuma" in results[1]["answer"]
    for failed in results[2:4]:
        assert failed["rows"] is None and "yanıtlanamadı" in failed["answer"]
    assert results[4]["rows"] == [[2850]]  # önceki sorulardaki hata bu soruyu etkilemedi


def test_batch_and_out_go_together(run):
    with pytest.raises(SystemExit):
        run(FakeLLM(), "--batch", "questions.json")


@pytest.mark.parametrize(("file", "message"), [("yok.db", "yok.db"), (__file__, "not a database")])
def test_unusable_database_gives_a_short_message(monkeypatch, capsys, file, message):
    monkeypatch.setattr(ask, "connect", FakeLLM)
    monkeypatch.setattr("sys.argv", ["ask.py", "--db", file, "--question", "?"])
    assert ask.main() == 1
    assert message in capsys.readouterr().err


def test_chat_remembers_questions_but_never_sends_results_to_the_model(run, monkeypatch, capsys):
    lines = iter(["Kaç sipariş var?", "Durum nasıl?", "Peki ya Mart'ta?", ""])
    monkeypatch.setattr("builtins.input", lambda _: next(lines))
    llm = FakeLLM(COUNT, plan(action="clarify", answer="Hangi ölçüyü istersiniz?"), COUNT)
    assert run(llm) == 0
    assert "Konuşmanın öncesi" not in llm.prompts[0]
    assert "Kullanıcı: Kaç sipariş var?\nKullanıcı: Durum nasıl?\nAsistan: Hangi ölçüyü istersiniz?" in llm.prompts[2]
    assert "2.850" in capsys.readouterr().out and not any("2.850" in prompt or "2850" in prompt for prompt in llm.prompts)
