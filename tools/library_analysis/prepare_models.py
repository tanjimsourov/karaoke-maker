"""Explicit one-time model download. The batch itself remains offline."""
import argparse
import importlib.util
import json
from pathlib import Path
import shutil

import batch


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config",default=str(batch.BASE/"config.json"))
    args=parser.parse_args()
    cfg=batch.load_config(args.config)
    from huggingface_hub import HfApi, snapshot_download
    sources=[
        ("clap","laion/clap-htsat-unfused",cfg["music"]["clap_model_path"],cfg["music"].get("clap_revision")),
        ("violence","Qwen/Qwen2.5-VL-7B-Instruct",cfg["visual"]["violence"]["model_dir"],
         cfg["visual"]["violence"].get("model_revision", "cc594898137f460bfe9f0759e9844b3ce807cfb5")),
    ]
    sources = [entry for entry in sources if
        (entry[0] == 'clap' and cfg['music'].get('enabled', True) and cfg['music'].get('clap_enabled', True)) or
        (entry[0] == 'violence' and cfg['visual']['violence'].get('enabled', True))]
    manifest={"prepared_at":batch.now(),"models":[]}
    for name,repository,target,revision in sources:
        # Resolve a moving main reference ONCE, then download the immutable commit.
        revision=revision if revision and revision not in ("main", "unknown") else HfApi().model_info(repository).sha
        print(f"Preparing {name}: {repository} at {revision}",flush=True)
        snapshot_download(repository,revision=revision,local_dir=target,
          ignore_patterns=["*.h5","*.msgpack","*.onnx","*.tflite"])
        manifest["models"].append({"name":name,"repository":repository,"revision":revision,
                                   "local_path":target,"sha256_tree":batch.content_digest(target)})
    if cfg["visual"]["nudenet"].get("enabled", True):
        spec=importlib.util.find_spec("nudenet")
        if spec is None or not spec.origin:
            raise RuntimeError("Install nudenet 3.4.2 first.")
        bundled=Path(spec.origin).parent/"320n.onnx"
        if not bundled.is_file():
            raise FileNotFoundError("Expected bundled NudeNet 320n.onnx is missing; inspect installed package.")
        target=Path(cfg["visual"]["nudenet"]["model_path"])
        target.parent.mkdir(parents=True,exist_ok=True)
        shutil.copy2(bundled,target)
        manifest["models"].append({"name":"nudenet","package":"nudenet==3.4.2",
                                   "local_path":str(target),"sha256":batch.file_hash(target)})
    destination=Path(args.config).resolve().parent/"model_manifest.json"
    destination.write_text(batch.dumps(manifest),encoding="utf-8")
    # Record the resolved audio revision in the editable configuration.
    original=json.loads(Path(args.config).read_text(encoding="utf-8-sig"))
    for model in manifest['models']:
        if model['name'] == 'clap':
            original['music']['clap_revision'] = model['revision']
        elif model['name'] == 'violence':
            original['visual']['violence']['model_revision'] = model['revision']
    Path(args.config).write_text(json.dumps(original,indent=2)+"\n",encoding="utf-8")
    print(f"Prepared local models. Manifest: {destination}")


if __name__=="__main__": main()
