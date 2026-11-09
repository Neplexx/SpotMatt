# Installe le lanceur SpotMatt (une seule fois) : enregistre le protocole spotmatt://
# La page web l'appelle pour demarrer le serveur Python a la demande. Rien ne tourne en permanence.
$vbs = Join-Path $PSScriptRoot 'start_hidden.vbs'

$key = 'HKCU:\Software\Classes\spotmatt'
New-Item -Path "$key\shell\open\command" -Force | Out-Null
Set-ItemProperty -Path $key -Name '(default)' -Value 'URL:SpotMatt Launcher'
New-ItemProperty -Path $key -Name 'URL Protocol' -Value '' -Force | Out-Null
Set-ItemProperty -Path "$key\shell\open\command" -Name '(default)' -Value "wscript.exe `"$vbs`""
Write-Host 'Protocole spotmatt:// installe.'
