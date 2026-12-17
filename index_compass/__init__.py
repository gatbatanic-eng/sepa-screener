"""Index Compass v2.2 — 지수별 비중 조절 연구 (1차 MVP).

패키지를 불러오는 순간 봉인 폴더(data/sealed) 읽기 차단 장치가 켜진다.
봉인 자료는 7단계 봉인 검증에서 guard.unseal() 안에서만 읽을 수 있다.
"""
from .guard import install_open_guard

install_open_guard()
