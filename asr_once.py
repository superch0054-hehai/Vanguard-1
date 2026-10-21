#!/usr/bin/env python3
"""盒子本地语音识别：读 16k 单声道 WAV → OpenVINO Whisper → 一行 JSON（stdout）。

    python asr_once.py --wav a.wav --model ~/batterylab/asr/whisper-base-int8-ov
    python asr_once.py --selftest --model …

★ 只跑在 `~/batterylab/.venv_asr` 里（openvino/numpy 不进系统 Python）。
"""
import argparse
import json
import sys
import time
import wave
from pathlib import Path


def read_wav(path) -> list:
    """16k / 单声道 / PCM16 → [-1,1] 的 float32（numpy 数组）。"""
    import numpy as np
    with wave.open(str(path), "rb") as w:
        if w.getnchannels() != 1 or w.getsampwidth() != 2 or w.getframerate() != 16000:
            raise ValueError(f"WAV 必须是 16k/单声道/PCM16，收到 "
                             f"{w.getframerate()}Hz/{w.getnchannels()}ch/"
                             f"{w.getsampwidth() * 8}bit")
        data = w.readframes(w.getnframes())
    return np.frombuffer(data, dtype="<i2").astype("float32") / 32768.0


def make_pipe(model_dir):
    """ASRPipeline 优先（新版），退回 WhisperPipeline（旧版仍是官方 API）。"""
    import openvino_genai as ov
    cls = getattr(ov, "ASRPipeline", None) or getattr(ov, "WhisperPipeline", None)
    if cls is None:
        raise RuntimeError("openvino_genai 里既没有 ASRPipeline 也没有 WhisperPipeline")
    return cls(str(model_dir), "CPU")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="本地 WAV → 文字（OpenVINO Whisper）")
    ap.add_argument("--wav", help="16k 单声道 PCM16 WAV")
    ap.add_argument("--model", required=True, help="OpenVINO IR 模型目录")
    ap.add_argument("--lang", default="zh", help="语言（默认 zh）")
    ap.add_argument("--selftest", action="store_true", help="用 1 秒静音验证加载+推理")
    a = ap.parse_args(argv)
    if not a.selftest and not a.wav:
        ap.error("--wav 或 --selftest 必须给一个")

    model = Path(a.model)
    if not model.is_dir():
        print(json.dumps({"error": f"模型目录不存在：{model}"}, ensure_ascii=False),
              file=sys.stderr)
        return 2

    try:
        import numpy as np
        raw = np.zeros(16000, dtype="float32") if a.selftest else read_wav(a.wav)
    except Exception as exc:                       # noqa: BLE001 —— 一律转成一行 JSON
        print(json.dumps({"error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False),
              file=sys.stderr)
        return 2

    try:
        t0 = time.time()
        pipe = make_pipe(model)
        load_s = time.time() - t0
        t1 = time.time()
        try:
            res = pipe.generate(raw, language=a.lang)
        except TypeError:                          # 老版本没有 language kwarg
            res = pipe.generate(raw)
        infer_s = time.time() - t1
        text = str(res).strip()
    except Exception as exc:                       # noqa: BLE001
        print(json.dumps({"error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False),
              file=sys.stderr)
        return 2

    if a.selftest:
        print(json.dumps({"selftest": "ok", "load_s": round(load_s, 3),
                          "infer_s": round(infer_s, 3)}, ensure_ascii=False))
    else:
        print(json.dumps({"text": text, "elapsed_s": round(load_s + infer_s, 3)},
                         ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
