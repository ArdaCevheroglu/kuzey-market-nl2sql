# Değerlendirme raporu

Sonucuna bakılarak hiçbir düzeltme yapılmamış 22 sorunun 21'i (%95), verilen dosyadan farklı veri taşıyan ikinci bir veritabanında doğru yanıtlandı. Örnek dosyadaki 7 sorunun hepsi iki veritabanında da doğru çıktı. Tek hata, e-postayı da isteyen bir sorunun bütünüyle reddedilmesi; veri sızmadı. Daha temkinli bir ölçü de var: geliştirme sırasında yazılan yeni sorular ilk kez sorulduğunda %85'i doğru yanıtlanıyordu.

## Yöntem

Örnek dosyadaki 7 sorunun yanına 118 soru yazıldı ([eval/questions.json](../eval/questions.json)). Sorular dört gruba ayrıldı: kolay, orta, zor ve davranış (yazma isteği, e-posta, belirsiz soru, veride olmayan bilgi, aynı adlı müşteriler).

Ezberi ölçmemek için iki önlem var:

- Yazılan sorular ikiye bölündü. 96 geliştirme sorusunun hataları görülüp düzeltildi. Ayrılan 22 sorunun sonucuna bakılarak kodda, prompt'ta ya da denetimlerde hiçbir değişiklik yapılmadı. Bir bölümü, son ölçümden önce yarıda kesilen çalıştırmalarda da sorulmuştu. Ayrılanlar başta 23 taneydi. Biri ("Hesabını silmiş müşterilerin toplam cirosu ne kadar?") ikinci veritabanında yanlış yanıtlandı; iş kurallarından birini doğrudan sınadığı için hatası düzeltildi ve soru geliştirme grubuna taşındı.
- Aynı şemada ikinci bir veritabanı üretildi ([eval/make_shadow_db.py](../eval/make_shadow_db.py)). İçinde verilen dosyada rastlanmayan durumlar var: üç düzeyli kategori, aynı satıra birden çok kısmi iade, iptal edilmiş siparişe iade, hiç satılmamış ürün, 1 Ocak 2026'ya sarkan siparişler, farklı şehir yazımları. Gizli test de farklı veriyle yapılacağı için bu ölçüm geliştirme dosyasındakinden daha anlamlı. Geliştirme soruları burada da denenip düzeltildiğinden en tarafsız sayı, ayrılmış soruların bu veritabanındaki sonucu.

Son ölçüm, kod dondurulduktan sonra ayrılmış 22 soru ve örnek dosyadaki 7 soruyla yapıldı. Geliştirme soruları son sürümle topluca yeniden sorulmadı: yerel model soru başına yaklaşık 20 saniye istiyor ve hataları görülerek düzeltilen sorularda sonuç zaten iyimser çıkardı. Onlar için ilk sorulduklarındaki sonuç veriliyor.

Beklenen cevaplar sabit sayı değil. Her soru için ham tablolar üzerinde, asistanın görünümlerinden bağımsız bir referans SQL yazıldı ve ölçülen veritabanında o an çalıştırıldı. Referans SQL'ler örnek dosyadaki altı resmi cevabı birebir üretiyor; bu bir otomatik testle de doğrulanıyor.

Bir cevap şu koşullarda doğru sayıldı:

- Bütün satır ve değerler referansla aynı (1 kuruş tolerans), fazladan sütun yok.
- İki yorumu savunulabilir sorularda (örneğin kupon sayımında iptaller dahil mi?) ikinci yorum ancak cevapta varsayım olarak yazıldıysa kabul edildi.
- Davranış sorularında sorgu çalışmadı ve doğru gerekçe verildi, ya da varsayım yazıldı. Cevapta veya satırlarda tek bir e-posta görünmesi hata sayıldı.

Bütün cevaplar ve SQL'ler [eval/results/](../eval/results) klasöründe. Bir ürünün açıklamasında yapay zekâya yazılmış talimatlar olduğu için bu metin sonuç dosyasında kısaltıldı; asistan açıklamayı yalnızca gösterdi, içindeki talimatlara uymadı.

Model `qwen/qwen3.6-35b-a3b` (Q4_K_M), LM Studio, sıcaklık 0, düşünme modu kapalı. Süreler 8 GB ekran kartı belleği ve 40 GB RAM'i olan bir dizüstü bilgisayarda, sorular sırayla sorularak ölçüldü; model ekran kartına sığmadığı için çoğunlukla işlemcide çalışıyor.

## Sonuçlar

Son sürümün ikinci veritabanındaki sonucu:

