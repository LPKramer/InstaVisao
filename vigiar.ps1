# Vigilância contínua do InstaVisão numa janela própria, sem depender do VS Code nem do Claude.
# Uso (numa janela do PowerShell): powershell -ExecutionPolicy Bypass -File .\vigiar.ps1 -Horas 24
# Para parar: Ctrl+C nesta janela, ou em outra: python -m instavisao vigiar --parar
# -Contas conta2,conta3 limita às contas dadas (sem ela: todas as logadas, e as novas entram sozinhas).
# -Volta faz uma volta só: passa uma vez por todas as páginas e termina (-Horas vira o limite). É o que o agendar.ps1
# roda duas vezes por dia, com esta janela escondida (acompanhe por data\vigia.log). No fim da volta, exporta a base para
# o OneDrive da empresa e publica o site no GitHub Pages (publicar-site.ps1); -SemSite pula o site.
# -Assumir coleta neste computador mesmo que outro tenha coletado nas últimas 24 h (só depois de desligar o de lá).
param([double]$Horas = 24, [string]$Contas = '', [switch]$Volta, [switch]$SemSite, [switch]$Assumir)

Set-Location $PSScriptRoot
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$OutputEncoding = [Text.Encoding]::UTF8
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONUNBUFFERED = '1'
$host.UI.RawUI.WindowTitle = 'InstaVisão - vigilancia (Ctrl+C para parar)'
$log = Join-Path $PSScriptRoot 'data\vigia.log'

function Registrar([string]$linha) {
    $linha
    Add-Content -Path $log -Value $linha -Encoding UTF8
}

$quando = Get-Date -Format 'yyyy-MM-dd HH:mm'
# Duas vigias ao mesmo tempo disputariam os perfis do Edge das contas: a segunda não sobe.
$rodando = Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" | Where-Object {
    $_.CommandLine -match '-m instavisao vigiar' -and $_.CommandLine -notmatch '--parar|--dry-run' }
if ($rodando) {
    Registrar "=== $quando vigia$(if ($Volta) { ' (volta)' }) não subiu: já há uma vigia rodando (processo $($rodando[0].ProcessId))"
    exit
}
Registrar "=== $quando vigia$(if ($Volta) { ' (volta)' } else { " por $Horas h" })"

$extra = @()
if ($Contas) { $extra += @('--contas', $Contas) }
if ($Volta) { $extra += '--volta' }
if ($Assumir) { $extra += '--assumir' }
& (Join-Path $PSScriptRoot '.venv\Scripts\python.exe') -m instavisao vigiar --horas $Horas @extra 2>&1 | ForEach-Object {
    Registrar "$_"
}
# Código 3: outro computador está coletando. Nada a exportar nem a publicar daqui.
if ($LASTEXITCODE -eq 3) { exit 3 }

# As menções novas que citam a Energisa ganham a nota do CENA (cena.py; DeepSeek, centavos) e a planilha
# data/export/cena.xlsx é refeita.
if ($Volta) {
    & (Join-Path $PSScriptRoot '.venv\Scripts\python.exe') -m instavisao cena 2>&1 | ForEach-Object { Registrar "$_" }
}

# A base para o Radar Reputação, a planilha e a cópia do dia, no OneDrive da empresa. Se falhar, o site sai mesmo assim.
if ($Volta) {
    & (Join-Path $PSScriptRoot '.venv\Scripts\python.exe') -m instavisao exportar-onedrive 2>&1 | ForEach-Object { Registrar "$_" }
}

# O site sai com o que a volta recolheu. O publicar-site.ps1 só faz o push se o site sair inteiro. Se ele falhar ou for
# interrompido (em 31/12/2026 o processo sumiu no meio, sem mensagem), tenta mais uma vez e deixa o resultado no log.
if ($Volta -and -not $SemSite) {
    foreach ($tentativa in 1, 2) {
        & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'publicar-site.ps1') 2>&1 |
            ForEach-Object { Registrar "$_" }
        $codigo = $LASTEXITCODE
        if ($codigo -eq 0) { break }
        Registrar "$(Get-Date -Format 'HH:mm') A publicação do site não terminou (código $codigo, tentativa $tentativa de 2)."
        if ($tentativa -eq 1) { Start-Sleep -Seconds 60 }
    }
}
