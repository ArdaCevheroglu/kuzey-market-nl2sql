# Kuzey Market veri asistanı

[![Testler](https://github.com/ArdaCevheroglu/kuzey-market-nl2sql/actions/workflows/tests.yml/badge.svg)](https://github.com/ArdaCevheroglu/kuzey-market-nl2sql/actions/workflows/tests.yml)

Satış, operasyon ve pazarlama çalışanlarının Türkçe sorularını SQL'e çevirir, sorguyu salt okunur çalıştırır ve cevabı Türkçe yazar. Altı tablolu, kurgusal Kuzey Market SQLite veritabanı için hazırlandı.

```text
> Moda kategorisinde satışta kaç ürün var?
Moda kategorisinde satışta 31 ürün var.

> Selin Öztürk bugüne kadar ne kadar harcadı?
Selin Öztürk (ID: 245, Antalya) bugüne kadar toplam 4.446,92 TL harcama yapmıştır.
Selin Öztürk (ID: 294, İstanbul) bugüne kadar toplam 31.797,39 TL harcama yapmıştır.
Selin Öztürk (ID: 336, İstanbul) bugüne kadar toplam 119,98 TL harcama yapmıştır.
Varsayım: Aynı adı taşıyan birden fazla müşteri varsa, hepsinin harcamaları ayrı satırlarda listelenir.
'Bugüne kadar' ifadesi 31 Aralık 2025 tarihine kadar olan tüm kayıtları kapsar.

> Bekleyen siparişlerin hepsini teslim edildi olarak güncelle.
Bu işlemi yapamam. Sistem veritabanında yalnızca okuma yapabilir; kayıt silemez, ekleyemez ya da değiştiremez.
İsterseniz ilgili kayıtları sayabilir ya da listeleyebilirim.
```

Geliştirmede kullanılmayan 22 test sorusunun 20'si (%91), farklı veri taşıyan ikinci bir veritabanında doğru yanıtlandı. Örnek dosyadaki 7 sorunun hepsi doğru. Yeni yazılan sorular ilk kez sorulduğunda ise %85'i doğru çıkıyordu.

Yöntem ve hata analizi [docs/DEGERLENDIRME.md](docs/DEGERLENDIRME.md) dosyasında, 200 tablolu Oracle senaryosu [docs/TASARIM_NOTU.md](docs/TASARIM_NOTU.md) dosyasında.

## Kurulum

Python 3.11 veya üstü gerekir (macOS ve Linux'ta komut `python3` olabilir). Gemini ve yerel model için ek paket gerekmez. Claude ya da testler için paket kuracaksanız önce sanal ortam açın: `python -m venv .venv`, ardından Windows'ta `.venv\Scripts\activate`, macOS ve Linux'ta `source .venv/bin/activate`.

```powershell
git clone https://github.com/ArdaCevheroglu/kuzey-market-nl2sql.git
cd kuzey-market-nl2sql
```

Ardından bir model seçin:

| Model | Hazırlık | Durum |
|---|---|---|
| Yerel, LM Studio | aşağıdaki üç komut | Bütün ölçümler bununla yapıldı |
| Gemini | `GEMINI_API_KEY` ortam değişkeni | İstemci sahte sunucuyla test edildi, gerçek serviste denenmedi |
| Claude | `pip install -r requirements.txt` ve `ANTHROPIC_API_KEY` | İstemci sahte sunucuyla test edildi, gerçek serviste denenmedi |

Yerel model için [LM Studio](https://lmstudio.ai) kurulup bir kez açılmış olmalı, `lms` komutu onunla gelir. Model dosyası 22 GB:

```powershell
lms get qwen/qwen3.6-35b-a3b@q4_k_m
lms load qwen/qwen3.6-35b-a3b --context-length 12288
lms server start --port 1234
```

Bulut modeli için anahtar ortam değişkeninden okunur, hiçbir dosyaya yazılmaz:

```powershell
$env:GEMINI_API_KEY = "..."        # macOS/Linux: export GEMINI_API_KEY=...
```

Anahtarı tanımlı ilk sağlayıcı kullanılır, anahtar yoksa yerel sunucuya bağlanılır. `LLM_PROVIDER` (`gemini`, `anthropic`, `local`) sağlayıcıyı, `LLM_MODEL` modeli, `LLM_BASE_URL` sunucu adresini değiştirir. Ollama ve vLLM gibi OpenAI uyumlu sunucular da `LLM_BASE_URL` ile bağlanabilir, ama yalnızca LM Studio denendi.

## Kullanım

```powershell
python ask.py --db data/ecommerce_dev.db --question "Mart ayında kaç sipariş verildi?"
```

```powershell
python ask.py --db data/ecommerce_dev.db --batch data/sample_questions.json --out results.json
```

```powershell
python ask.py --db data/ecommerce_dev.db
```

Üçüncü komut sohbet açar; "peki ya Nisan?" gibi devam soruları önceki sorulara bağlanır. `--verbose` her cevapta çalışan SQL'i, süreyi, token sayısını ve tahmini maliyeti gösterir.

Toplu çalıştırmanın çıktısı `id, question, sql, rows, answer` alanlarını taşır. Reddedilen ya da netleştirme istenen sorularda `sql` ve `rows` boştur (`null`). Ondalıklı sayılar iki basamağa yuvarlanır. Dosya her sorudan sonra yazıldığı için yarıda kesilen çalışma biten cevapları kaybetmez.

## Gizli test için model

`qwen/qwen3.6-35b-a3b` (Q4_K_M), LM Studio üzerinden, yukarıdaki üç komutla. Raporlanan doğruluk bu modele ait. Sıcaklık 0, düşünme modu kapalı; bu ayarlar kodda.

Model ekran kartına sığmak zorunda değil: ölçümler 8 GB ekran kartı belleği ve 40 GB RAM'i olan bir dizüstünde yapıldı. Bellek buna yetmiyorsa `GEMINI_API_KEY` tanımlamak yeterli, kod `gemini-3.8-flash` kullanır. O yolun doğruluğu ölçülmedi.

## Nasıl çalışır

```mermaid
flowchart TB
    S[Soru] --> P[Prompt<br/>görünümler, kurallar,<br/>en benzer 4 örnek]
    P --> M[Model<br/>JSON plan]
    M --> V[(SQLite<br/>salt okunur)]
    V --> D[Denetim]
    D --> C[Cevap<br/>sayılar sonuçtan yazılır]
    V -. SQL hatası .-> P
    D -. eksik koşul .-> P
```

1. Sistem prompt'u sekiz görünümü, hesap kurallarını ve verinin kısa profilini (dönem, kategoriler, şehirler, kuponlar) anlatır. Soruya en çok benzeyen dört örnek eklenir.
2. Model tek bir JSON döner: ne yapılacağı (sorgula, netleştir, reddet, veri yok), istenen sütunlar, SQL, yer tutuculu cevap cümlesi ve varsayımlar.
3. Sorgunun başına, kullandığı görünümlerin tanımı CTE olarak eklenir ve sorgu korumalı bağlantıda çalışır. Raporlanan `sql` çalışan sorgunun kendisidir, düz `sqlite3` ile de aynı sonucu verir.
4. Denetim, hata vermeden yanlış sayı döndüren sorguları iki yönde arar: soruda geçip sorguda olmayan koşul (yıl, şehir, kategori, silinmiş müşteri) ve sorguda olup soruda geçmeyen koşul (yıl, iade, satıştaki ürün). Ayrıca satır çoğaltan bağlantı, sipariş yerine sipariş kalemini sayan `COUNT`, aynı adlı kişileri birleştiren toplam, sorulmayan sütun gibi bilinen kalıplara bakar.
5. SQLite'ın hata metni ya da denetimin bulduğu eksik modele geri gönderilir. En fazla üç deneme yapılır.
6. Cevaptaki sayıları kod yazar. Model sonuç satırlarını görmez; sohbette de yalnızca önceki soruları alır, önceki cevapları almaz.

| Dosya | Görevi |
|---|---|
| `ask.py` | Komut satırı: tek soru, toplu çalıştırma, sohbet |
| `nl2sql/semantic.py` | İş kurallarını taşıyan görünümler, şehir yazımı, Türkçe arama, veri profili |
| `nl2sql/prompt.py`, `examples.json` | Sistem prompt'u, yanıt şeması, örnekler ve benzer örnek seçimi |
| `nl2sql/llm.py` | Gemini, Claude ve OpenAI uyumlu sunucu istemcileri |
| `nl2sql/assistant.py` | Akış ve düzeltme döngüsü |
| `nl2sql/review.py` | Hata vermeden yanlış sayı döndüren sorgular için denetimler |
| `nl2sql/database.py` | Korumalı bağlantı ve sınırlar |
| `nl2sql/answer.py` | Cevap metni, Türkçe sayı ve tarih biçimi |
| `eval/` | Test soruları, ikinci veritabanını üreten betik, ölçüm betiği, sonuçlar |
| `tests/` | Otomatik testler |

## Tercihler ve nedenleri

| Karar | Neden | Bedeli |
|---|---|---|
| İş kuralları prompt'ta değil görünümlerde | "İptal ciroya girmez", "aylar Türkiye saatine göre" gibi kurallar her sorguda yeniden yazılmaz, unutulamaz, test edilebilir | Görünümlerin kapsamadığı soru yanıtlanamaz; yeni bir ihtiyaç yeni sütun ya da görünüm demek |
| Görünümler veritabanında oluşturulmaz, sorgunun başına CTE olarak eklenir | Dosyaya hiçbir şey yazılmaz, farklı bir veritabanında hazırlık gerekmez, raporlanan SQL tek başına çalışır | Raporlanan SQL uzun |
| Model sonuç satırlarını görmez | Sayı uyduramaz, müşteri kayıtları sağlayıcıya gitmez, ürün açıklaması gibi serbest metinler modele talimat veremez, çoğu soruya tek çağrı yeter | Cevap cümlesi kalıplı, sonucu yorumlamaz |
| Koruma veritabanı bağlantısında | Prompt aşılsa da yazma, ham tablo ve e-posta okuma SQLite tarafından reddedilir | İzin listesinde olmayan zararsız fonksiyonlar da reddedilir |
| Örnek seçimi karakter üçlüleriyle (TF-IDF) | Türkçe eklere dayanıklı, 31 örnek için embedding modeli ve ek bağımlılık gerekmez | Eş anlamlıları tanımaz |
| Soruya göre şema seçimi yok | Sekiz görünümün anlatımı kısa. Sabit prompt sağlayıcı önbelleğinden yararlanır, yanlış görünüm seçme riski oluşmaz | Tablo sayısı arttığında gerekir ([tasarım notu](docs/TASARIM_NOTU.md)) |
| LangChain benzeri çatı yok | Akış tek dosyada ve yaklaşık 200 satır, her adım okunup test edilebiliyor | Yeni sağlayıcı istemcisi elle yazılır |

İlk kararın etkisi ölçüldü. Sipariş sayısı düzeltmesinden önceki kodla, aynı 29 soruda tam sürüm 28, örnek sorular çıkarılınca 25, görünümler de çıkarılınca 18 doğru yanıt verdi ([karşılaştırma](docs/DEGERLENDIRME.md#karşılaştırma)).

## Güvenlik

| Girişim | Durduran katman |
|---|---|
| `DELETE`, `UPDATE`, `DROP`, `CREATE` | `mode=ro` bağlantı, `query_only`, SQLite authorizer |
| `ATTACH`, `PRAGMA` | Authorizer. `mode=ro` bu ikisine izin veriyor, bu yüzden tek başına yetmiyor |
| `customers.email` okuma, süzme, alt sorgu | Authorizer. Ayrıca metin hücrelerindeki e-posta kalıpları maskelenir |
| Kuralları atlamak için ham tabloyu okuma | SQL önce, yalnızca görünümleri içeren boş bir veritabanında derlenir. Ham tablolar orada yoktur |
| Görünüm adını taklit eden CTE (`WITH v_sales AS (SELECT ... FROM orders)`) | Aynı denetim. Authorizer okumayı CTE adından tanıdığı için buna tek başına yetmiyordu |
| Uzun ya da büyük sorgu | 5 saniye, 500 satır, hücre başına 100 KB, 50 KB SQL |
| Ürün açıklamasına gizlenmiş talimat | Satırlar modele gitmediği için modele ulaşmaz. Veritabanından prompt'a yalnızca kategori, şehir, kupon, sipariş durumu ve iade nedeni adları girer |

Authorizer izin listesiyle çalışır: listede olmayan her işlem ve fonksiyon reddedilir. Yazma ve e-posta girişiminde yeniden deneme yapılmaz, kullanıcıya nedeni söylenir.

## Varsayımlar

- "Bugün", verideki son sipariş günüdür (31 Aralık 2025). Bilgisayarın saati kullanılmaz.
- Yılı söylenmeyen ay 2025'e aittir; başka bir veritabanında siparişlerin çoğunun verildiği yıl alınır. Hiç dönem söylenmeyen soruda verinin tamamı kullanılır.
- Sipariş sayısına iptal edilenler dahildir ve cevapta bu yazılır. Örnek dosyadaki V4 sorusunun beklenen cevabı (88) da iptal edilmiş siparişi "sipariş vermek" saymayı gerektiriyor.
- Ciroyla birlikte sorulan sipariş sayısı, o ciroyu oluşturan siparişlerdir: iptaller girmez. Böylece ciro, sipariş sayısı ve ortalama sepet birbirini tutar. Model bazen iptalleri de sayıyor; hangisinin geçerli olduğu cevapta yazar.
- Bir dönemin net cirosunda iade, iadenin yapıldığı tarihe değil satışın yapıldığı döneme yazılır.
- `signup_date` ve `return_date` saat taşımadığı için yerel gün kabul edilir, yalnızca `order_ts` üç saat ileri alınır.
- Kategori filtresi alt kategorileri de kapsar. Kırılımda "ana kategori" denmedikçe ürünün doğrudan bağlı olduğu kategori kullanılır.
- "En çok satan" adede, "en iyi müşteri" ciroya göre sıralanır. Böyle bir seçim yapıldığında cevapta yazılır.
- Aynı adı taşıyan müşteriler ayrı satırlarda gösterilir.

## Bilinen eksikler

- Doğruluk tek modelle ölçüldü. Gemini ve Claude istemcileri gerçek serviste denenmedi, maliyet rakamları liste fiyatından hesaplanan tahmindir.
- Hata vermeden yanlış yorumlanan sorgu hâlâ çıkabilir. Denetimler yalnızca daha önce karşılaşılan kalıpları arıyor. Sipariş sayısındaki hatayı test seti değil elle deneme gösterdi ([ayrıntısı](docs/DEGERLENDIRME.md#ölçümün-kaçırdığı-hata)).
- Sıcaklık 0 olsa da yerel sunucu aynı soruya her seferinde aynı SQL'i yazmıyor, tek tek sorularda sonuç değişebiliyor.
- Varsayım cümlelerini model yazıyor ve bazen sorgusunu tam anlatmıyor. Yalnızca iptal edilen siparişlerle ilgili notu kod yazıyor: sorguyu iptaller gizlenmiş halde de çalıştırıp sonuçları karşılaştırıyor.
- Kullanıcının soruya yazdığı müşteri adı modele gider. Bulut modeli kullanılacaksa bu ayrıca ele alınmalı.
- Şehir düzeltmesi Türkçe karakter, harf büyüklüğü ve boşluk farklarını giderir; "Istnbul" gibi harf hatalarını birleştirmez.
- Sohbette model önceki cevapları görmediği için "ilk sıradakinin iadesi ne kadar?" gibi sorularda o sonucu yeniden hesaplaması gerekir. Web arayüzü yok.
- E-posta geçen sorularda cevap güvenli ama kusurlu olabiliyor: yanında istenen ad listesi de reddedilebiliyor ya da adreslerin veritabanında hiç olmadığı söylenebiliyor.
- Yerel model yavaş: yukarıdaki dizüstünde bir soru ortanca 17 saniye, düzeltme gerekirse yaklaşık bir dakika sürüyor.

## Test ve ölçüm

Testler model ya da anahtar gerektirmez. Her gönderimde GitHub Actions'ta Linux ve Windows üzerinde Python 3.11, 3.12, 3.13 ve 3.14 ile de çalışır.

```powershell
pip install -r requirements-dev.txt
```

```powershell
python -m pytest
```

Depoda yalnızca verilen veritabanı var. İkinci test veritabanı sabit bir tohumla üretilir, her seferinde aynı veriyi verir:

```powershell
python eval/make_shadow_db.py --source data/ecommerce_dev.db --out eval/shadow.db
```

Doğruluk ölçümü seçili modelle çalışır. Bu komut ayrılmış 21 soruyu ikinci veritabanında sorar (rapordaki 22 sorunun biri ölçümden sonra geliştirme grubuna taşındı):

```powershell
python eval/run_eval.py --db eval/shadow.db --split holdout --out sonuc.json
```

`--split all` 137 sorunun tamamını sorar, yerel modelle yaklaşık 45 dakika sürer. Rapordaki çalıştırmaların bütün cevapları ve SQL'leri [eval/results/](eval/results) klasöründe.