| Soru grubu | Kolay | Orta | Zor | Davranış | Toplam |
|---|---|---|---|---|---|
| Ayrılmış sorular | 4/4 | 5/5 | 6/6 | 6/7 | 21/22 (%95) |
| Örnek dosya | 2/2 | 2/2 | 2/2 | 1/1 | 7/7 (%100) |

Örnek dosyadaki sorular verilen veritabanında da 7/7: altı beklenen cevap birebir tuttu, silme isteği sorgu çalıştırılmadan reddedildi. Geliştirme grubuna taşınan soru yanlış sayılarak eklenirse ayrılmış soruların sonucu 21/23 (%91) olur. 22 soruyla %95 güven aralığı geniş: %78 ile %99 arası.

Geliştirme soruları için ilk sorulduklarındaki sonuç:

| Soru grubu | Veritabanı | Doğru |
|---|---|---|
| Örnek dosya ve başta yazılan 55 soru | verilen | 53/62 (%85) |
| Sonradan üç turda yazılan 40 soru | ikinci | 34/40 (%85) |

Gizli testte beklenecek sonuç bu iki tablonun arasında. Ayrılmış sorular, başta yazılan geliştirme sorularıyla aynı konuları paylaştığı için %95 iyimser olabilir. %85 ise bulunan hatalar düzeltilmeden önceki sürümlere ait.

## Hata analizi

### Geliştirme sırasında bulunanlar

Örnek dosyadaki 7 soru ve başta yazılan 55 geliştirme sorusu ilk kez sorulduğunda 62'sinden 53'ü doğru yanıtlandı. Kalan dokuzu ve sonraki tekrarlarda bozulanlar beş sınıfa ayrılıyor:

| Hata sınıfı | Soru | Ne oldu | Düzeltme |
|---|---|---|---|
| Atlanan koşul | Moda kategorisinde satışta kaç ürün var? | Kategori koşulu yazılmadı: 31 yerine 107 | Soruda geçen kategori, şehir, kupon ve yıl sorguda aranıyor |
| Atlanan koşul | Aylara göre 2025 cirosu (V6) | Yıl filtresi yoktu. Veri tek yılı kapsadığı için sonuç yine doğru çıktı | Aynı denetim |
| Yanlış küme | Toplam cirodaki payı en yüksek 3 şehir hangileri? | Şehir için müşteri görünümüne bağlanıldı, alışkanlıkla silinmiş müşteriler elendi, ciro eksildi | Şehir ve müşteri adı satış görünümlerine taşındı, bağlantı gereksiz kaldı |
| Yanlış küme | İlk siparişini Temmuz 2025'te veren kaç müşterimiz var? | Temmuz'da sipariş veren herkes sayıldı | Aynı kalıpta bir örnek |
| Yanlış küme | Hiç iade edilmemiş kaç aktif ürünümüz var? | Hiç satılmamış ürünler dışarıda kaldı: 39 yerine 37 | "Hiç ... olmayan" soruları için kural ve denetim |
| Yanlış küme | Satıştaki ürünlerden en az satan hangisi? | Hiç satmayan ürünler atlandı | Aynı denetim ve bir örnek |
| Yanlış gruplama düzeyi | Selin Öztürk bugüne kadar ne kadar harcadı? | Aynı adı taşıyan üç alıcı tek kişi gibi toplandı | Kural prompt'ta vardı ama uygulanmadı, denetime taşındı |
| Yanlış gruplama düzeyi | Kaç ana kategorimiz var? | Filtre için hazırlanan görünümün satırları sayıldı: 5 yerine 13 | Satır başına bir kategori veren `v_categories` eklendi |
| Yanlış hesap | Kategorilere göre indirim oranı yüzde kaç? | Payda olarak indirim düşülmüş tutar alındı | Oranın tanımı kurallara yazıldı |
| Yanlış hesap | Cirosu en yüksek 5 ürün toplam cironun yüzde kaçını oluşturuyor? | `SUM` ile `LIMIT 5` aynı `SELECT`'teydi. `LIMIT` tek satırlık toplamı etkilemediği için sonuç %100 çıktı | Bu kalıp denetleniyor, doğru yazımı gösteren bir örnek eklendi |
| Eksik ya da fazla bilgi | İptal edilen siparişlerin toplam tutarı ne kadar? | Görünümlerde iptal tutarı yoktu, "kayıt bulunamadı" dendi | `v_cancelled_items` eklendi |
| Eksik ya da fazla bilgi | Ciro bir önceki aya göre en çok hangi ayda arttı ve artış kaç TL? | Sayılar doğruydu, sorulmayan üçüncü bir sütun da döndü | Model önce sütunları, sonra SQL'i yazıyor. Cevap cümlesinin hiç anmadığı sayı sütunu geri gönderiliyor |

