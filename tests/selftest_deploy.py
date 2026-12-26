#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""部署脚本的保护网回归测试。

只在临时项目里运行 `部署.sh` 的副本，ssh/scp/check.sh 全部是假程序，
不连接真实盒子，也不会递归执行真实部署。
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "部署.sh"
BASH = shutil.which("bash") or "bash"


class Checker:
    def __init__(self) -> None:
        self.passed = 0
        self.failed = 0

    def ok(self, cond: bool, label: str, detail: str = "") -> None:
        if cond:
            self.passed += 1
            print(f"  PASS {label}")
        else:
            self.failed += 1
            print(f"  FAIL {label}")
            if detail:
                print(f"       {detail}")


def _write(path: Path, data: str | bytes, *, crlf: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        data = data.encode("utf-8")
    if crlf:
        data = data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
    path.write_bytes(data)


FAKE_SSH_PY = r'''
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

sys.stdout.reconfigure(newline="\n")
state = Path(os.environ["FAKE_STATE"])
log = state / "ssh.log"
argv = sys.argv[1:]
cmd = argv[-1] if argv else ""
with log.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({"argv": argv}, ensure_ascii=False) + "\n")

if cmd == "true":
    raise SystemExit(0)

is_hash = "while IFS= read -r p" in cmd and "md5sum" in cmd
if is_hash:
    for line in sys.stdin:
        p = line.rstrip("\r\n")
        if not p:
            continue
        try:
            raw = Path(p).read_bytes()
        except OSError:
            print(f"MISSING {p}")
        else:
            print(hashlib.md5(raw.replace(b"\r", b"")).hexdigest(), p)
    raise SystemExit(0)

mode = (state / "mode").read_text(encoding="utf-8").strip() if (state / "mode").exists() else "readonly"
if mode == "readonly":
    raise SystemExit(91)

remote_cmd = cmd
stdin_data = None
if cmd == "bash":
    stdin_data = sys.stdin.buffer.read()
    remote_cmd = stdin_data.decode("utf-8", "replace")
    if mode == "fail_backup" and "backups/deploy" in remote_cmd and "cp -a" in remote_cmd:
        raise SystemExit(66)

env = os.environ.copy()
remote_bin = os.environ.get("FAKE_REMOTE_BIN", "")
if remote_bin:
    env["PATH"] = remote_bin + os.pathsep + env.get("PATH", "")
bash = os.environ.get("FAKE_BASH", "bash")
if cmd == "bash":
    proc = subprocess.run([bash], input=stdin_data, env=env)
else:
    proc = subprocess.run([bash, "-c", cmd], env=env)
raise SystemExit(proc.returncode)
'''


FAKE_BIN_SH = '''#!/usr/bin/env bash
exec python "{py}" "$@"
'''


def _make_executable(path: Path, text: str) -> None:
    _write(path, text)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class Sandbox:
    def __init__(self) -> None:
        self._td = tempfile.TemporaryDirectory(prefix="deploy_selftest_")
        self.root = Path(self._td.name)
        self.project = self.root / "project"
        self.remote_home = self.root / "remote_home"
        self.state = self.root / "state"
        self.fakebin = self.root / "fakebin"
        self.remotebin = self.root / "remotebin"
        self.remotebin.mkdir()
        self.project.mkdir()
        self.remote_home.mkdir()
        self.state.mkdir()
        self.fakebin.mkdir()
        shutil.copyfile(DEPLOY, self.project / "部署.sh")
        self._make_project()
        self._make_mirror()
        self._make_fakes()

    def close(self) -> None:
        self._td.cleanup()

    def _make_project(self) -> None:
        p = self.project
        _write(p / "VERSION", "test\n")
        _write(p / "app/main.py", "# app\n")
        _write(p / "app/adapters/adapter.py", "# adapter\n")
        for name in ("__init__", "base", "mapping", "neware_csv", "registry"):
            _write(p / f"app/adapters/{name}.py", f"# {name}\n")
        _write(p / "app/ui/page.py", "# page\n")
        for name in ("probe", "figures", "figures_spec", "figures_data", "figures_charts",
                     "figures_mpl", "report_datasets", "report_pack", "report_pack_spec",
                     "report_pack_context", "report_pack_stats", "report_pack_cells",
                     "report_pack_blocks", "report_build", "paths",
                     "analysis_profile", "analysis_v2", "source_coverage",
                     "source_binding", "data_paths", "analysis_data", "measurement_contract", "normalized", "data_contract",
                     "data_quality", "validate"):
            _write(p / f"app/{name}.py", f"# {name}\n")
        _write(p / "tests/_bootstrap.py", "# bootstrap\n")
        _write(
            p / "tests/selftest_probe.py",
            "import os, pathlib, sys\n"
            "log = os.environ.get('FAKE_PYTEST_LOG')\n"
            "if log:\n"
            "    with open(log, 'a', encoding='utf-8') as fh: fh.write('called\\n')\n"
            "raise SystemExit(int(os.environ.get('FAKE_PYTEST_RC', '0')))\n",
        )
        _write(p / "tests/fixtures/sample.xml", "<data/>\n")
        _write(p / "tests/fixtures/neware214/sample.json", "{}\n")
        _write(p / "tests/fixtures/dev_data/channel=27-188-10-4/testid=266/steps.csv", "steps\n")
        _write(p / "tests/fixtures/dev_data/channel=27-188-10-4/testid=266/detail.csv", "detail\n")
        _write(p / "tests/fixtures/dev_data/channel=27-188-10-4/testid=266/progress.json", "{}\n")
        _write(p / "tests/fixtures/dev_data/manifest.jsonl", "{}\n")
        _write(p / "config/devices.json", "{}\n")
        _write(p / "config/mappings/neware_bts.json", "{}\n")
        _write(p / "config/step_library/catalog.json", "{}\n")
        _write(p / "config/step_library/xml/P042.xml", "<root/>\n")
        _write(p / "scripts/check_delivery.py", "# delivery\n")
        _write(
            p / "scripts/check.sh",
            "#!/usr/bin/env bash\n"
            "if [ -n \"${FAKE_CHECK_LOG:-}\" ]; then printf 'called\\n' >> \"$FAKE_CHECK_LOG\"; fi\n"
            "exit \"${FAKE_CHECK_RC:-0}\"\n",
        )
        _write(p / "scripts/crlf_probe.sh", "#!/bin/sh\necho probe\n", crlf=True)
        _write(p / "assets/echarts.min.js", "// echarts\n")
        _write(p / "assets/battery_grid_web.html", "<html></html>\n")
        _write(p / "assets/ui/app.js", "// ui\n")
        _write(p / "scaffold/换通道出报告.sh", "#!/bin/sh\necho entry\n")
        _write(p / "scaffold/top.py", "# top\n")
        _write(p / "scaffold/提示词/prompt.txt", "prompt\n")
        _write(p / "scaffold/提示词/nested/deep.txt", "deep prompt\n")
        _write(p / "model_ops/ops.py", "# ops\n")
        _write(p / "donghua/requirements.txt", "none\n")
        _write(p / "donghua/config.report-pc.example.json", "{}\n")
        _write(p / "donghua/app/app.py", "# dh app\n")
        _write(p / "donghua/app/pipeline/analyze.py", "# analyze\n")
        _write(p / "donghua/app/pipeline/nested/deep.py", "# deep\n")
        _write(p / "donghua/datasets/data.json", "{}\n")
        _write(p / "donghua/samples/metrics.json", "{}\n")
        _write(p / "app/__pycache__/sentinel.bin", b"\x00sentinel\xff")

    def _copy_to_remote(self, src_rel: str, remote_rel: str) -> None:
        src = self.project / src_rel
        dst = self.remote_home / remote_rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(src.read_bytes())

    def _make_mirror(self) -> None:
        lab = "batterylab"
        share = "jerry/batterylab-data"
        for rel in ("VERSION",):
            self._copy_to_remote(rel, f"{lab}/{rel}")
        for rel in self.project.glob("app/*.py"):
            r = rel.relative_to(self.project).as_posix()
            self._copy_to_remote(r, f"{lab}/app/{rel.name}")
        for name in ("probe", "figures", "figures_spec", "figures_data", "figures_charts",
                     "figures_mpl", "report_datasets", "report_pack", "report_pack_spec",
                     "report_pack_context", "report_pack_stats", "report_pack_cells",
                     "report_pack_blocks", "report_build", "paths",
                     "analysis_profile", "analysis_v2", "source_coverage",
                     "source_binding", "data_paths", "analysis_data", "measurement_contract", "normalized", "data_contract",
                     "data_quality", "validate"):
            self._copy_to_remote(f"app/{name}.py", f"{share}/报告工具/{name}.py")
        for name in ("__init__", "base", "mapping", "neware_csv", "registry"):
            self._copy_to_remote(f"app/adapters/{name}.py", f"{share}/报告工具/adapters/{name}.py")
        for rel in self.project.glob("app/adapters/*.py"):
            r = rel.relative_to(self.project).as_posix()
            self._copy_to_remote(r, f"{lab}/app/adapters/{rel.name}")
        for rel in self.project.glob("app/ui/**/*.py"):
            r = rel.relative_to(self.project).as_posix()
            self._copy_to_remote(r, f"{lab}/app/ui/{rel.relative_to(self.project / 'app/ui').as_posix()}")
        self._copy_to_remote("tests/_bootstrap.py", f"{lab}/tests/_bootstrap.py")
        for rel in self.project.glob("tests/selftest*.py"):
            self._copy_to_remote(rel.relative_to(self.project).as_posix(), f"{lab}/tests/{rel.name}")
        for rel in self.project.glob("tests/fixtures/*"):
            if rel.is_file():
                self._copy_to_remote(rel.relative_to(self.project).as_posix(),
                                     f"{lab}/tests/fixtures/{rel.name}")
        for rel in self.project.glob("tests/fixtures/neware214/**/*"):
            if rel.is_file():
                self._copy_to_remote(rel.relative_to(self.project).as_posix(),
                                     f"{lab}/tests/fixtures/neware214/{rel.relative_to(self.project / 'tests/fixtures/neware214').as_posix()}")
        for rel in self.project.glob("tests/fixtures/dev_data/**/*"):
            if rel.is_file():
                sub = rel.relative_to(self.project / "tests/fixtures/dev_data").as_posix()
                self._copy_to_remote(rel.relative_to(self.project).as_posix(),
                                     f"{lab}/tests/fixtures/dev_data/{sub}")
        self._copy_to_remote("config/devices.json", f"{lab}/config/devices.json")
        for rel in self.project.glob("config/mappings/*.json"):
            self._copy_to_remote(rel.relative_to(self.project).as_posix(),
                                 f"{lab}/config/mappings/{rel.name}")
            self._copy_to_remote(rel.relative_to(self.project).as_posix(),
                                 f"{share}/报告工具/mappings/{rel.name}")
        for rel in self.project.glob("config/step_library/**/*"):
            if rel.is_file():
                sub = rel.relative_to(self.project / "config/step_library").as_posix()
                self._copy_to_remote(rel.relative_to(self.project).as_posix(),
                                     f"{lab}/config/step_library/{sub}")
        for rel in self.project.glob("scripts/*.sh"):
            self._copy_to_remote(rel.relative_to(self.project).as_posix(), f"{lab}/scripts/{rel.name}")
        self._copy_to_remote("scripts/check_delivery.py", f"{lab}/scripts/check_delivery.py")
        for name in ("echarts.min.js", "battery_grid_web.html"):
            self._copy_to_remote(f"assets/{name}", f"{lab}/assets/{name}")
        for rel in self.project.glob("assets/ui/**/*"):
            if rel.is_file():
                self._copy_to_remote(rel.relative_to(self.project).as_posix(),
                                     f"{lab}/assets/ui/{rel.relative_to(self.project / 'assets/ui').as_posix()}")
        for rel in self.project.glob("scaffold/**/*"):
            if not rel.is_file():
                continue
            r = rel.relative_to(self.project).as_posix()
            sub = rel.relative_to(self.project / "scaffold").as_posix()
            self._copy_to_remote(r, f"{lab}/scaffold/{sub}")
            self._copy_to_remote(r, f"{share}/报告任务_脚手架/{sub}")
        self._copy_to_remote("scaffold/换通道出报告.sh", f"{share}/换通道出报告.sh")
        for rel in self.project.glob("model_ops/*"):
            if rel.is_file():
                self._copy_to_remote(rel.relative_to(self.project).as_posix(),
                                     f"{lab}/model_ops/{rel.name}")
        for base in ("donghua/app", "donghua/datasets", "donghua/samples"):
            for rel in self.project.glob(f"{base}/**/*"):
                if rel.is_file():
                    self._copy_to_remote(rel.relative_to(self.project).as_posix(),
                                         f"{lab}/{rel.relative_to(self.project).as_posix()}")
        for rel in ("donghua/requirements.txt", "donghua/config.report-pc.example.json"):
            self._copy_to_remote(rel, f"{lab}/{rel}")

    def _make_fakes(self) -> None:
        (self.state / "mode").write_text("readonly", encoding="utf-8")
        py = self.state / "fake_ssh.py"
        _write(py, FAKE_SSH_PY)
        _make_executable(self.fakebin / "ssh", FAKE_BIN_SH.format(py=py.as_posix()))
        _make_executable(
            self.fakebin / "scp",
            "#!/usr/bin/env bash\n"
            "printf '%s\\n' \"$*\" >> \"$FAKE_SCP_LOG\"\n"
            "exit 0\n",
        )
        _make_executable(
            self.remotebin / "cp",
            "#!/usr/bin/env bash\n"
            "n=0\n"
            "if [ -f \"$FAKE_CP_COUNT_FILE\" ]; then n=$(cat \"$FAKE_CP_COUNT_FILE\"); fi\n"
            "n=$((n + 1))\n"
            "printf '%s' \"$n\" > \"$FAKE_CP_COUNT_FILE\"\n"
            "printf '%s\\n' \"$*\" >> \"$FAKE_CP_LOG\"\n"
            "if [ \"$n\" = 1 ] && [ \"${FAKE_CP_FAIL_FIRST:-0}\" = 1 ]; then exit 1; fi\n"
            "exec /usr/bin/cp \"$@\"\n",
        )

    def env(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        env = os.environ.copy()
        if extra:
            env.update(extra)
        env["PATH"] = str(self.fakebin) + os.pathsep + env.get("PATH", "")
        env["BOX"] = "fakebox"
        env["REMOTE_HOME"] = self.remote_home.as_posix()
        env["FAKE_STATE"] = str(self.state)
        env["FAKE_SSH_LOG"] = str(self.state / "ssh.log")
        env["FAKE_SCP_LOG"] = str(self.state / "scp.log")
        env["FAKE_CHECK_LOG"] = str(self.state / "check.log")
        env["FAKE_PYTEST_LOG"] = str(self.state / "pytest.log")
        env["FAKE_BASH"] = BASH
        env["PYTHONUTF8"] = "1"
        return env

    def run(self, *args: str, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [BASH, (self.project / "部署.sh").as_posix(), *args],
            cwd=str(self.project),
            env=self.env(extra_env),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )


def test_t1_check_readonly(c: Checker) -> None:
    print("\nT1 --check 不修改本地 .sh 与缓存")
    sb = Sandbox()
    try:
        probe = sb.project / "scripts/crlf_probe.sh"
        sentinel = sb.project / "app/__pycache__/sentinel.bin"
        before_probe = probe.read_bytes()
        before_sentinel = sentinel.read_bytes()
        r = sb.run("--check")
        after_probe = probe.read_bytes() if probe.exists() else b""
        after_sentinel = sentinel.read_bytes() if sentinel.exists() else b""
        c.ok(b"\r\n" in before_probe, "夹具确实含 CRLF .sh")
        c.ok(r.returncode == 0, "--check 返回 0", f"rc={r.returncode}\n{r.stdout}\n{r.stderr}")
        c.ok(after_probe == before_probe, "CRLF .sh 字节未被修改",
             f"before={before_probe!r} after={after_probe!r}")
        c.ok(sentinel.exists() and after_sentinel == before_sentinel,
             "__pycache__ 哨兵未被删除", f"exists={sentinel.exists()}")
        scp_log = sb.state / "scp.log"
        c.ok(not scp_log.exists() or not scp_log.read_text(encoding="utf-8").strip(),
             "--check 没有调用 scp")
    finally:
        sb.close()


def _read_log(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.exists() else ""


def test_t2_tests_before_ssh(c: Checker) -> None:
    print("\nT2 正式部署先跑统一 check.sh，--check 优先")
    sb = Sandbox()
    try:
        r = sb.run(extra_env={"FAKE_CHECK_RC": "1"})
        check_log = _read_log(sb.state / "check.log")
        ssh_log = _read_log(sb.state / "ssh.log")
        scp_log = _read_log(sb.state / "scp.log")
        c.ok(r.returncode != 0, "check.sh 失败时正式部署失败", f"rc={r.returncode}\n{r.stdout}\n{r.stderr}")
        c.ok(check_log.strip() == "called", "复用 scripts/check.sh 且只调用一次", repr(check_log))
        c.ok(not ssh_log.strip(), "测试失败发生在首次 SSH 前", ssh_log)
        c.ok(not scp_log.strip(), "测试失败时没有上传", scp_log)
    finally:
        sb.close()

    sb = Sandbox()
    try:
        r = sb.run("--check", "--with-tests",
                   extra_env={"FAKE_CHECK_RC": "1", "FAKE_PYTEST_RC": "1"})
        c.ok(r.returncode == 0, "--check --with-tests 仍只核对",
             f"rc={r.returncode}\n{r.stdout}\n{r.stderr}")
        c.ok(not _read_log(sb.state / "check.log").strip(),
             "--check --with-tests 不调用 check.sh")
        c.ok(not _read_log(sb.state / "pytest.log").strip(),
             "--check --with-tests 不直接跑测试文件")
    finally:
        sb.close()


def test_t3_required_and_recursive(c: Checker) -> None:
    print("\nT3 缺必需文件/清单为空即失败，递归文件进入核对")

    for rel in ("scripts/check_delivery.py", "VERSION"):
        sb = Sandbox()
        try:
            (sb.project / rel).unlink()
            r = sb.run("--check")
            c.ok(r.returncode != 0, f"缺少 {rel} 时失败",
                 f"rc={r.returncode}\n{r.stdout}\n{r.stderr}")
            c.ok(not _read_log(sb.state / "ssh.log").strip(),
                 f"缺少 {rel} 时首次 SSH 前中止")
        finally:
            sb.close()

    sb = Sandbox()
    try:
        (sb.project / "app/ui/page.py").unlink()
        r = sb.run("--check")
        c.ok(r.returncode != 0, "必需 glob 为空时失败",
             f"rc={r.returncode}\n{r.stdout}\n{r.stderr}")
        c.ok(not _read_log(sb.state / "ssh.log").strip(),
             "必需 glob 为空时首次 SSH 前中止")
    finally:
        sb.close()

    sb = Sandbox()
    try:
        (sb.state / "mode").write_text("normal", encoding="utf-8")
        missing = [
            sb.remote_home / "batterylab/donghua/app/pipeline/nested/deep.py",
            sb.remote_home / "jerry/batterylab-data/报告任务_脚手架/提示词/nested/deep.txt",
        ]
        for p in missing:
            p.unlink()
        r = sb.run()
        out = r.stdout + r.stderr
        c.ok(r.returncode != 0, "远端缺 pipeline/提示词 深层文件时部署后核对失败",
             f"rc={r.returncode}\n{out}")
        c.ok("donghua/app/pipeline/nested/deep.py" in out,
             "失败输出点名 donghua 深层文件")
        c.ok("共享脚手架/提示词/nested/deep.txt" in out,
             "失败输出点名共享脚手架深层提示词", out)
    finally:
        sb.close()


def test_t4_backup_failure_blocks_upload(c: Checker) -> None:
    print("\nT4 备份失败必须中止，禁止上传")
    sb = Sandbox()
    try:
        (sb.state / "mode").write_text("fail_backup", encoding="utf-8")
        r = sb.run()
        out = r.stdout + r.stderr
        scp_log = _read_log(sb.state / "scp.log")
        c.ok(r.returncode != 0, "备份 ssh 非零时正式部署失败",
             f"rc={r.returncode}\n{out}")
        c.ok(not scp_log.strip(), "备份 ssh 非零时 scp 零次", scp_log)
        c.ok("_backup_" in out and "备份" in out, "失败输出打印备份 BK 路径", out)
    finally:
        sb.close()

    sb = Sandbox()
    try:
        (sb.state / "mode").write_text("normal", encoding="utf-8")
        extra = {
            "FAKE_REMOTE_BIN": str(sb.remotebin),
            "FAKE_CP_FAIL_FIRST": "1",
            "FAKE_CP_COUNT_FILE": str(sb.state / "cp.count"),
            "FAKE_CP_LOG": str(sb.state / "cp.log"),
        }
        r = sb.run(extra_env=extra)
        out = r.stdout + r.stderr
        scp_log = _read_log(sb.state / "scp.log")
        cp_log = _read_log(sb.state / "cp.log")
        count_path = sb.state / "cp.count"
        count = count_path.read_text(encoding="utf-8").strip() if count_path.exists() else "0"
        c.ok(r.returncode != 0, "远端首条 cp 失败时正式部署失败",
             f"rc={r.returncode}\n{out}")
        c.ok(not scp_log.strip(), "远端 cp 失败时 scp 零次", scp_log)
        c.ok(count == "1", "远端备份在首个 cp 失败后立即退出",
             f"cp 调用次数={count}\n{cp_log}")
        c.ok("_backup_" in out and "备份" in out, "失败输出打印备份 BK 路径", out)
    finally:
        sb.close()


def test_t5_fast_stamp(c: Checker) -> None:
    print("\nT5 --fast 只复用干净提交的完整检查通过戳")
    git = shutil.which("git")
    if not git:
        print("  SKIP  本机没有 git —— 跳过 --fast 用例")
        return
    env = dict(os.environ)
    env.update({"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})

    def commit_all(sb: Sandbox) -> str:
        for args in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "init"]):
            subprocess.run([git, "-C", str(sb.project), *args], check=True, env=env)
        return subprocess.check_output(
            [git, "-C", str(sb.project), "rev-parse", "HEAD"], text=True).strip()

    sb = Sandbox()
    try:
        (sb.state / "mode").write_text("normal", encoding="utf-8")
        r = sb.run("--fast", extra_env={"FAKE_CHECK_RC": "1"})
        out = r.stdout + r.stderr
        c.ok(r.returncode != 0 and "通过戳" in out,
             "--fast 无通过戳时失败并说明原因", out)
        c.ok(not _read_log(sb.state / "check.log").strip()
             and not _read_log(sb.state / "ssh.log").strip(),
             "--fast 无通过戳时不跑测试、不连 SSH")
    finally:
        sb.close()

    sb = Sandbox()
    try:
        # 夹具故意放 CRLF .sh 给 --check 用例；--fast 正式部署要求工作区干净，先统一为 LF 再提交
        (sb.project / "scripts/crlf_probe.sh").write_text(
            "#!/bin/sh\necho probe\n", encoding="utf-8", newline="\n")
        head = commit_all(sb)
        (sb.state / "mode").write_text("normal", encoding="utf-8")
        stamp = sb.project / "runtime/tmp/check_stamp.json"
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.write_text(json.dumps({
            "full": True, "commit": head,
            "python": f"{sys.version_info.major}.{sys.version_info.minor}",
        }), encoding="utf-8")
        r = sb.run("--fast", extra_env={"FAKE_CHECK_RC": "1"})
        out = r.stdout + r.stderr
        c.ok(r.returncode == 0,
             "干净提交 + 有效通过戳：--fast 跳过检查并部署成功", out[-800:])
        c.ok(not _read_log(sb.state / "check.log").strip(),
             "有效通过戳时未调用 check.sh", _read_log(sb.state / "check.log"))

        (sb.project / "app/main.py").write_text("# dirty\n", encoding="utf-8")
        (sb.state / "ssh.log").unlink(missing_ok=True)
        r = sb.run("--fast", extra_env={"FAKE_CHECK_RC": "1"})
        out = r.stdout + r.stderr
        c.ok(r.returncode != 0 and "通过戳" in out,
             "工作区变脏后 --fast 拒绝复用通过戳", out)
        c.ok(not _read_log(sb.state / "ssh.log").strip(),
             "--fast 失效时在 SSH 前中止")
    finally:
        sb.close()


def test_t6_dirty_gate(c: Checker) -> None:
    print("\nT6 普通部署只接受干净提交（脏树在备份/上传前中止）")
    git = shutil.which("git")
    if not git:
        print("  SKIP  本机没有 git —— 跳过脏树闸用例")
        return
    env = dict(os.environ)
    env.update({"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})
    sb = Sandbox()
    try:
        (sb.project / "scripts/crlf_probe.sh").write_text(
            "#!/bin/sh\necho probe\n", encoding="utf-8", newline="\n")
        for args in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "init"]):
            subprocess.run([git, "-C", str(sb.project), *args], check=True, env=env)
        (sb.state / "mode").write_text("normal", encoding="utf-8")

        r_clean = sb.run()
        out_clean = r_clean.stdout + r_clean.stderr
        c.ok(r_clean.returncode == 0, "干净提交普通部署成功", out_clean[-800:])
        c.ok("部署范围内无未提交改动" in out_clean, "干净提交通过脏树闸")

        (sb.project / "app/main.py").write_text("# dirty\n", encoding="utf-8")
        scp_before = _read_log(sb.state / "scp.log")
        r_dirty = sb.run()
        out = r_dirty.stdout + r_dirty.stderr
        scp_after = _read_log(sb.state / "scp.log")
        c.ok(r_dirty.returncode != 0 and "未提交改动" in out,
             "脏树普通部署失败并说明原因", out[-600:])
        c.ok(scp_after == scp_before, "脏树在任意 scp 上传前中止")
    finally:
        sb.close()


def main() -> int:
    if not DEPLOY.is_file():
        print("SKIP 本地没有 部署.sh（盒子环境不跑发布测试）")
        return 0
    c = Checker()
    test_t1_check_readonly(c)
    test_t2_tests_before_ssh(c)
    test_t3_required_and_recursive(c)
    test_t4_backup_failure_blocks_upload(c)
    test_t5_fast_stamp(c)
    test_t6_dirty_gate(c)
    print(f"\n合计：PASS {c.passed}，FAIL {c.failed}")
    return 1 if c.failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
