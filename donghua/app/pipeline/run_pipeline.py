# -*- coding: utf-8 -*-
"""一键跑通：契约 → 编排 → 渲染。

用法：
    python run_pipeline.py --mock     # 不调模型，快速验证版式
    python run_pipeline.py            # 真调盒子 vLLM
"""
import argparse
import subprocess
import sys
import os

HERE = os.path.dirname(os.path.abspath(__file__))


def run(cmd):
    print("\n>>>", " ".join(cmd))
    r = subprocess.run(cmd, cwd=HERE)
    if r.returncode != 0:
        sys.exit(r.returncode)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mock", action="store_true", help="不调模型，用 MOCK_L")
    ap.add_argument("--recompute", action="store_true",
                    help="先跑 metrics_contract.py（需要原始 CV/EIS/LSV 数据在 build/ 下）")
    args = ap.parse_args()
    if args.recompute:
        run([sys.executable, "metrics_contract.py"])
    else:
        print("跳过重算，直接使用 data/metrics_v2.json（要重算加 --recompute）")
    run([sys.executable, "orchestrate.py"] + (["--mock"] if args.mock else []))
    run([sys.executable, "render_report.py"])


if __name__ == "__main__":
    main()
