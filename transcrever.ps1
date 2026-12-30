# Transcrição dos vídeos das rádios e gravação das rádios ao vivo (jornais da manhã) numa janela própria, em prioridade
# baixa, ao lado da vigilância (que enche a fila dos vídeos).
# Uso (numa janela do PowerShell): powershell -ExecutionPolicy Bypass -File .\transcrever.ps1 -Horas 24
# -Ate 05:40 roda até a próxima vez que o relógio marcar essa hora: é o que a tarefa "InstaVisão - radio" do agendar.ps1
# roda todo dia às 05:50, e assim ela termina antes da do dia seguinte começar.
# Para parar: Ctrl+C nesta janela.
param([double]$Horas = 24, [string]$Modelo = '', [string]$Ate = '')

Set-Location $PSScriptRoot
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$OutputEncoding = [Text.Encoding]::UTF8
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONUNBUFFERED = '1'
$host.UI.RawUI.WindowTitle = 'InstaVisão - transcricao das radios (Ctrl+C para parar)'
# O python herda a prioridade: a vigilância e o uso do PC têm a vez.
(Get-Process -Id $PID).PriorityClass = 'BelowNormal'
$log = Join-Path $PSScriptRoot 'data\transcricao.log'

$quando = Get-Date -Format 'yyyy-MM-dd HH:mm'
# Dois ao mesmo tempo gravariam cada rádio duas vezes: o segundo não sobe.
$rodando = Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" | Where-Object {
    $_.CommandLine -match '-m instavisao transcrever' -and $_.CommandLine -notmatch '--dry-run' }
if ($rodando) {
    $linha = "=== $quando transcrição não subiu: já há uma rodando (processo $($rodando[0].ProcessId))"
    $linha
    Add-Content -Path $log -Value $linha -Encoding UTF8
    exit
}
if ($Ate) {
    $fim = [datetime]::Today.Add([timespan]::Parse($Ate))
    if ($fim -le (Get-Date)) { $fim = $fim.AddDays(1) }
    $Horas = [math]::Round(($fim - (Get-Date)).TotalHours, 2)
}
$linha = "=== $quando transcrição e ao vivo por $Horas h"
$linha
Add-Content -Path $log -Value $linha -Encoding UTF8

$extra = @()
if ($Modelo) { $extra = @('--modelo', $Modelo) }
& (Join-Path $PSScriptRoot '.venv\Scripts\python.exe') -m instavisao transcrever --horas $Horas @extra 2>&1 | ForEach-Object {
    $linha = "$_"
    $linha
    Add-Content -Path $log -Value $linha -Encoding UTF8
}
