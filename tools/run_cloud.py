"""Start the GPU cloud stack using .env.gpu; no conversion runs on this launcher."""
import argparse
import os
from pathlib import Path
import subprocess


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['start', 'stop', 'status', 'logs'], nargs='?', default='start')
    parser.add_argument('--env-file', default='.env.gpu')
    parser.add_argument('--build', action='store_true', help='Build images on first run or code update')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    env = Path(args.env_file)
    if not env.is_absolute(): env = root / env
    if not env.is_file(): parser.error('Copy .env.gpu.example to .env.gpu and configure it first')
    os.environ['CLOUD_ENV_FILE'] = str(env)
    command = ['docker', 'compose', '--env-file', str(env), '-f', str(root / 'compose.gpu.yml')]
    subprocess.run(command + ['config', '--quiet'], cwd=root, check=True)
    actions = {'start': ['up', '-d'] + (['--build'] if args.build else []),
               'stop': ['stop'], 'status': ['ps', '-a'], 'logs': ['logs', '-f', '--tail', '100']}
    subprocess.run(command + actions[args.action], cwd=root, check=True)


if __name__ == '__main__': main()