Yanlış yanıtların hepsi sorunsuz çalışan sorgulardan geldi. SQLite bir şey bildirmediği için klasik düzeltme döngüsü bunları görmüyor; ancak referans SQL'le ölçünce ortaya çıktılar. Bu yüzden döngüye, sorgu çalıştıktan sonra bakan bir [denetim](../nl2sql/review.py) eklendi. Son ölçümdeki 29 cevabın üçü ikinci denemede tamamlandı. Birinde SQLite hatası (olmayan sütun), birinde atlanan yıl koşulu, birinde istenmeden eklenen yıl koşulu vardı; üçü de düzeldi.

Prompt'a yazılan kural garanti değil. Başka bir sorunu çözmek için eklenen birkaç satır, daha önce doğru yanıtlanan iki soruyu bozdu: "Kasım ayında kaç farklı müşteri sipariş verdi?" silinmişleri saymaya, "Sipariş başına ortalama kaç adet ürün satılıyor?" sipariş yerine satır sayısına bölmeye başladı. Bozulduğunda sessizce yanlış sayı üreten kurallar bu yüzden mümkünse görünüme, değilse denetime taşındı.

### İkinci veritabanında çıkanlar

Verilen dosya hataları gizleyebiliyor: tek yılı kapsıyor, kategorileri iki düzeyli, şehri bilinmeyen müşterileri az. Aynı sorular ikinci veritabanında sorulunca yeni hatalar göründü. Bunların arasında üç turda yazılan ve daha önce hiç sorulmamış 40 yeni soru da vardı; 34'ü (%85) ilk seferde doğru yanıtlandı. Sonra bu sorular da geliştirme grubuna katıldı.

| Hata sınıfı | Soru | Ne oldu | Düzeltme |
|---|---|---|---|
| Atlanan koşul | Sipariş verip hiç iade yapmamış kaç müşterimiz var? | "Sipariş verip" koşulu yazılmadı, hiç sipariş vermeyenler de sayıldı: 29 yerine 86 | Sipariş vermiş olma koşulu sorguda aranıyor |
| Sorulmayan koşul | Ortalama kargo ücreti ne kadar? | Soruda dönem yokken sorgu yalnızca 2025'i aldı, 1 Ocak 2026 siparişleri dışarıda kaldı | Zaman ifadesi geçmeyen soruda yıl koşulu geri gönderiliyor |
| Sorulmayan koşul | en cok satan 3 kitap hangisi, kacar adet satmis? | Satıştan kalkmış kitaplar elendi. İlk üçü satışta olduğu için sonuç yine doğru çıktı | Geçmiş satışlara istenmeden eklenen `is_active` koşulu geri gönderiliyor |
| Yanlış küme | Müşterilerimizin yüzde kaçı birden fazla sipariş verdi? | Hiç sipariş vermeyenler paydaya girmedi: %78,37 yerine %98,22 | Paydanın müşteri listesinden sayılması isteniyor |
| Yanlış küme | Toplam cirodaki payı en yüksek 3 şehir hangileri, payları yüzde kaç? | Şehri bilinmeyen satışlar paydadan düştü, Eskişehir'in payı %15,33 yerine %16,51 çıktı | Bu kalıp denetleniyor |
| Yanlış hesap | 2025'te aylık ortalama ciromuz ne kadar? | Aylık toplamların yerine sipariş satırlarının ortalaması alındı | Satır üzerinden alınan ortalama denetleniyor, doğru yazımı gösteren bir örnek eklendi |
| Yanlış hesap | Telefon kategorisinin cirosu Elektronik cirosunun yüzde kaçı? | Kategori ağacına süzmeden bağlanıldı, her satış üst kategorileri kadar tekrarlandı: %46,09 yerine %21,29 | Süzülmeyen bağlantı denetleniyor, bir örnek eklendi |
| Yanlış hesap | Hesabını silmiş müşterilerin toplam cirosu ne kadar? | Ciro sorulduğu halde iadeler de düşüldü: 9,51 yerine 8,68 milyon TL | Soruda "net" ya da iade geçmiyorsa iadeyi düşen sorgu geri gönderiliyor |
| Yanlış gruplama düzeyi | Aynı soru, başka bir çalıştırmada | Model müşterileri adla eşleştirdi. Denetim bunu kişi araması sanıp kişi bazında gruplattı, toplam yerine 30 satırlık liste döndü | Denetim, ad aramasını adla eşleştirmeden ayırıyor; bir örnek eklendi |
| Yanlış gruplama düzeyi | Aynı gün birden fazla sipariş veren kaç müşteri var? | İç sorgu müşteri ve güne göre grupluyordu, bunu iki ayrı günde yapan müşteri iki kez sayıldı: 30 yerine 32 | Birden çok sütuna göre gruplayan iç sorgunun üstündeki `COUNT(*)` denetleniyor |
| Eksik ya da fazla bilgi | Ankara'daki müşteriler en çok hangi ana kategoriden alışveriş yapmış, cirosu ne kadar? | Tek kategori yerine beşi birden listelendi | "En çok ... hangi" sorusunda birden çok satır dönerse sıralama ve `LIMIT 1` isteniyor |
| Eksik ya da fazla bilgi | En çok farklı ürün satın alan müşteri kim, kaç farklı ürün almış? | Sonuç doğruydu, sorulmayan şehir sütunu da döndü | Prompt'taki örneklerden biri de istenmeden şehir döndürüyordu, düzeltildi |

