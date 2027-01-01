# Agenda a vigia no Agendador de Tarefas do Windows: duas voltas por dia por todas as páginas monitoradas, com todas as
# contas do Instagram logadas (uma conta logada depois entra na volta seguinte). Cada volta é o vigiar.ps1 -Volta.
# Uso (numa janela do PowerShell, na pasta do projeto):
#   powershell -ExecutionPolicy Bypass -File .\agendar.ps1                          cria ou atualiza (07:00 e 19:00)
#   powershell -ExecutionPolicy Bypass -File .\agendar.ps1 -Horarios 06:30,18:30    outros horários
#   powershell -ExecutionPolicy Bypass -File .\agendar.ps1 -Estado                  última e próxima volta
#   powershell -ExecutionPolicy Bypass -File .\agendar.ps1 -Desligar                desliga e para a volta em curso
#   powershell -ExecutionPolicy Bypass -File .\agendar.ps1 -Ligar                   religa
# A tarefa roda com você logado no Windows, porque o Edge precisa da área de trabalho. Se o PC estiver desligado ou sem
# ninguém logado na hora, a volta roda assim que possível; se a anterior ainda estiver rodando, a nova não abre.
# As duas tarefas rodam sem janela (instavisao/sem_janela.py), e o Edge da coleta abre fora da tela (RADAR_NAV_JANELA no .env): o que
# está acontecendo fica em data\vigia.log e data\transcricao.log.
# No fim de cada volta, o vigiar.ps1 exporta a base para o OneDrive e publica o site; o limite da tarefa tem 2 h além do da volta para isso caber.
# A segunda tarefa, "InstaVisão - radio", roda o transcrever.ps1 todo dia às 05:50 (-Radio muda a hora), até 10 min antes
# do dia seguinte: grava os jornais da manhã das rádios ao vivo (6h às 9h) e transcreve o dia todo. Ela acorda o PC
# da suspensão; desligado, o PC perde o ao vivo do dia (o sinal não volta) e a tarefa roda quando ele ligar.
# -SemRadio cria ou atualiza só a vigia.
param([string[]]$Horarios = @('07:00', '19:00'), [double]$LimiteHoras = 6, [string]$Radio = '05:50',
      [switch]$SemRadio, [switch]$Estado, [switch]$Desligar, [switch]$Ligar)

$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$nome = 'InstaVisão - vigia'
$nomeRadio = 'InstaVisão - radio'
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$pythonw = Join-Path $PSScriptRoot '.venv\Scripts\pythonw.exe'

function Mostrar-Estado {
    $tarefa = Get-ScheduledTask -TaskName $nome -ErrorAction SilentlyContinue
    if (-not $tarefa) { 'Sem agenda. Para criar: .\agendar.ps1'; return }
    $info = $tarefa | Get-ScheduledTaskInfo
    $horas = $tarefa.Triggers | ForEach-Object { ([datetime]$_.StartBoundary).ToString('HH:mm') }
    "Agenda '$nome': $($tarefa.State), voltas às $($horas -join ' e ')"
    if ($info.LastRunTime -and $info.LastRunTime.Year -gt 2000) {
        "Última volta: $($info.LastRunTime.ToString('dd/MM HH:mm')) (código $($info.LastTaskResult))"
    }
    if ($info.NextRunTime) { "Próxima volta: $($info.NextRunTime.ToString('dd/MM HH:mm'))" }
    $radio = Get-ScheduledTask -TaskName $nomeRadio -ErrorAction SilentlyContinue
    if ($radio) {
        $infoRadio = $radio | Get-ScheduledTaskInfo
        "Agenda '$nomeRadio': $($radio.State), todo dia às $(([datetime]$radio.Triggers[0].StartBoundary).ToString('HH:mm'))" +
            $(if ($infoRadio.NextRunTime) { "; próxima em $($infoRadio.NextRunTime.ToString('dd/MM HH:mm'))" })
    }
}

if ($Estado) { Mostrar-Estado; exit }
if (-not (Test-Path $python)) { throw 'Falta instalar neste computador: rode antes o instalar.ps1.' }
if (-not $Ligar -and -not $Desligar) {
    # Sem conta logada, a volta não coleta nada e publicaria o site com os dados velhos.
    $contas = & $python -c 'from instavisao import vigia; print(len(vigia.contas_novas(set())))'
    if ($contas -eq '0') { throw 'Nenhuma conta do Instagram logada neste computador. Entre antes: .venv\Scripts\python -m instavisao navegador-login' }
}
if ($Desligar) {
    Disable-ScheduledTask -TaskName $nome | Out-Null
    & $python -m instavisao vigiar --parar
    if (Get-ScheduledTask -TaskName $nomeRadio -ErrorAction SilentlyContinue) {
        Disable-ScheduledTask -TaskName $nomeRadio | Out-Null
        Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" | Where-Object {
            $_.CommandLine -match '-m instavisao transcrever' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
    }
    'Agenda desligada. Para religar: .\agendar.ps1 -Ligar'
    exit
}
if ($Ligar) {
    Enable-ScheduledTask -TaskName $nome | Out-Null
    if (Get-ScheduledTask -TaskName $nomeRadio -ErrorAction SilentlyContinue) {
        Enable-ScheduledTask -TaskName $nomeRadio | Out-Null
    }
    Mostrar-Estado
    exit
}

# Pelo pythonw, sem janela nenhuma: a escondida do PowerShell fica minimizada na barra de tarefas, e fechá-la mata a volta.
$acao = New-ScheduledTaskAction -Execute "`"$pythonw`"" -WorkingDirectory $PSScriptRoot `
    -Argument "-m instavisao.sem_janela vigiar.ps1 -Volta -Horas $LimiteHoras"
$gatilhos = @($Horarios | ForEach-Object { New-ScheduledTaskTrigger -Daily -At $_ })
$ajustes = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours ($LimiteHoras + 2))
$usuario = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $nome -Action $acao -Trigger $gatilhos -Settings $ajustes -Principal $usuario `
    -Description 'InstaVisão: uma volta da vigia por todas as páginas monitoradas (vigiar.ps1 -Volta).' `
    -Force | Out-Null
# As tarefas com o nome antigo do projeto dariam duas voltas ao mesmo tempo.
foreach ($antiga in 'Radar - vigia', 'Radar - radio') {
    if (Get-ScheduledTask -TaskName $antiga -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $antiga -Confirm:$false
        "Tarefa antiga '$antiga' removida."
    }
}
if (-not $SemRadio) {
    $ate = ([datetime]::ParseExact($Radio, 'HH:mm', $null)).AddMinutes(-10).ToString('HH:mm')
    $acaoRadio = New-ScheduledTaskAction -Execute "`"$pythonw`"" -WorkingDirectory $PSScriptRoot `
        -Argument "-m instavisao.sem_janela transcrever.ps1 -Ate $ate"
    $ajustesRadio = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -WakeToRun `
        -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 24)
    Register-ScheduledTask -TaskName $nomeRadio -Action $acaoRadio -Trigger (New-ScheduledTaskTrigger -Daily -At $Radio) `
        -Settings $ajustesRadio -Principal $usuario -Force `
        -Description 'InstaVisão: grava as rádios ao vivo (6h às 9h) e transcreve as rádios (transcrever.ps1).' |
        Out-Null
}
Mostrar-Estado
