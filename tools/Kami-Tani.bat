@echo off
rem Kami Oda baglanti teshisi: "Oda linki acilmiyor" diyen arkadas bunu cift tiklar.
rem Sonuc ekrana yazilir ve panoya kopyalanir; Kami sahibine yapistirip gonderir.
rem Kullanim: Kami-Tani.bat [oda-adresi]   (bos birakilirsa sorar)
setlocal
chcp 65001 >nul
set "KT_HOST=%~1"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$s=Get-Content -LiteralPath '%~f0' -Raw -Encoding UTF8; iex ($s.Substring($s.IndexOf('#PS'+'START')))"
echo.
pause
exit /b

#PSSTART
$ErrorActionPreference = 'SilentlyContinue'
$def = 'kami-oda.kami-metehan.workers.dev'
$h = $env:KT_HOST
if (-not $h) { $h = Read-Host "Oda adresi (bos birakirsan: $def)" }
if (-not $h) { $h = $def }
$h = ($h -replace '^https?://', '') -replace '/.*$', ''
$out = New-Object System.Collections.Generic.List[string]
function Say($t) { Write-Host $t; $out.Add($t) }
Say "=== Kami Oda teshisi: $h  ($(Get-Date -Format 'yyyy-MM-dd HH:mm')) ==="

function IPs($srv) {
  try {
    if ($srv) { $r = Resolve-DnsName -Name $h -Type A -Server $srv -DnsOnly -QuickTimeout -ErrorAction Stop }
    else { $r = Resolve-DnsName -Name $h -Type A -ErrorAction Stop }
    return @($r | Where-Object { $_.IPAddress } | ForEach-Object { $_.IPAddress })
  } catch { return @() }
}
Clear-DnsClientCache
$sys = IPs $null
$cf = IPs '1.1.1.1'
$gg = IPs '8.8.8.8'
Say ("Sistem DNS      : " + ($(if ($sys) { $sys -join ', ' } else { '(cozulemedi)' })))
Say ("Cloudflare DNS  : " + ($(if ($cf) { $cf -join ', ' } else { '(ulasilamadi)' })))
Say ("Google DNS      : " + ($(if ($gg) { $gg -join ', ' } else { '(ulasilamadi)' })))

$cfRange = '^(104\.(1[6-9]|2[0-9]|3[01])\.|172\.(6[4-9]|7[01])\.|188\.114\.|162\.15[89]\.|198\.41\.)'
$verdict = @()
if ($sys -contains '195.175.254.2') { $verdict += 'ISS DNS ENGELI (195.175.254.2 = BTK engel sayfasi)' }
elseif ($sys | Where-Object { $_ -match '^(0\.0\.0\.0|127\.)' }) { $verdict += 'YEREL FILTRE (reklam engelleyici / ebeveyn denetimi / antivirus DNS)' }
elseif (-not $sys -and $cf) { $verdict += 'SISTEM DNS cozemedi ama 1.1.1.1 cozuyor (DNS engeli veya bozuk DNS)' }
elseif ($sys -and -not ($sys | Where-Object { $_ -match $cfRange })) { $verdict += 'Sistem DNS Cloudflare olmayan bir adres donduruyor (yonlendirme)' }

$ip = $(if ($sys) { $sys[0] } elseif ($cf) { $cf[0] } else { '' })
if ($ip) {
  $t = Test-NetConnection -ComputerName $ip -Port 443 -WarningAction SilentlyContinue
  Say "443 portu ($ip) : $(if ($t.TcpTestSucceeded) { 'acik' } else { 'KAPALI / reddedildi' })"
}
$code = (& curl.exe -s -o NUL -m 12 -w '%{http_code}' "https://$h/") 2>$null
Say "HTTPS (normal)  : $(if ($code) { $code } else { 'baglanti kurulamadi' })"
if ($cf) {
  $code2 = (& curl.exe -s -o NUL -m 12 -w '%{http_code}' --resolve "${h}:443:$($cf[0])" "https://$h/") 2>$null
  Say "HTTPS (1.1.1.1 IP ile): $(if ($code2) { $code2 } else { 'baglanti kurulamadi' })"
  if ((-not $code -or $code -eq '000') -and $code2 -and $code2 -ne '000') { $verdict += 'DOGRU IP ile aciliyor -> sorun DNS (Guvenli DNS ac)' }
  if ((-not $code2 -or $code2 -eq '000') -and $cf) { $verdict += 'Cloudflare IP ile de acilmiyor -> SNI/TLS engeli veya proxy/antivirus' }
}

$px = (netsh winhttp show proxy) -join ' '
if ($px -notmatch 'Direct access|Dogrudan erisim|Doğrudan erişim') { Say "WinHTTP proxy   : $($px.Trim())"; $verdict += 'Sistem proxy ayari var (eski VPN/DPI araci olabilir)' }
$ie = Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Internet Settings'
if ($ie.ProxyEnable -eq 1) { Say "Tarayici proxy  : $($ie.ProxyServer)"; $verdict += 'Tarayici proxy acik' }
$hosts = Select-String -Path "$env:windir\System32\drivers\etc\hosts" -Pattern ([regex]::Escape($h)) -SimpleMatch
if ($hosts) { Say "hosts dosyasi   : $($hosts.Line)"; $verdict += 'hosts dosyasinda kayit var' }

Say ''
if ($verdict.Count -eq 0) { $verdict += 'Ag tarafinda sorun gorunmuyor (oda kapali olabilir, ya da tarayici onbellegi)' }
Say 'SONUC:'
$verdict | ForEach-Object { Say " - $_" }
Say ''
Say 'NE YAPMALI:'
Say ' 1) Chrome/Brave: Ayarlar > Gizlilik ve guvenlik > Guvenlik > Guvenli DNS kullan > Cloudflare (1.1.1.1)'
Say ' 2) Tarayicida chrome://net-internals/#dns ac > Clear host cache (ipconfig /flushdns bunu temizlemez)'
Say ' 3) Olmadiysa telefondan mobil veriyle dene; aciliyorsa sorun ev internetinde/modemde'
$out -join "`r`n" | Set-Clipboard
Write-Host ''
Write-Host 'Rapor panoya kopyalandi: Kami sahibine yapistirip gonder.' -ForegroundColor Green
