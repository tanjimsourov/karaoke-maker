"""Local audio measurements and optional, uncalibrated CLAP tag suggestions.

Requires a mono 48 kHz WAV prepared by the batch runner. Models never download
at inference time. Model/import/decode errors deliberately propagate to runner.
"""
import math
from pathlib import Path


GROUPS = ("genres", "subgenres", "moods", "energy", "danceability", "vocals", "instruments")


class MusicAnalyzer:
    def __init__(self, cfg: dict, taxonomy: dict):
        self.cfg, self.taxonomy = cfg, taxonomy
        self.positions = [float(p) for p in cfg.get("positions", [0.2, 0.5, 0.8])]
        self.top_k = int(cfg.get("top_k", 3))
        if not self.positions or any(not 0 <= p <= 1 for p in self.positions):
            raise ValueError("Music positions must be fractions between 0 and 1")
        if self.top_k < 1:
            raise ValueError("Music top_k must be positive")
        if int(cfg.get("torch_threads", 2)) < 1:
            raise ValueError("torch_threads must be positive")
        threshold = float(cfg.get("silence_rms_threshold", 1e-5))
        if not math.isfinite(threshold) or threshold <= 0:
            raise ValueError("Silence RMS threshold must be finite and positive")
        for key, default in (("feature_window_seconds", 30), ("clap_window_seconds", 10)):
            seconds = float(cfg.get(key, default))
            if not 0 < seconds <= (10 if key.startswith("clap") else 120):
                raise ValueError(f"Invalid {key}")
        self.candidates = []
        used_ids = set()
        for group in GROUPS:
            items = taxonomy.get("groups", {}).get(group, [])
            if not items:
                raise ValueError(f"Taxonomy has no candidates for {group}")
            for item in items:
                if not all(item.get(k) for k in ("id", "label", "prompt")):
                    raise ValueError(f"Invalid candidate in {group}")
                if item["id"] in used_ids:
                    raise ValueError(f"Duplicate taxonomy ID: {item['id']}")
                used_ids.add(item["id"])
                self.candidates.append((group, item))
        genre_ids = {c["id"] for c in taxonomy["groups"]["genres"]}
        for item in taxonomy["groups"]["subgenres"]:
            if not item.get("parent_ids") or not set(item["parent_ids"]) <= genre_ids:
                raise ValueError(f"Unknown subgenre parent: {item['id']}")
        self.model = self.tokenizer = self.extractor = self.text_vectors = None

    def preflight(self) -> dict:
        """Load the configured local model and fail before a long batch starts."""
        if not self.cfg.get("clap_enabled", True):
            return {"status": "not_configured", "device": None}
        self._load_classifier()
        return {"status": "ready", "device": str(next(self.model.parameters()).device),
                "model_id": self.cfg.get("clap_model_id", "laion/clap-htsat-unfused"),
                "model_revision": self.cfg.get("clap_revision")}

    def _windows(self, sound, seconds):
        """Read fixed windows centered at configured track-duration fractions."""
        import numpy as np
        count = min(sound.frames, max(1, round(float(seconds) * sound.samplerate)))
        seen = set()
        for position in self.positions:
            start = max(0, min(sound.frames - count,
                               round(position * sound.frames - count / 2)))
            if start in seen:
                continue
            seen.add(start)
            sound.seek(start)
            samples = sound.read(count, dtype="float32", always_2d=True)[:, 0]
            if len(samples) != count or not np.isfinite(samples).all():
                raise ValueError("Incomplete or non-finite WAV samples")
            info = {"start_seconds": start / sound.samplerate,
                    "duration_seconds": count / sound.samplerate}
            yield samples, info

    def _load_classifier(self):
        if self.model is not None:
            return
        import torch
        from transformers import AutoFeatureExtractor, AutoTokenizer, ClapModel
        torch.set_num_threads(int(self.cfg.get("torch_threads", 2)))
        device = torch.device(self.cfg.get("device", "cpu"))
        if device.type not in ("cpu", "cuda"):
            raise ValueError("Music device must be cpu or cuda[:index]")
        if device.type == "cuda":
            if not torch.cuda.is_available():
                raise RuntimeError("CUDA was requested for CLAP but is unavailable; no CPU fallback")
            index = 0 if device.index is None else device.index
            if index >= torch.cuda.device_count():
                raise RuntimeError(f"Requested CLAP CUDA device index {index} is unavailable")
        model_path = Path(self.cfg.get("clap_model_path", "models/clap"))
        if not model_path.is_dir():
            raise FileNotFoundError(f"Prepared CLAP model folder missing: {model_path}")
        model = ClapModel.from_pretrained(str(model_path), local_files_only=True)
        model = model.to(device).eval()
        tokenizer = AutoTokenizer.from_pretrained(str(model_path), local_files_only=True)
        extractor = AutoFeatureExtractor.from_pretrained(str(model_path), local_files_only=True)
        prompts = [item["prompt"] for _, item in self.candidates]
        inputs = tokenizer(prompts, padding=True, truncation=True,
                           return_tensors="pt").to(device)
        with torch.inference_mode():
            vectors = model.get_text_features(**inputs)
            vectors = torch.nn.functional.normalize(vectors, dim=-1)
        self.model, self.tokenizer, self.extractor = model, tokenizer, extractor
        self.text_vectors = vectors

    def _classify(self, windows):
        import numpy as np
        import torch
        self._load_classifier()
        device = self.cfg.get("device", "cpu")
        rows = []
        # One excerpt at a time limits CPU RAM; all excerpts are <= 10 seconds.
        for samples, _ in windows:
            inputs = self.extractor(samples, sampling_rate=48000,
                                    return_tensors="pt", truncation="rand_trunc",
                                    padding="repeatpad").to(device)
            with torch.inference_mode():
                vector = self.model.get_audio_features(**inputs)
                vector = torch.nn.functional.normalize(vector, dim=-1)
                rows.append((vector @ self.text_vectors.T).cpu().numpy()[0])
        scores = np.asarray(rows)
        if not np.isfinite(scores).all():
            raise ValueError("CLAP returned non-finite similarities")
        means = scores.mean(axis=0)
        grouped = {group: [] for group in GROUPS}
        for index, (group, item) in enumerate(self.candidates):
            grouped[group].append({
                "id": item["id"], "label": item["label"],
                "parent_ids": item.get("parent_ids", []),
                "score": float(means[index]), "score_type": "cosine_similarity",
                "window_scores": [float(v) for v in scores[:, index]],
                "reviewed": False, "assignment_status": "unreviewed_suggestion",
            })
        for group in GROUPS:
            grouped[group] = sorted(grouped[group], key=lambda x: -x["score"])[:self.top_k]
        return grouped

    def analyse(self, wav_path: Path, source_tags: dict) -> dict:
        import numpy as np
        import soundfile as sf
        import librosa
        features, feature_windows, clap_windows = [], [], []
        silence_rms = float(self.cfg.get("silence_rms_threshold", 1e-5))
        with sf.SoundFile(str(wav_path)) as sound:
            if sound.samplerate != 48000 or sound.channels != 1:
                raise ValueError("MusicAnalyzer expects mono 48 kHz WAV")
            if sound.frames < sound.samplerate:
                raise ValueError("WAV must contain at least one second of audio")
            duration = sound.frames / sound.samplerate
            for samples, info in self._windows(sound, self.cfg.get("feature_window_seconds", 30)):
                feature_windows.append(info)
                if float(np.sqrt(np.mean(samples.astype("float64") ** 2))) < silence_rms:
                    continue
                y = librosa.resample(samples, orig_sr=48000, target_sr=22050)
                tempo, beats = librosa.beat.beat_track(y=y, sr=22050)
                bpm = float(np.asarray(tempo).reshape(-1)[0])
                rms = librosa.feature.rms(y=y)[0]
                features.append({
                    **info, "estimated_bpm": bpm if bpm > 0 else None,
                    "beat_count": int(len(beats)),
                    "mean_rms_dbfs": float(20 * np.log10(max(float(np.mean(rms)), 1e-12))),
                    "mean_chroma": librosa.feature.chroma_stft(y=y, sr=22050).mean(axis=1).tolist(),
                    "mean_spectral_centroid_hz": float(librosa.feature.spectral_centroid(y=y, sr=22050).mean()),
                })
            for samples, info in self._windows(sound, self.cfg.get("clap_window_seconds", 10)):
                if float(np.sqrt(np.mean(samples.astype("float64") ** 2))) >= silence_rms:
                    clap_windows.append((samples, info))
        bpms = [x["estimated_bpm"] for x in features if x["estimated_bpm"] is not None]
        bpm = float(np.median(bpms)) if bpms else None
        enabled = bool(self.cfg.get("clap_enabled", True))
        model_status = "not_configured" if not enabled else "not_run_silent_samples"
        suggestions = {group: [] for group in GROUPS}
        if enabled and clap_windows:
            suggestions = self._classify(clap_windows)
            model_status = "uncalibrated_suggestions"
        return {
            "status": "complete" if features and model_status == "uncalibrated_suggestions" else "partial",
            "source_tags": source_tags,
            "measurements": {
                "duration_seconds": duration, "estimated_bpm": bpm,
                "tempo_window_estimates": bpms,
                "tempo_disagreement": bool(bpms and max(bpms) - min(bpms) > 0.10 * bpm),
                "musical_key": None, "key_status": "not_implemented",
                "window_measurements": features, "method": f"librosa-{librosa.__version__}",
                "level_note": "RMS dBFS is signal level, not LUFS or perceived energy.",
            },
            "suggestions": suggestions,
            "model_id": self.cfg.get("clap_model_id", "laion/clap-htsat-unfused"),
            "model_revision": self.cfg.get("clap_revision"), "model_status": model_status,
            "taxonomy_version": self.taxonomy.get("version"),
            "analysis_windows": {"features": feature_windows,
                                 "classifier": [info for _, info in clap_windows]},
            "assignment_status": "suggestions_only" if model_status == "uncalibrated_suggestions" else "no_reliable_assignment",
            "limitations": ["Cosine scores are not probabilities or calibrated confidence.",
                            "No automatic genre, mood, language or age assignment is authoritative.",
                            "Tempo can be half/double time; windows can miss other song sections.",
                            "Popularity, country, year and Local Hero activity are external metadata."],
        }
