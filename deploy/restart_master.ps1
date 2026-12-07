$ErrorActionPreference = "Stop"
$key = "C:\Users\spicy\.ssh\vast_karaoke"
$userhost = "root@203.121.204.241"
$port = "40175"
$ssh_args = @("-i", $key, "-p", $port, "-o", "BatchMode=yes")

ssh @ssh_args $userhost "pkill -f deploy_master.py; pkill -f ftp_cloud_batch.py; pkill -f karaoke.py; sleep 3; echo 'Processes killed'"
