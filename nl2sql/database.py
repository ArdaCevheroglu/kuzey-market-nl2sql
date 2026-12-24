"""Güvenli sorgu çalıştırma.

Modelin ürettiği SQL güvenilmez girdi sayılır. Koruma prompt'a değil şu katmanlara dayanır:

1. Dosya `mode=ro` ile açılır; SQLite veritabanı dosyasına yazamaz.
2. Authorizer, izin listesinde olmayan her işlemi ve fonksiyonu SQL derlenirken reddeder. `mode=ro`
   tek başına yetmez: ATTACH ve PRAGMA salt okunur bağlantıda da çalışır.
3. customers.email hiçbir yoldan okunamaz (SELECT, WHERE, alt sorgu, takma ad).
4. SQL önce, içinde yalnızca görünümlerin bulunduğu boş bir veritabanında derlenir. Ham tablolar
   orada olmadığı için hangi yazımla ya da takma adla geçerlerse geçsinler sorgu reddedilir.
5. Süre, satır sayısı ve değer boyutu sınırlıdır.
6. Metin hücrelerinde e-posta kalıbı görülürse maskelenir.
"""

from __future__ import annotations

import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

from . import semantic

PRIVATE_COLUMNS = {("customers", "email")}

SAFE_FUNCTIONS = frozenset(
    """
    abs avg ceil ceiling coalesce concat concat_ws count cume_dist date datetime dense_rank
    first_value floor format glob group_concat if ifnull iif instr julianday lag last_value lead
    length like lower ltrim max min mod nth_value ntile nullif percent_rank pow power printf
    rank replace round row_number rtrim sign sqrt strftime string_agg substr substring sum time
    timediff total trim trunc typeof unixepoch upper
    """.split()
)

MAX_VALUE_BYTES = 100_000  # printf('%.*c', 1000000000, 'x') gibi bellek tüketen ifadelere karşı
MAX_SQL_BYTES = 50_000

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
CLOCK = re.compile(r"'now'|\bcurrent_(?:date|time|timestamp)\b|\b(?:date|time|datetime|julianday|unixepoch)\(\s*\)", re.IGNORECASE)


class QueryError(Exception):
    """Modele geri gönderilip düzeltilebilecek hata."""


class ForbiddenQuery(Exception):
    """Düzeltilmesi istenmeyecek, kullanıcıya reddedildiği söylenecek girişim."""

    def __init__(self, kind: str):
        super().__init__(kind)
        self.kind = kind  # "write" | "private"


@dataclass(frozen=True)
class Result:
    sql: str
    columns: list[str]
    rows: list[list]
    truncated: bool


def mask_emails(value):
    return EMAIL.sub("[e-posta gizlendi]", value) if isinstance(value, str) else value


