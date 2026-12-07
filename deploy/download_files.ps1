$ErrorActionPreference = "Stop"
$key = "C:\Users\spicy\.ssh\vast_karaoke"
$userhost = "root@203.121.204.241"
$port = "40175"
$scp_args = @("-i", $key, "-P", $port, "-o", "BatchMode=yes", "-q")

scp @scp_args "${userhost}:/workspace/pro/deploy_master.py" "C:\Users\spicy\Documents\projects\smc\karaoke-git\pro\deploy_master_instance.py"
scp @scp_args "${userhost}:/workspace/pro/tools/branding_guard.py" "C:\Users\spicy\Documents\projects\smc\karaoke-git\pro\branding_guard_instance.py"
scp @scp_args "${userhost}:/workspace/pro/config/ftp-gpu.h100.json" "C:\Users\spicy\Documents\projects\smc\karaoke-git\pro\ftp-gpu.h100_instance.json"
Write-Host "Download complete"
