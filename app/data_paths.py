"""数据目录边界校验；不读取目标内容，不创建目录。"""
from pathlib import Path


def contained_path(root: Path, candidate: Path) -> Path:
    """允许历史绝对路径，但其真实位置必须仍在授权数据根内。"""
    root, candidate = Path(root).resolve(), Path(candidate)
    if not candidate.resolve().is_relative_to(root):
        raise ValueError("source_outside_data_root")
    return candidate


def source_file(root: Path, filename: str) -> Path:
    """来源文件只能是桶内单个文件；拒绝穿越和指向桶外的符号链接。"""
    if (not isinstance(filename, str) or not filename or len(filename) > 255
            or filename in (".", "..") or "/" in filename or "\\" in filename
            or "\x00" in filename):
        raise ValueError("invalid_source_filename")
    return contained_path(root, Path(root) / filename)
