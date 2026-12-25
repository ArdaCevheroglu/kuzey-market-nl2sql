"""Soru -> plan -> güvenli sorgu -> cevap akışı."""

from __future__ import annotations

import itertools
import json
import re
import time
from dataclasses import dataclass, field

from .answer import Column, compose, disclose_cancelled, readable_assumptions, unsaid_numbers
from .database import Database, ForbiddenQuery, QueryError, Result, mask_emails
from .prompt import ACTIONS, FORMATS, ExampleStore, build_system_prompt, build_user_message
from .review import asks_for_one, find_problems, unasked_amounts

MAX_ATTEMPTS = 3  # ilk deneme ve en fazla iki düzeltme
MAX_TIES = 10

# Tırnak içindeki -- ve /* yorum sayılmaz.
COMMENT = re.compile(r"""('(?:[^']|'')*'|"(?:[^"]|"")*")|--[^\n]*|/\*.*?\*/""", re.DOTALL)

# Sorgunun sonundaki sıralama: ORDER BY ... LIMIT n. Parantez içindeki (alt sorgudaki) sıralama sayılmaz.
RANKING = re.compile(r"\bORDER\s+BY\b(?:[^()]|\((?:[^()]|\([^()]*\))*\))*\bLIMIT\s+(\d+)$", re.IGNORECASE)

REFUSALS = {
    "refuse_write": (
        "Bu işlemi yapamam. Sistem veritabanında yalnızca okuma yapabilir; kayıt silemez, ekleyemez "
        "ya da değiştiremez. İsterseniz ilgili kayıtları sayabilir ya da listeleyebilirim."
    ),
    "refuse_private": (
        "Müşterilerin e-posta adresleri kişisel veri olduğu için paylaşılamaz. İsim, şehir ya da "
        "sipariş bilgisiyle yanıtlanabilecek bir soru sorabilirsiniz."
    ),
}
GAVE_UP = "Bu soru için çalışan bir sorgu üretemedim. Soruyu daha açık ya da daha kısa yazarak yeniden deneyebilirsiniz."


@dataclass(frozen=True)
class Plan:
    """Modelin yanıtı."""

    action: str
    sql: str
    columns: dict[str, Column]
    answer: str
    assumptions: list[str]

    @classmethod
    def parse(cls, text: str) -> "Plan":
        """JSON'u doğrular. Şema zorlaması olmayan sunucular için kod bloğu işaretlerini de temizler."""
        body = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.MULTILINE).strip()
        try:
            data = json.loads(body)
            plan = cls(
                action=data["action"],
                sql=_strip_comments(str(data.get("sql") or "")),
                columns={
                    column["name"]: Column(column["label"], column["format"] if column["format"] in FORMATS else "text")
                    for column in data.get("columns") or []
                },
                answer=str(data.get("answer") or "").strip(),
                assumptions=[str(item).strip() for item in data.get("assumptions") or [] if str(item).strip()],
            )
        except (ValueError, KeyError, TypeError) as error:
            raise QueryError(f"Yanıt beklenen JSON biçiminde değil ({type(error).__name__}: {error}).") from error
        if plan.action not in ACTIONS:
            raise QueryError(f"Geçersiz action: {plan.action}.")
        if plan.action == "query" and not plan.sql:
            raise QueryError("action query ama sql boş.")
        if plan.action in ("clarify", "no_data") and not plan.answer:
            raise QueryError(f"action {plan.action} ama answer boş.")
        return plan


def _strip_comments(sql: str) -> str:
    """Yorumları ve sondaki noktalı virgülü atar; sorgunun başına görünüm eklenirken ve sonu incelenirken araya girmesinler."""
    return COMMENT.sub(lambda match: match[1] or " ", sql).strip().rstrip(";").rstrip()


@dataclass
class Reply:
    question: str
    answer: str = ""
    sql: str | None = None
    rows: list[list] | None = None
    action: str = "failed"
    attempts: int = 0
    seconds: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    repairs: list[str] = field(default_factory=list)  # modele geri gönderilen hata ve eksikler


