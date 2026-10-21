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

DEFAULT_PROMPT = ("以下是电池实验室的对话，可能提到：通道十杠一、十杠二，电芯，"
                  "生成分析报告，SOH，库伦效率，容量保持率，比容量。")

# ★ 盒子没有 python3-venv（ensurepip 不可用）：依赖用 pip --target 装在
#   同目录 .asr_pkgs/，这里把它加进 sys.path —— 这样系统 python3 也能直接跑。
_PKGS = Path(__file__).resolve().parent / ".asr_pkgs"
if _PKGS.is_dir() and str(_PKGS) not in sys.path:
    sys.path.insert(0, str(_PKGS))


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
    ap.add_argument("--prompt", default=DEFAULT_PROMPT,
                    help="热词提示（实测能显著改善「十杠一/电芯」这类术语）")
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
        # ★ 这份 IR 的 generation_config.json 里 lang_to_id 的键是 `<|zh|>` 形式
        #   （直接传 "zh" 会报 "'language' zh must be provided in ... lang_to_id"）。
        token = a.lang if a.lang.startswith("<|") else f"<|{a.lang}|>"
        try:
            res = pipe.generate(raw, language=token, initial_prompt=a.prompt)
        except TypeError:                          # 老版本没有 initial_prompt / language
            try:
                res = pipe.generate(raw, language=token)
            except TypeError:
                res = pipe.generate(raw)
        except RuntimeError as exc:                # 语言不在表里 → 让模型自己判
            if "lang_to_id" in str(exc) or "language" in str(exc):
                try:
                    res = pipe.generate(raw, initial_prompt=a.prompt)
                except TypeError:
                    res = pipe.generate(raw)
            else:
                raise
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
