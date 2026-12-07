$ErrorActionPreference = "Stop"
$key = "C:\Users\spicy\.ssh\vast_karaoke"
$userhost = "root@203.121.204.241"
$port = "40175"
$scp_args = @("-i", $key, "-P", $port, "-o", "BatchMode=yes", "-q")
$base = "C:\Users\spicy\Documents\projects\smc\karaoke-git\pro"
scp @scp_args "$base\ftp-gpu.h100_instance.json" "${userhost}:/workspace/pro/config/ftp-gpu.h100.json"
Write-Host "Config uploaded"
