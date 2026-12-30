# Publica o painel no GitHub Pages (https://lpkramer.github.io/InstaVisao/) de uma vez só: consolida as notícias (a mesma
# notícia, com a DeepSeek), gera o site na pasta site (o ramo gh-pages deste repositório), confere que ele saiu inteiro e
# só então faz o commit e o push. Se algo falhar, nada é publicado. Na primeira vez, prepara a pasta sozinho.
# Uso (numa janela do PowerShell, na pasta do projeto):
#   powershell -ExecutionPolicy Bypass -File .\publicar-site.ps1             gera, confere e publica
#   powershell -ExecutionPolicy Bypass -File .\publicar-site.ps1 -SemPush     gera e confere, sem publicar
# A geração leva alguns minutos sem mostrar nada: espere a mensagem final.
param([string]$Pasta = '', [switch]$SemPush)

$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$OutputEncoding = [Text.Encoding]::UTF8
$env:PYTHONIOENCODING = 'utf-8'
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not $Pasta) { $Pasta = Join-Path $PSScriptRoot 'site' }

function Parar([string]$motivo) {
    Write-Host "NADA FOI PUBLICADO: $motivo" -ForegroundColor Red
    exit 1
}

# Uma geração por vez: duas na mesma pasta apagariam os arquivos uma da outra (a volta publica sozinha no fim).
$gerando = Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" | Where-Object {
    $_.CommandLine -match '-m instavisao site(\s|$)' }
if ($gerando) { Parar "já há um site sendo gerado (processo $($gerando[0].ProcessId)); espere ele terminar." }

# O endereço do site sai do endereço do repositório: github.com/dono/projeto -> dono.github.io/projeto.
if ("$(git remote get-url origin)" -notmatch 'github\.com[:/]([^/]+)/(.+?)(\.git)?/?$') { Parar 'o repositório não tem o origin no GitHub.' }
$endereco = "https://$($Matches[1].ToLower()).github.io/$($Matches[2])/"
$noGitHub = [bool](git ls-remote --heads origin gh-pages)
if ($LASTEXITCODE -ne 0) { Parar 'não consegui falar com o GitHub.' }
if ($noGitHub) { git fetch -q origin '+gh-pages:refs/remotes/origin/gh-pages' }
if (-not (Test-Path (Join-Path $Pasta '.git'))) {
    if (Get-ChildItem $Pasta -Force -ErrorAction SilentlyContinue | Select-Object -First 1) {
        Parar "a pasta $Pasta já tem outros arquivos e não é a do site."
    }
    git worktree prune
    if ($noGitHub) { git worktree add -f -B gh-pages $Pasta origin/gh-pages }
    else { git worktree add --orphan -b gh-pages $Pasta }
    if ($LASTEXITCODE -ne 0) { Parar "não consegui preparar a pasta $Pasta." }
    New-Item -ItemType File -Force (Join-Path $Pasta '.nojekyll') | Out-Null
}
$ramo = git -C $Pasta branch --show-current
if ($ramo -ne 'gh-pages') { Parar "a pasta $Pasta está no ramo '$ramo', e o site fica no gh-pages." }

# O site é refeito inteiro: parte do que está no ar, que pode ter sido publicado de outro computador.
if ($noGitHub) { git -C $Pasta reset -q --soft origin/gh-pages }

$inicio = Get-Date
# O site só leva as capas já baixadas, e quem baixa é o painel aberto ou o comando `capas`: sem isso, os posts novos saem
# sem imagem. Grátis (direto da rede de distribuição do Instagram); se falhar, o site sai com as que já estão no PC.
"$(Get-Date -Format 'HH:mm') Baixando as capas que faltam..."
& $python -m instavisao capas
if ($LASTEXITCODE -ne 0) { 'As capas não baixaram; o site sai com as que já estão no PC.' }
"$(Get-Date -Format 'HH:mm') Consolidando as notícias e gerando o site em $Pasta (alguns minutos)..."
& $python -m instavisao site --saida $Pasta
if ($LASTEXITCODE -ne 0) { Parar 'a geração do site falhou (veja a mensagem acima).' }

# O site saiu inteiro? Uma ficha por menção, a página de contas, a busca e as fileiras.
$status = Get-Content (Join-Path $Pasta 'api\status.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$fichas = @(Get-ChildItem (Join-Path $Pasta 'api\post') -File -ErrorAction SilentlyContinue).Count
$fileiras = @(Get-ChildItem (Join-Path $Pasta 'api\linha') -File -ErrorAction SilentlyContinue).Count
$faltam = @('api\itens.json', 'api\contas.json', 'api\busca.json', 'api\inicio.json') |
    Where-Object { -not (Test-Path (Join-Path $Pasta $_)) }
if ($fichas -ne $status.mencoes -or $fileiras -eq 0 -or $faltam) {
    Parar "o site saiu incompleto ($fichas fichas para $($status.mencoes) menções, $fileiras fileiras; faltam: $($faltam -join ', '))."
}
"Site conferido: $($status.mencoes) menções, $fichas fichas e $fileiras fileiras, em $([int]((Get-Date) - $inicio).TotalMinutes) min."
if ($SemPush) { 'Sem publicar (-SemPush).'; exit }

git -C $Pasta add -A
if (-not (git -C $Pasta status --porcelain)) { 'Nada mudou desde a última publicação.'; exit }
git -C $Pasta commit -q -m 'Dados atualizados'
if ($LASTEXITCODE -ne 0) { Parar 'o commit falhou.' }
git -C $Pasta push origin gh-pages
if ($LASTEXITCODE -ne 0) { Parar 'o push falhou; o commit ficou só no PC. Rode o script de novo.' }
"Publicado. O GitHub Pages atualiza em 1 a 2 minutos: $endereco"
