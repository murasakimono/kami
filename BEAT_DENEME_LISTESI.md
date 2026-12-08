# Kami Beat — B1–B8 deneme listesi

Test kurulumu: `build_out\Kami-Setup-2.7.0.exe` (GitHub'a yayınlanmadı).
Her maddeyi dene, `[x]` ile işaretle; sorun varsa altına bir satır yaz (ne yaptın → ne oldu). Ekran görüntüsü/kayıt varsa adını yaz.

Kısaltmalar: **sağ tık** = zaman çizelgesinde klip/kelime/bölgeye sağ tık. **Geri al** = Ctrl+Z ya da Claude'dan `kb_undo`.

> Not: Bu özelliklerin çoğunun arayüzü gerçek pencerede hiç görülmedi (yalnız testler ve gerçek seslerle ölçüm). Görsel hata, kayan buton, açılmayan panel çıkması normal — hepsini yaz.

---

## 0. Kurulum ve genel
- [ ] Kurulum 2.6.1'in üstüne sorunsuz kuruluyor, ayarlar/projeler duruyor.
- [ ] Kami Beat açılıyor, eski proje (24.11 projesi) açılıyor, çalıyor.
- [ ] Kami Oda: arkadaşların sesi iki kulaktan geliyor (sol-only düzeldi mi).

## B1 — Claude bağlantısı (MCP)
- [ ] Ayarlar > "Claude bağlantısı" kartı görünüyor; Kami Beat'i Claude Desktop'a ekliyor.
- [ ] Claude Desktop'tan "projeyi aç / analiz et" dediğinde cevap geliyor.
- [ ] Claude bir değişiklik yapınca Kami penceresinde "Claude: …" bildirimi çıkıyor, değişiklik anında görünüyor.
- [ ] Claude'un yaptığı değişiklik tek Ctrl+Z ile geri alınıyor.

## B2 — Gerçek VST önayarları
- [ ] Vokal kanalına bir tarz önayarı (ör. rap / drill / hyperpop) uygula: VST'ler yükleniyor, atlanan eklenti yok.
- [ ] Önayardan sonra vokal seviyesi beat'e göre aşırı yükselip/kısılmıyor.
- [ ] Graillon "bu bilgisayarda yüklenemiyor" rozetiyle görünüyor (yüklenemediği biliniyor).
- [ ] Delay'li önayarda yankı her çalışta duyuluyor (yarısında kaybolmuyor).
- [ ] Kulak: tarzlar kulağa doğru mu (hangisi kötü, yaz).

## B3 — Kelimeler, comping, sözle düzenleme
- [ ] Kelimeler paneli açılıyor; Whisper kelimeleri sözlerle eşleşiyor.
- [ ] Sözleri kendin oturt: çalarken **T** ile dokunarak satır zamanı ver; elle zaman korunuyor.
- [ ] Kelime sınırını sürükle → kayıyor, yeniden transkriptte bozulmuyor.
- [ ] Birden fazla take'le "Akıllı comp" → kelime kelime en iyi take seçiliyor, gerekçe görünüyor.
- [ ] Kelimeye sağ tık: sil / taşı / kopyala / double / adlib kanalına / yankı at (throw).
- [ ] Throw'un yankısı yalnız o kelimede patlıyor.

## B4 — Ton ve zamanlama düzeltme
- [ ] "Ton & Zamanlama" paneli: notalar görünüyor.
- [ ] Önayarlar Doğal / Sıkı / Robot: duyulur fark var, cızırtı/robot sesi yok (Robot hariç).
- [ ] Notayı sürükle / çift tık / sağ tık ile elle düzelt.
- [ ] Gam seçici; proje tonu değişince gam otomatik eşleniyor.
- [ ] "Ritme oturt": erken/geç işaretleri, düzeltme sonrası kelimeler yerinde.

## B5 — Master, çıktılar, bus, referans vokal, sürümler, yedek
- [ ] Master paneli: platform seç (Spotify / Apple / TikTok…), rapor "Spotify x dB kısar" gibi mantıklı.
- [ ] Referansa göre master (ör. Miras): A/B seviye eşit, kulağa referansa yakın.
- [ ] Çıktılar: tam / enstrümantal / akapella / TV track / stem zip / TikTok kesiti — her biri açılıyor, doğru.
- [ ] Bus efekt rafı: bus'a efekt ekle, solo dinle.
- [ ] "Bu şarkıdaki vokal gibi": referans şarkı seç → UVR ayırıyor → zincir kuruluyor; kulağa yakın mı.
- [ ] Sürüm geçmişi: otomatik sürümler var, Dinle A/B, Geri dön çalışıyor.
- [ ] Bulut yedeği: Google Drive klasörü bulunuyor, yedek alınıyor, geri yükleme çalışıyor.
- [ ] BPM değişince senkronlu delay'ler yeni tempoya kilitleniyor.

## B6 — Hızlı önizleme, taşıma, bölümler, formant, beat ton/tempo, etiket, bitir
- [ ] Efektli önizleme hemen başlıyor ("işleniyor 1/3"), parça eklerinde tık/kesinti duyulmuyor.
- [ ] Klibi dikey sürükleyip başka kanala taşı; sağ tık "Kanala taşı".
- [ ] Bölüm kenarını sürükle (ölçüye yapışıyor, Alt ile serbest).
- [ ] Formant kaydır (klip ve kanal): ses kalınlaşıyor/inceliyor, perde aynı kalıyor.
- [ ] Beat tonunu/temposunu değiştir: bölümler, döngüler, otomasyon orantılı kayıyor; vokal uyarısı çıkıyor.
- [ ] Uzun beat'te tempo değişince sona doğru kayma yok.
- [ ] Yapımcı etiketi tara → aday doğru yerde mi (NF beatinde 0:13 civarı); sil / kıs uygula.
- [ ] "Şarkıyı bitir": kontrol listesi mantıklı; master hedefi sorulmuyorsa soruyor.

## B7 — Koç raporu
- [ ] Kayıttan sonra Koç kartı çıkıyor (katman kayıtlarında çıkmıyor).
- [ ] Tam rapor: satıra tıklayınca oraya gidiyor.
- [ ] Öneriler mantıklı (gürültü, seviye, satır sonu düşüşü); yanıltıcı ritim önerisi yok.
- [ ] Ayar "Kayıttan sonra Koç kartını göster" kapatılınca çıkmıyor.

## B8a — Mashup, sample çevirme, chop pedi, drop araçları
- [ ] Mashup: şarkı ekle → BPM/ton bulunuyor, projeye eşleniyor, ilk ölçü başı ızgaraya oturuyor.
- [ ] Tempo belirsiz şarkıda (ör. NF beati) "Tempo belirsiz" uyarısı çıkıyor; katman panelinde "Gerçek BPM" seçince eşleme doğru.
- [ ] Mashup'ta yalnız vokal / yalnız enstrüman seçimi çalışıyor.
- [ ] Sample çevirme asistanı: döngü adayları anlamlı mı.
- [ ] Chop pedi (4×4): klavyeyle çal, dilim ters/perde/kazanç, kaydet → kuantize klipler.
- [ ] Drop araçları (sağ tık): filtre süpürmesi, pompa, break, riser/impact, saturasyon.
- [ ] Ped tuşuna basınca gecikme hissediliyor mu (yaz: az / çok).

## B8b — Eğlence stüdyosu
- [ ] Bölge/kelime sağ tık > Efektler: stutter, kelime tekrarı, ters adlib, tape stop.
- [ ] Meme ses paleti: sürükle-bırak, önizleme, CC0 arama.
- [ ] Komik efektler: cırtlak, dev/fry, robot, sarhoş — her biri kulağa doğru mu.
- [ ] Tarz dönüştür: drill / hyperpop / slowed+reverb planı gösteriliyor, uygula → tempo/ton/zincir değişiyor, Geri al çalışıyor.

---

## Bilinen eksikler (hata olarak yazmana gerek yok)
- Tam şarkıda BPM bazen 3'lü akrabasını buluyor (165 yerine 110) → artık "belirsiz" diye işaretleniyor, sen seçiyorsun.
- Mashup katmanı proje temposu sonradan değişince kendiliğinden yeniden eşlenmiyor.
- Comp'lu destede sil/taşı yok ("önce Düzleştir").
- Pedde perde önizlemesi süreyi değiştirir, render değiştirmez (önizleme ≠ render).
- Koç raporunda ritim bazen "ızgaraya oturmuyor" diyor (ızgara kökeni sorunu açık).
- Soğuk açılışta ilk VST önizlemesi ~2 sn.

## Notlar
(buraya yaz)
