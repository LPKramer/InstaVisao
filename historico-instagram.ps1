# Percepção da marca em 3 anos: uma janela do histórico do Instagram (instavisao/percepcao.py). Os perfis da amostra (os
# dez do começo e os de percepcao-perfis) são lidos para trás até out/2023 pelas contas do navegador, no ritmo das
# voltas, até 20 min antes da próxima volta (06:40 ou 18:40) e dentro das leituras que a próxima volta não vai usar.
# Espera a volta liberar todas as contas (até $Esperar min). Cada vez continua a fila; com todos lidos, termina na hora.
# A tarefa "InstaVisão - historico instagram" roda este script às 10:00 e às 22:00, depois das voltas das 07:00 e 19:00.
# Uso à mão: powershell -ExecutionPolicy Bypass -File .\historico-instagram.ps1
# Para parar: python -m instavisao vigiar --parar (para também a vigia, se estiver rodando).
param([double]$Esperar = 90)

Set-Location $PSScriptRoot
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$OutputEncoding = [Text.Encoding]::UTF8
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONUNBUFFERED = '1'
$log = Join-Path $PSScriptRoot 'data\historico_instagram.log'

function Registrar([string]$linha) {
    $linha
    Add-Content -Path $log -Value $linha -Encoding UTF8
}

$quando = Get-Date -Format 'yyyy-MM-dd HH:mm'
# Duas janelas ao mesmo tempo disputariam as mesmas contas: a segunda não sobe.
$rodando = Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" | Where-Object {
    $_.CommandLine -match 'percepcao-coletar' -and $_.CommandLine -match 'instagram' }
if ($rodando) {
    Registrar "=== $quando histórico do Instagram não subiu: já há um rodando (processo $($rodando[0].ProcessId))"
    exit
}
Registrar "=== $quando histórico do Instagram"
& (Join-Path $PSScriptRoot '.venv\Scripts\python.exe') -m instavisao percepcao-coletar --fonte instagram --esperar $Esperar 2>&1 |
    ForEach-Object { Registrar "$_" }
