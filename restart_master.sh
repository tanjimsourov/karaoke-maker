cd /workspace/pro
nohup .venv-zoom/bin/python deploy_master.py up > /workspace/deploy/logs/master-console.log 2>&1 &
sleep 90
