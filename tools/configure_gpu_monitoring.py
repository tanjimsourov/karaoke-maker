"""Create only the private monitoring credential file from the local GPU .env."""
from pathlib import Path
import os

ROOT=Path(__file__).resolve().parents[1]


def main():
    values={}
    for line in (ROOT/'.env.gpu').read_text().splitlines():
        text=line.strip()
        if text and not text.startswith('#') and '=' in text:
            name,value=text.split('=',1);values[name]=value.strip().strip('"').strip("'")
    secret=values.get('CLOUD_ADMIN_SECRET','')
    if len(secret)<32:raise ValueError('Configure a strong CLOUD_ADMIN_SECRET first')
    base=Path(values.get('CLOUD_RUNTIME_DIR','./cloud-runtime'))
    if not base.is_absolute():base=ROOT/base
    folder=base/'secrets';folder.mkdir(parents=True,exist_ok=True)
    path=folder/'metrics-admin'
    if path.exists() and path.read_text()!=secret:raise FileExistsError('Existing monitoring secret differs; rotate explicitly')
    descriptor=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600)
    with os.fdopen(descriptor,'w') as stream:stream.write(secret)
    print('Monitoring credential ready; no credential value printed.')


if __name__=='__main__':main()