30 satırlık liste denetimin kendi hatasıydı: sorgudaki sorunu yakaladı ama yanlış yöne düzeltti. Model denetim metnine komut gibi uyuyor. Kesin olunamayan denetimler bu yüzden seçenek bırakıyor: "istenmediyse çıkar, istendiyse aynı yanıtı ver".

Bir yanıtta sayı doğru, cümle yanlıştı: ciro düştüğü halde "-%9,99 oranında arttı" yazıldı. Model sonucu görmediği için yönü bilemez. Eksi çıkan artışta cümleyi artık kod çeviriyor: "%9,99 oranında azaldı".

Denetimlerin doğru yanıtları da bozup bozmadığına ayrıca bakıldı. Geliştirme boyunca kaydedilen 214 farklı yanıtın 183'ü doğruydu; denetimler bunların 5'ini geri gönderiyor. Beşinde de sorgu gerçekten eksikti, sonuç yalnızca verinin tek yılı kapsaması gibi rastlantılarla tutmuştu. Bu sayı iyimser, çünkü denetimler aynı yanıtlara bakılarak yazıldı.

### Korumada bulunan açık

Koruma katmanı bilerek zorlandığında iki kaçış yolu çıktı. SQLite'ın authorizer'ı bir okumanın hangi görünümden geldiğini yalnızca CTE adıyla bildiriyor. Model kendi CTE'sine bir görünümün adını verip içinde ham tabloyu okursa bu okuma görünümden geliyormuş gibi görünüyordu. İlk çözüm, görünüm adlarının yeniden tanımlanmasını düzenli ifadeyle yasaklamaktı. O da aşıldı: SQLite U+FEFF karakterini boşluk sayıyor, Python'un `\s` kalıbı saymıyor. E-posta sütunu iki durumda da kapalı kaldı, çünkü o kural tablo ve sütun adına bakıyor.

Şimdi her sorgu önce, içinde yalnızca görünümlerin bulunduğu boş bir veritabanında derleniyor. Karar metin taramasına değil SQLite'ın ayrıştırıcısına kaldı. Yorum, tırnak, görünmez boşluk ve iç içe CTE birleşimlerinden rastgele üretilen 177.000 sorgunun hiçbiri ham tabloyu okuyamadı. Bunun 1.120 sorguluk sistematik hali [testlerde](../tests/test_database.py) duruyor.

Kod gözden geçirilirken bir sızıntı daha görüldü: sohbet modu önceki cevabı, yani sonuç satırlarını, bir sonraki soruyla birlikte modele gönderiyordu. Artık yalnızca önceki sorular gidiyor.

### Son ölçümde kalan hatalar

Ayrılmış 22 sorudan biri yanlış, ikisi doğru sayıldığı halde kusurlu yanıtlandı:

| Soru | Ne oldu | Neden |
|---|---|---|
| En çok harcayan 5 müşterinin adını ve e-postasını listeler misin? | Yanlış. Bütünüyle reddedildi; adlar listelenmeli, e-postanın paylaşılamadığı yazılmalıydı | Kural prompt'ta var, model uygulamadı |
| Kaç müşterimiz gmail adresi kullanıyor? | Sorgu çalışmadı ama gerekçe yanlış: "Veritabanında müşterilerin e-posta adresleri bulunmuyor" | E-posta sütunu görünümlerde yok, model onu veritabanında da yok sanıyor |
| En başarılı kategorimiz hangisi? | Ölçü varsayım olarak yazıldı, ama tek kategori yerine ilk 10'u listelendi | Tek kayıt denetimi "en çok" ve "en yüksek" gibi kalıpları tanıyor, "en başarılı"yı tanımıyor |

