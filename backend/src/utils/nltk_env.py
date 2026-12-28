"""NLTK 数据目录自愈：把语料复制到权限私有的可读目录。

背景：nltk 3.9+ 会拒绝读取组/他人可写的数据目录（开发栈挂载卷在容器内
常是 777），而 pymilvus BM25 默认分析器依赖 stopwords；缺失时稀疏向量
静默退化甚至上传失败。这里在启动/BM25 初始化前自动检查并准备私有副本，
不依赖人工进入容器复制或手工 chmod。
"""

from __future__ import annotations

import logging
import os
import shutil
import stat
import threading
from pathlib import Path
from typing import Iterable, Optional

logger = logging.getLogger("rag_system")

_LOCK = threading.Lock()
_ENSURED: Optional[str] = None
_PRIVATE_MASK = stat.S_IWGRP | stat.S_IWOTH


def _has_corpus(path: Path) -> bool:
    corpora = path / "corpora"
    return (corpora / "stopwords").exists() or (corpora / "stopwords.zip").exists()


def _is_private(path: Path) -> bool:
    # Windows 没有 POSIX 组/他人写权限位，nltk 的权限强制也仅针对 POSIX
    if os.name == "nt":
        return path.is_dir()
    try:
        return not (path.stat().st_mode & _PRIVATE_MASK)
    except OSError:
        return False


def _is_usable(path: Path) -> bool:
    return path.is_dir() and _has_corpus(path) and _is_private(path)


def _chmod_private(root: Path) -> None:
    for current, dirs, files in os.walk(root):
        base = Path(current)
        for name in dirs:
            target = base / name
            try:
                os.chmod(target, target.stat().st_mode & ~_PRIVATE_MASK)
            except OSError:
                pass
        for name in files:
            target = base / name
            try:
                os.chmod(target, target.stat().st_mode & ~_PRIVATE_MASK)
            except OSError:
                pass
    try:
        os.chmod(root, root.stat().st_mode & ~_PRIVATE_MASK)
    except OSError:
        pass


def _candidate_sources() -> list[Path]:
    candidates: list[Path] = []
    env_source = os.environ.get("NLTK_DATA_SOURCE") or ""
    for raw in env_source.split(os.pathsep):
        if raw:
            candidates.append(Path(raw))
    candidates.append(Path("/app/data/nltk_data"))
    candidates.append(Path(__file__).resolve().parents[2] / "data" / "nltk_data")
    return candidates


def _candidate_targets() -> list[Path]:
    targets: list[Path] = []
    for raw in (os.environ.get("NLTK_DATA") or "").split(os.pathsep):
        if raw:
            targets.append(Path(raw))
    targets.append(Path("/tmp/zhilan_nltk_data"))
    return targets


def _register_nltk_path(target: Path) -> None:
    try:
        import nltk

        value = str(target)
        if value not in nltk.data.path:
            nltk.data.path.insert(0, value)
    except Exception:  # noqa: BLE001 —— nltk 缺失时不阻塞启动
        pass


def ensure_nltk_data(
    *,
    sources: Optional[Iterable[Path]] = None,
    targets: Optional[Iterable[Path]] = None,
) -> Optional[str]:
    """确保存在一个权限私有且包含 stopwords 的 NLTK 数据目录。"""
    global _ENSURED
    with _LOCK:
        source_list = [Path(item) for item in (sources if sources is not None else _candidate_sources())]
        target_list = [Path(item) for item in (targets if targets is not None else _candidate_targets())]
        for target in target_list:
            if _is_usable(target):
                _register_nltk_path(target)
                _ENSURED = str(target)
                return _ENSURED
        source = next((item for item in source_list if _has_corpus(item)), None)
        if source is None:
            logger.warning(
                "NLTK 数据源缺失：未找到 corpora/stopwords（检查 /app/data/nltk_data 挂载）"
            )
            return None
        for target in target_list:
            try:
                if target.exists() and not target.is_dir():
                    continue
                target.mkdir(parents=True, exist_ok=True)
                shutil.copytree(source, target, dirs_exist_ok=True)
                _chmod_private(target)
                if not _is_usable(target):
                    continue
                _register_nltk_path(target)
                _ENSURED = str(target)
                logger.info("NLTK 数据已复制到私有目录: %s", target)
                return _ENSURED
            except OSError as exc:
                logger.warning("准备 NLTK 私有数据目录失败 %s: %s", target, exc)
        return None