class Database:
    views_only = True  # yalnızca karşılaştırma sürümü (eval/baseline.py) ham tabloları okur

    def __init__(self, path: str | Path, max_rows: int = 500, timeout_s: float = 5.0):
        self.max_rows = max_rows
        self.timeout_s = timeout_s
        self._deadline = 0.0
        self._denied: str | None = None

        file = Path(path)
        if not file.is_file():
            raise FileNotFoundError(f"Veritabanı bulunamadı: {file}")
        self._con = sqlite3.connect(f"{file.resolve().as_uri()}?mode=ro", uri=True, cached_statements=0)
        self.profile = semantic.read_profile(self._con)
        self._city_sql = semantic.city_sql(self.profile.cities)

        self._empty = sqlite3.connect(":memory:", cached_statements=0)
        for view in semantic.VIEWS:
            self._empty.execute(f"CREATE TABLE {view.name} ({', '.join(view.columns)})")

        # Buradan sonra bu bağlantıda yalnızca modelin sorguları çalışır.
        self._con.execute("PRAGMA query_only = ON")
        self._con.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, MAX_VALUE_BYTES)
        self._con.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH, MAX_SQL_BYTES)
        self._con.set_progress_handler(lambda: time.monotonic() > self._deadline, 1_000)
        self._con.set_authorizer(self._authorize)

    def close(self) -> None:
        self._con.close()
        self._empty.close()

    def run(self, sql: str) -> Result:
        """Modelin SQL'ini görünümlerle genişletir ve sınırlar içinde çalıştırır."""
        if CLOCK.search(sql):  # gerçek saat, verinin kapsadığı dönemin dışında
            raise QueryError(f"Sistem saatini kullanma. Veri {self.profile.last_day} gününde bitiyor; bugünü o gün say.")
        sql = semantic.fix_text_search(sql)
        full_sql = semantic.expand(sql, self._city_sql)
        self._denied = None
        self._deadline = time.monotonic() + self.timeout_s
        try:
            self._con.execute(f"EXPLAIN {full_sql}")  # yalnızca derler; yazma ve e-posta girişimi burada yakalanır
            if self.views_only:
                self._compile_without_raw_tables(sql)
            cursor = self._con.execute(full_sql)
            rows = cursor.fetchmany(self.max_rows + 1)
        except (sqlite3.Error, sqlite3.Warning) as error:
            raise self._explain(error) from error
        columns = [column[0] for column in cursor.description]
        cursor.close()
        return Result(
            sql=full_sql,
            columns=columns,
            rows=[[_clean(value) for value in row] for row in rows[: self.max_rows]],
            truncated=len(rows) > self.max_rows,
        )

    def _compile_without_raw_tables(self, sql: str) -> None:
        """Modelin yazdığı metni, içinde yalnızca görünümlerin olduğu boş veritabanında derler.

        Authorizer okumanın hangi görünümden geldiğini CTE adından anlar; model aynı adla kendi CTE'sini
        tanımlarsa yanılır. Burada kararı ad değil SQLite'ın ayrıştırıcısı verir. Parantez içine yalnızca
        SELECT yazılabildiği için VACUUM gibi authorizer'a sorulmayan ifadeler de elenir.
        """
        self._empty.execute(f"EXPLAIN SELECT * FROM (\n{sql}\n)")

    def _authorize(self, action: int, arg1: str | None, arg2: str | None, _db: str | None, source: str | None) -> int:
        """SQLite, SQL'i derlerken her işlem, sütun ve fonksiyon için buraya sorar. Varsayılan yanıt rettir."""
        if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_RECURSIVE):
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_FUNCTION:
            if arg2 and arg2.lower() in SAFE_FUNCTIONS:
                return sqlite3.SQLITE_OK
            reason = f"function:{arg2}"
        elif action == sqlite3.SQLITE_READ:
            if (str(arg1).lower(), str(arg2).lower()) in PRIVATE_COLUMNS:
                reason = "private"
            elif self._may_read(str(arg1), arg2, source):
                return sqlite3.SQLITE_OK
            else:
                reason = f"table:{arg1}"
        else:
            reason = "write"
        self._denied = self._denied or reason
        return sqlite3.SQLITE_DENY

    def _may_read(self, table: str, column: str | None, source: str | None) -> bool:
        """`source`, okumanın hangi CTE'nin içinden geldiğidir. Ham tabloları yalnızca görünümler okur."""
        if not column:  # COUNT(*) gibi sütunsuz okumada SQLite kaynağı bildirmez, kararı boş veritabanı verir
            return not table.lower().startswith("sqlite_")
        return source in semantic.VIEW_NAMES or not self.views_only

    def _explain(self, error: Exception) -> Exception:
        """SQLite hatasını modelin düzeltebileceği bir açıklamaya ya da redde çevirir."""
        kind, _, detail = (self._denied or "").partition(":")
        if kind in ("write", "private"):
            return ForbiddenQuery(kind)
        if missing := re.search(r"no such table: (\S+)", str(error)):
            kind, detail = "table", missing[1]
        if kind == "table" and self.views_only:
            views = ", ".join(view.name for view in semantic.VIEWS)
            return QueryError(f"{detail} tablosuna doğrudan erişim yok. Şu görünümleri kullan: {views}.")
        if kind == "function":
            return QueryError(f"{detail}() fonksiyonuna izin yok. Standart toplama ve tarih fonksiyonlarını kullan.")
        if "interrupted" in str(error):
            return QueryError(f"Sorgu {self.timeout_s:g} saniyelik süre sınırını aştı. Daha basit bir sorgu yaz.")
        return QueryError(f"SQLite hatası: {error}")


def _clean(value):
    if isinstance(value, float):
        return round(value, 2)
    return mask_emails(value)
