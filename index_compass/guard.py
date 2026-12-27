"""봉인 폴더 접근 차단.

- 개발용 코드는 data/sealed 아래 파일을 '읽을' 수 없다. 읽으면 SealedAccessError.
- 파이썬 감사 훅(sys.addaudithook)으로 open() 자체를 검사하므로 pandas.read_csv 등
  어떤 경로로 읽어도 막힌다. 수집기(collect.py)의 '쓰기'는 허용한다.
- 7단계 봉인 검증만 `with unseal("사유"):` 안에서 읽는다.
- read_dev_csv 는 개발 파일의 마지막 날짜가 dev_end_date 를 넘으면 DevLeakError.
"""
from __future__ import annotations

import os
import sys
import threading
from contextlib import contextmanager
from pathlib import Path

import pandas as pd

from .settings import dev_end, path_of


class SealedAccessError(PermissionError):
    pass


class DevLeakError(RuntimeError):
    pass


_state = threading.local()
_installed = False


def _unsealed() -> bool:
    return getattr(_state, "unsealed", False)


def _sealed_root() -> str:
    return os.path.normcase(str(path_of("sealed")))


def is_sealed_path(p) -> bool:
    try:
        rp = os.path.normcase(os.path.realpath(os.fspath(p)))
    except TypeError:  # 파일 디스크립터(int) 등
        return False
    root = _sealed_root()
    return rp == root or rp.startswith(root + os.sep)


def _is_read(mode, flags) -> bool:
    if isinstance(mode, str):
        return not any(c in mode for c in "wax")  # 'r', 'rb', 'r+' 는 읽기
    if isinstance(flags, int):
        return (flags & (os.O_WRONLY | os.O_RDWR)) != os.O_WRONLY
    return True


def _hook(event, args):
    if getattr(_state, "in_hook", False):  # 훅 안에서 설정 파일을 여는 경우 재귀 방지
        return
    _state.in_hook = True
    try:
        _check(event, args)
    finally:
        _state.in_hook = False


def _check(event, args):
    if event == "open" and not _unsealed():
        path, mode, flags = (list(args) + [None, None, None])[:3]
        if path is not None and not isinstance(path, int) and _is_read(mode, flags) and is_sealed_path(path):
            raise SealedAccessError(f"봉인 자료 읽기 차단: {path} (7단계 unseal() 밖)")
    elif event in ("os.listdir", "os.scandir") and not _unsealed():
        path = args[0] if args else None
        if path is not None and not isinstance(path, int) and is_sealed_path(path):
            raise SealedAccessError(f"봉인 폴더 목록 조회 차단: {path}")


def install_open_guard() -> None:
    global _installed
    if not _installed:
        sys.addaudithook(_hook)  # 한 번 설치하면 프로세스 끝까지 유지된다
        _installed = True


def data_end() -> pd.Timestamp:
    """지금 허용된 자료의 끝. 평소에는 dev_end_date, unseal(end=...) 안에서는 평가 종료일."""
    return getattr(_state, "end", None) or dev_end()


@contextmanager
def unseal(reason: str, end=None):
    """7단계 봉인 검증 전용. 사유를 반드시 남긴다. end 를 주면 read_dev_csv 가 그 날까지 이어 읽는다."""
    if not reason or len(reason.strip()) < 5:
        raise ValueError("unseal 사유를 적어야 한다")
    _state.unsealed, _state.end = True, (pd.Timestamp(end) if end is not None else None)
    try:
        yield
    finally:
        _state.unsealed, _state.end = False, None


def dev_file(name: str) -> Path:
    p = (path_of("dev") / f"{name}.csv").resolve()
    if is_sealed_path(p) or path_of("dev") not in p.parents:
        raise SealedAccessError(f"개발 폴더 밖 경로: {p}")
    return p


def read_dev_csv(name: str) -> pd.DataFrame:
    """개발 자료 읽기. 봉인 폴더 경로나 dev_end_date 초과 자료는 에러."""
    df = pd.read_csv(dev_file(name), index_col=0, parse_dates=True)
    if len(df) and df.index.max() > dev_end():
        raise DevLeakError(f"{name}: 개발 파일에 {df.index.max().date()} 자료(> dev_end_date)")
    if _unsealed() and getattr(_state, "end", None) is not None:
        more = pd.read_csv(path_of("sealed") / f"{name}.csv", index_col=0, parse_dates=True)
        df = pd.concat([df, more[more.index <= _state.end]])
    return df
