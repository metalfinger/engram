# Starts the Engram MCP server with a daily log file.
# Wire into Task Scheduler (ONLOGON):
#   powershell.exe -NoProfile -ExecutionPolicy Bypass -File C:\Users\Admin\Documents\code\engram\server\scripts\start-engram.ps1
$ErrorActionPreference = "Stop"

Set-Location "C:\Users\Admin\Documents\code\engram\server"
$env:PYTHONUTF8 = "1"

$logDir = "C:\Users\Admin\.engram\logs"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

$log = Join-Path $logDir ("engram-{0}.log" -f (Get-Date -Format "yyyyMMdd"))
"[{0}] start-engram.ps1: launching engram-server" -f (Get-Date -Format "s") | Out-File -FilePath $log -Append -Encoding utf8

# Redirect through cmd, not PowerShell. Two reasons, both met in the field:
#  1. Under $ErrorActionPreference = "Stop", Windows PowerShell 5.1 turns ANY line a
#     native program writes to stderr into a terminating error once stderr is
#     redirected. `uv` prints its install progress on stderr, so the first start
#     after a dependency change killed this script before the server ran
#     (2026-11-17: three minutes down, the log showing nothing but the line above).
#  2. `*>>` appends UTF-16 to a file whose first line is UTF-8, which made the log
#     unreadable by anything that picks one encoding.
# cmd passes the bytes through untouched and treats stderr as plain output.
& cmd.exe /d /c "uv run engram-server >> `"$log`" 2>&1"
