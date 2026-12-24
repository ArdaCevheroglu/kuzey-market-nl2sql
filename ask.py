"""Kuzey Market veri asistanı, komut satırı arayüzü.

    python ask.py --db ecommerce_dev.db --question "Mart ayında kaç sipariş verildi?"
    python ask.py --db ecommerce_dev.db --batch questions.json --out results.json
    python ask.py --db ecommerce_dev.db                 # sohbet
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import traceback
from pathlib import Path

from nl2sql.assistant import Assistant, Reply
from nl2sql.database import Database
from nl2sql.llm import LLMError, connect

MAX_HISTORY = 6  # sohbette modele hatırlatılan son satır sayısı


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")  # Windows konsolunun varsayılan kodlaması ş, ğ, İ yazamaz

    parser = argparse.ArgumentParser(description="Türkçe soruları e-ticaret veritabanında yanıtlar.")
    parser.add_argument("--db", required=True, help="SQLite veritabanı dosyası")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--question", help="tek soru")
    mode.add_argument("--batch", help="id ve question alanları olan JSON listesi")
    parser.add_argument("--out", help="toplu çalıştırmanın sonuç dosyası")
    parser.add_argument("--verbose", action="store_true", help="SQL, süre ve tahmini maliyeti de göster")
    args = parser.parse_args()
    if bool(args.batch) != bool(args.out):
        parser.error("--batch ve --out birlikte verilmeli")

    try:
        llm = connect()
        assistant = Assistant(Database(args.db), llm)
        print(f"Model: {llm.model} ({llm.provider.name})", file=sys.stderr)
        if args.batch:
            return run_batch(assistant, Path(args.batch), Path(args.out), args.verbose)
        if args.question:
            print_reply(assistant.ask(args.question), args.verbose)
            return 0
        return chat(assistant, args.verbose)
    except (LLMError, OSError, ValueError, sqlite3.Error) as error:
        print(f"Hata: {error}", file=sys.stderr)
        return 1


def run_batch(assistant: Assistant, source: Path, target: Path, verbose: bool) -> int:
    questions = json.loads(source.read_text(encoding="utf-8-sig"))
    results, failures = [], 0
    for number, item in enumerate(questions, 1):
        try:
            reply = assistant.ask(item["question"])
        except Exception as error:  # tek sorudaki sorun kalan soruları durdurmasın
            failures += 1
            if isinstance(error, LLMError):
                reply = Reply(item["question"], answer=f"Dil modeline ulaşılamadığı için yanıtlanamadı ({error}).")
            else:
                traceback.print_exc()
                reply = Reply(item["question"], answer="Beklenmeyen bir hata nedeniyle yanıtlanamadı.")
        results.append(
            {"id": item["id"], "question": item["question"], "sql": reply.sql, "rows": reply.rows, "answer": reply.answer}
        )
        # Her sorudan sonra yaz: çalışma yarıda kesilirse biten sorular kaybolmaz.
        target.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"[{number}/{len(questions)}] {item['id']}: {reply.action}, {reply.seconds:.1f} sn", file=sys.stderr)
        if verbose:
            print_details(reply)
    return 1 if failures else 0


def chat(assistant: Assistant, verbose: bool) -> int:
    print("Sorunuzu yazın. Çıkmak için boş satır bırakın.")
    history: list[str] = []
    while question := _read_line("\n> "):
        reply = assistant.ask(question, "\n".join(history))
        print_reply(reply, verbose)
        # "Peki ya Nisan?" gibi devam soruları için önceki sorular yeter. Cevaplar eklenmez: içlerinde
        # sonuç satırları var ve model onları görmemeli. Netleştirme sorusunu ise model kendisi yazdı.
        history.append(f"Kullanıcı: {question}")
        if reply.action == "clarify":
            history.append(f"Asistan: {reply.answer}")
        history = history[-MAX_HISTORY:]
    return 0


def _read_line(prompt: str) -> str:
    try:
        return input(prompt).strip()
    except (EOFError, KeyboardInterrupt):
        return ""


def print_reply(reply: Reply, verbose: bool) -> None:
    print(reply.answer)
    if verbose:
        print_details(reply)


def print_details(reply: Reply) -> None:
    print(
        f"\n{reply.sql or '(sorgu çalıştırılmadı)'}\n"
        f"{reply.seconds:.1f} sn, {reply.attempts} deneme, {reply.input_tokens} + {reply.output_tokens} token, "
        f"yaklaşık {reply.cost_usd:.4f} USD",
        file=sys.stderr,
    )


if __name__ == "__main__":
    sys.exit(main())
