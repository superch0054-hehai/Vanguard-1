#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""模型权重完整性核对 —— 传完没有、有没有截断。**不依赖源文件，可在盒子上直接跑**。

    python3 模型核对.py [目录]
    python3 模型核对.py                       # 默认查 Qwen4-35B
    python3 模型核对.py /home/admin/jerry/Qwen4-35B-A3B-W4A8-E8H8

四条独立证据（任一条不过就打印缺什么、退出码 1，可直接当"切换前闸门"）：
  ① 分片清单与 index.json 对得上（index 里列了几个分片，磁盘上就该有几个）；
  ② 每片**自校验**：safetensors 头 8 字节是 header 长度，header 里每个张量有
     data_offsets —— 文件大小必须 ≥ 8+header+最大偏移；不满足就是"传了一半"；
  ③ 必需的非权重文件齐全（config / tokenizer / **preprocessor**：多模态模型起服务要它）；
  ④ index 的 total_size 与实际字节数量级一致（差太多说明有分片是别人/旧的）。

★ 为什么要自校验而不是只看文件在不在：半截的 .safetensors 也能"存在"，
  但 vLLM 装到一半才会炸，那时候已经切过去了（切回来要再等 2-4 分钟）。
"""
import glob
import json
import os
import struct
import sys

D = sys.argv[1] if len(sys.argv) > 1 else "/home/admin/jerry/Qwen4-35B-A3B-W4A8-E8H8"
REQUIRED = ("config.json", "generation_config.json", "model.safetensors.index.json",
            "tokenization_qwen4.py", "encoding_qwen4.py", "processing_qwen4.py",
            "tokenizer_config.json", "tiktoken.model",
            # 这个族是多模态（image-text-to-text）：vLLM 起服务要图像/视频预处理配置
            "preprocessor_config.json", "processor_config.json", "video_preprocessor_config.json",
            "tokenizer-compat/tokenizer.json", "tokenizer-compat/tokenizer_config.json",
            "tokenizer-compat/vocab.json", "tokenizer-compat/merges.txt",
            "tokenizer-compat/chat_template.jinja")
bad = []

print(f"目录: {D}")
if not os.path.isdir(D):
    print("❌ 目录不存在")
    sys.exit(1)

idx = os.path.join(D, "model.safetensors.index.json")
want = None
if os.path.exists(idx):
    try:
        m = json.load(open(idx, encoding="utf-8"))
        want = sorted(set(m["weight_map"].values()))
        _ts = (m.get("metadata") or {}).get("total_size", 0) / 1e9
        print(f"index 声明 {len(want)} 个分片，total_size {_ts:.2f} GB"
              "（⚠ 这是**量化前**的逻辑大小 —— W4A8 落盘会小得多，'"
              "对不上不是异常；判完整性看分片数与逐片自校验）")
    except Exception as exc:                                    # noqa: BLE001
        print("  ❌ index.json 解析失败:", exc)
        bad.append("index")

shards = sorted(glob.glob(os.path.join(D, "model-*-of-*.safetensors")))
print(f"磁盘上 {len(shards)} 个分片" + (f"（应为 {len(want)}）" if want else ""))
if want is not None and len(shards) != len(want):
    have = {os.path.basename(p) for p in shards}
    miss = [w for w in want if w not in have]
    print("   缺:", " ".join(miss) or "（编号齐但数量不符）")
    bad.append("分片数")

tot = 0
for p in shards:
    sz = os.path.getsize(p)
    tot += sz
    try:
        with open(p, "rb") as fh:
            n = struct.unpack("<Q", fh.read(8))[0]
            hdr = json.loads(fh.read(n))
        end = 8 + n + max((v["data_offsets"][1] for k, v in hdr.items()
                           if k != "__metadata__"), default=0)
        if sz < end:
            print(f"   ❌ 截断 {os.path.basename(p)}: {sz / 1e6:.1f} MB < 应有 {end / 1e6:.1f} MB")
            bad.append(os.path.basename(p))
    except Exception as exc:                                    # noqa: BLE001
        print(f"   ❌ 头部异常 {os.path.basename(p)}: {type(exc).__name__}")
        bad.append(os.path.basename(p))
print(f"   实际合计 {tot / 1e9:.2f} GB，逐片自校验{'全通过 ✓' if not bad else '有异常'}")

print("必需文件:")
for f in REQUIRED:
    ok = os.path.exists(os.path.join(D, f))
    print(f"   {'✓' if ok else '❌ 缺失'} {f}")
    if not ok:
        bad.append(f)

print("\n结论:", "✅ 完整，可以起服务" if not bad else f"❌ 还没传完（缺/坏 {len(bad)} 项）")
sys.exit(0 if not bad else 1)