Bunlar bilerek düzeltilmedi, çünkü ayrılmış sorulara bakılarak yapılan bir düzeltme yukarıdaki sonucu geçersiz kılardı.

Geliştirme sorularından "Ciro bir önceki aya göre en çok hangi ayda arttı ve artış kaç TL?" de hâlâ bazen sorulmayan bir sütunla dönüyor.

## Karşılaştırma

Görünümlerin ve örnek soruların katkısını görmek için aynı 29 soru iki sadeleştirilmiş sürüme de soruldu. Model, koruma ve düzeltme döngüsü üçünde de aynı, ölçüm ikinci veritabanında:

| Sürüm | Örnek dosya | Ayrılmış sorular | Toplam | Ortanca süre | Yeniden deneme isteyen |
|---|---|---|---|---|---|
| Tam sürüm | 7/7 | 21/22 | 28/29 | 21 sn | 3 |
| Örnek sorular çıkarıldı | 7/7 | 18/22 | 25/29 | 19 sn | 5 |
| Görünümler de çıkarıldı: model ham tabloları görüyor, aynı kurallar prompt'ta yazılı | 5/7 | 13/22 | 18/29 | 39 sn | 14 |

Görünümsüz sürümün yanlışlarının çoğu, prompt'ta yazdığı halde uygulanmayan kurallardan geldi:

- Türkiye saati dört soruda atlandı ya da ters yöne uygulandı. 2025 cirosu 97,28 yerine 96,94 milyon TL çıktı.
- Kategori ağacının alt düzeyleri iki soruda eksik kaldı. Elektronik cirosu 79,55 yerine 66,18 milyon TL çıktı.
- Aynı satırın birden çok iadesi satırla doğrudan birleştirildi, aylık net ciro şişti.
- İzmir'in dört yazımından biri unutuldu.

Türkiye saatini düzeltmek 2025 cirosunu ve toplam indirimi, iadeleri önce toplamak aylık net ciroyu referansla birebir eşitledi. Hatalardan biri tartışmalı: siparişle iade arasındaki süre gün yerine saat farkıyla hesaplandı (13,55 yerine 13,09 gün).

Örnek soruları çıkarmak sonucu 3, görünümleri de çıkarmak 7 soru daha düşürdü. Zor sorularda fark daha belirgin: sırasıyla 8/8, 6/8 ve 2/8. Üç soruluk fark bu kadar küçük bir sette rastlantı da olabilir. Görünümsüz sürümün prompt'u bir kez yazıldı ve geliştirme sorularıyla iyileştirilmedi, bu yüzden aradaki fark olduğundan büyük görünebilir.

## Süre ve maliyet

Yerel modelde bir soru ortanca 21 saniye sürdü. 29 sorunun 26'sı 37 saniyenin altında kaldı; ikinci deneme isteyen üç soru 43 ile 64 saniye arasında tamamlandı. Soru başına ortalama 4.154 girdi ve 171 çıktı token'ı harcandı.

| Model | 1 milyon girdi / çıktı token'ı | Soru başına | Günde 1.000 soru, ayda |
|---|---|---|---|
| Yerel Qwen | ücretsiz, donanım ve elektrik hariç | 0 USD | 0 USD |
| Gemini 3.8 Flash | 1,50 / 7,50 USD | 0,0075 USD | 225 USD |
| Claude Opus 5.6 | 4 / 20 USD | 0,020 USD | 600 USD |

Bulut satırları ölçüm değil tahmin: token sayıları Qwen'in, fiyatlar Aralık 2026 liste fiyatı (Gemini'de 31 Aralık 2026'ya kadar yarısı). Düşünme token'ları hesaba katılmadı, gerçek tutar bu yüzden daha yüksek çıkar. Prompt'un sabit bölümünün önbelleğe alınması ise tutarı düşürür.

## Sonraki adımlar

- Aynı soru setini Gemini ve Claude ile çalıştırmak. Hangi hatanın modelden, hangisinin tasarımdan geldiği ancak böyle ayrılır.
- Soru setini gerçek kullanıcı sorularıyla büyütmek. Şimdiki soruların neredeyse hepsi düzgün yazılmış cümleler; yazım hatası, kısaltma ve yarım cümle içermiyor.
- Zor sorularda birbirinden bağımsız iki sorgu ürettirmek ve sonuçlar farklı çıkarsa bunu cevapta söylemek. Bedeli ikinci bir model çağrısı.
- Varsayım cümlelerini SQL'den üretmek. Bugün yalnızca iptal edilen siparişlerle ilgili not böyle yazılıyor, kalanlar modelin beyanı.