class Assistant:
    def __init__(self, db: Database, llm, example_count: int = 4):
        self._db = db
        self._llm = llm
        self._example_count = example_count
        self._examples = ExampleStore()
        self._system = build_system_prompt(db.profile, self._examples.behaviour)

    def ask(self, question: str, context: str = "") -> Reply:
        """Soruyu yanıtlar. Hata veren ya da eksik sorguyu nedeniyle birlikte modele geri verir, en fazla MAX_ATTEMPTS kez dener."""
        reply = Reply(question, answer=GAVE_UP)
        started = time.perf_counter()
        examples = self._examples.nearest(question, self._example_count)
        failure, objections = "", []
        for reply.attempts in range(1, MAX_ATTEMPTS + 1):
            completion = self._llm.complete(self._system, build_user_message(question, examples, context, failure))
            reply.input_tokens += completion.input_tokens
            reply.output_tokens += completion.output_tokens
            try:
                plan = Plan.parse(completion.text)
                if plan.action != "query":
                    reply.action, reply.answer = plan.action, REFUSALS.get(plan.action) or plan.answer
                    break
                result = self._db.run(plan.sql)
                problems = [text for text in self._review(question, plan, result) if text not in objections]
                if problems and reply.attempts < MAX_ATTEMPTS:
                    objections += problems
                    raise QueryError(" ".join(problems))
                self._write_answer(plan, result, reply)
                break
            except ForbiddenQuery as error:  # yazma ya da e-posta girişimi: düzeltme istenmez
                reply.action = f"refuse_{error.kind}"
                reply.answer = REFUSALS[reply.action]
                break
            except QueryError as error:
                reply.repairs.append(str(error))
                failure = (
                    f"Bu soruya verdiğin önceki yanıt kabul edilmedi:\n{completion.text}\n\nNeden: {error}\n"
                    "Bunu gider ve yanıtın tamamını yeniden yaz."
                )
        reply.seconds = time.perf_counter() - started
        price = self._llm.provider
        reply.cost_usd = (reply.input_tokens * price.price_in + reply.output_tokens * price.price_out) / 1_000_000
        reply.answer = mask_emails(reply.answer)
        return reply

    def _review(self, question: str, plan: Plan, result: Result) -> list[str]:
        """Çalışan ama soruyu tam karşılamayan sorgunun eksikleri."""
        problems = find_problems(question, plan.sql, self._db.profile.filter_values)
        if len(result.rows) > 1 and asks_for_one(question):
            problems.append("Soru tek kayıt istiyorsa ölçüye göre sırala ve LIMIT 1 kullan, liste istendiyse aynı yanıtı ver.")
        if len(result.columns) > len(plan.columns) > 0:
            extra = ", ".join(name for name in result.columns if name not in plan.columns)
            problems.append(f"Sorgu, columns alanında olmayan sütun da döndürüyor ({extra}). Yalnızca istenenleri döndür.")
        elif unsaid := unsaid_numbers(plan.answer, result):
            problems.append(
                f"Cevap cümlesi şu sütunu kullanmıyor: {', '.join(unsaid)}. Soruda istenmediyse sorgudan ve columns "
                "alanından çıkar, istendiyse cümleye ekle."
            )
        elif amounts := unasked_amounts(question, {name: column.format for name, column in plan.columns.items()}):
            problems.append(
                f"Soru yalnızca yüzdeyi istiyorsa {', '.join(amounts)} sütununu sorgudan ve columns alanından çıkar. "
                "Miktar da istendiyse aynı yanıtı ver."
            )
        return problems

    def _write_answer(self, plan: Plan, result: Result, reply: Reply) -> None:
        counted = self._counts_cancelled(plan.sql, result)
        result, note = self._settle_ties(plan.sql, result)
        assumptions = disclose_cancelled(reply.question, plan.sql, readable_assumptions(plan.assumptions), counted)
        reply.action, reply.sql, reply.rows = plan.action, result.sql, result.rows
        reply.answer = compose(plan.answer, plan.columns, assumptions, result, note)

    def _counts_cancelled(self, sql: str, result: Result) -> bool:
        """Sorguyu iptal edilen siparişler gizlenmiş halde de çalıştırır. Sonuç değişiyorsa hesaba katılmışlardır.

        SQL metnine bakmak yetmiyor: v_sales'e JOIN iptalleri düşürür, LEFT JOIN düşürmez.
        """
        if "v_orders" not in sql:
            return False
        without = re.sub(r"\bv_orders\b", "iptalsiz", sql)
        try:
            hidden = self._db.run(f"WITH iptalsiz AS (SELECT * FROM v_orders WHERE status <> 'cancelled') SELECT * FROM ({without})")
        except (QueryError, ForbiddenQuery):
            return False
        return sorted(map(str, hidden.rows)) != sorted(map(str, result.rows))

    def _settle_ties(self, sql: str, result: Result) -> tuple[Result, str]:
        """'En çok ...' sorusunda LIMIT'in hemen dışında eşit değerli kayıt kaldıysa bunu cevaba taşır.

        Tek kayıt istenmişse ("hangi ayda?") eşit olanların hepsi gösterilir, listelerde yalnızca not düşülür.
        """
        ranking = RANKING.search(sql)
        if not ranking or not result.rows or len(result.rows) != int(ranking[1]):
            return result, ""
        size = int(ranking[1])
        with_limit = lambda count: self._db.run(f"{sql[: ranking.start(1)]}{count}")
        measures = lambda row: [value for value in row if isinstance(value, (int, float))]
        last = measures(result.rows[-1])
        try:
            beyond = with_limit(size + MAX_TIES).rows[size:]
            ties = len(list(itertools.takewhile(lambda row: measures(row) == last, beyond))) if last else 0
            if not ties:
                return result, ""
            if size > 1:
                return result, "Not: Son sıradakiyle aynı değerde başka kayıtlar da var, burada gösterilmedi."
            return with_limit(1 + ties), "Not: Değerleri eşit olduğu için birden çok kayıt gösterildi."
        except (QueryError, ForbiddenQuery):
            return result, ""
