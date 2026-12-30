# Prepara o InstaVisão neste computador. Pode rodar de novo quando quiser: só faz o que falta e não apaga nada.
# Uso (numa janela do PowerShell, na pasta do projeto):
#   powershell -ExecutionPolicy Bypass -File .\instalar.ps1
# Num computador novo, antes: git clone https://github.com/LPKramer/InstaVisao.git
# Precisa do Python 3.11 ou mais novo, do Git e do Microsoft Edge. No fim, diz o que falta: a chave da DeepSeek, o login
# das contas do Instagram e a agenda. Esses três passos são seus.
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$OutputEncoding = [Text.Encoding]::UTF8
$env:PYTHONIOENCODING = 'utf-8'
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'

function Parar([string]$motivo) {
    Write-Host "A INSTALAÇÃO PAROU: $motivo" -ForegroundColor Red
    exit 1
}

function Achar-Python {
    # O "python" da loja do Windows é só um atalho para a loja: vale o que responde a versão.
    $tentativas = @(@('py', '-3.13'), @('py', '-3.12'), @('py', '-3.11'), @('py', '-3'), @('python'))
    foreach ($t in $tentativas) {
        if (-not (Get-Command $t[0] -ErrorAction SilentlyContinue)) { continue }
        $opcoes = @($t | Select-Object -Skip 1)
        try {
            $caminho = & $t[0] @opcoes -c 'import sys; print(sys.executable if sys.version_info >= (3, 11) else str())' 2>$null
        } catch { continue }
        if ($LASTEXITCODE -eq 0 -and $caminho) { return "$caminho".Trim() }
    }
}

'1/4 Python e Edge'
if (-not (Test-Path $python)) {
    $base = Achar-Python
    if (-not $base) { Parar 'não achei o Python 3.11 ou mais novo. Instale de https://www.python.org/downloads/ e rode de novo.' }
    "    criando o ambiente com $base"
    & $base -m venv .venv
    if ($LASTEXITCODE -ne 0) { Parar 'não consegui criar a pasta .venv.' }
}
$edge = @("${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe", "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe") |
    Where-Object { Test-Path $_ }
if (-not $edge) { Parar 'não achei o Microsoft Edge.' }

'2/4 Bibliotecas (na primeira vez, alguns minutos)'
& $python -m pip install --disable-pip-version-check -q -r requirements.txt
if ($LASTEXITCODE -ne 0) { Parar 'as bibliotecas não instalaram (veja a mensagem acima).' }

'3/4 Configuração'
if (-not (Test-Path .env)) {
    Copy-Item .env.example .env
    '    .env criado a partir do .env.example'
}
# A publicação do site faz commits. Sem identidade do git neste computador, usa a dos commits deste repositório.
if (-not (git config user.email)) {
    git config --local user.name "$(git log -1 --format='%an' origin/main)"
    git config --local user.email "$(git log -1 --format='%ae' origin/main)"
    "    commits assinados por $(git config user.name), só neste repositório"
}

'4/4 Base'
if (Test-Path data\radar.db) { '    a base já está aqui' }
else {
    & $python -m instavisao recuperar-base
    if ($LASTEXITCODE -ne 0) { Parar 'não consegui refazer a base.' }
}

$chave = & $python -c 'from instavisao import config; print(int(bool(config.DEEPSEEK_API_KEY)))'
$contas = & $python -c 'from instavisao import vigia; print(len(vigia.contas_novas(set())))'
$pasta = & $python -c 'from instavisao import onedrive; print(onedrive.pasta())' 2>$null
''
Write-Host 'InstaVisão instalado.' -ForegroundColor Green
"  OneDrive: $(if ($pasta) { $pasta } else { 'não achei o da empresa; ponha a pasta em RADAR_ONEDRIVE_DIR, no .env' })"
"  DeepSeek: $(if ($chave -eq '1') { 'chave configurada' } else { 'FALTA a chave. Abra o .env (notepad .env) e preencha DEEPSEEK_API_KEY' })"
"  Contas do Instagram logadas: $contas"
if ($contas -eq '0') { '    FALTA entrar: .venv\Scripts\python -m instavisao navegador-login   (outras: --conta conta2, conta3...)' }
if ($chave -eq '1' -and $contas -ne '0') {
    '  Para ligar as voltas das 07:00 e das 19:00: powershell -ExecutionPolicy Bypass -File .\agendar.ps1'
}
