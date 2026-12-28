# 주가·지수 예측 시스템 구현 계획

> 실행: superpowers:executing-plans 방식으로 이 세션에서 순서대로 구현한다.

**Goal:** 매주 80% 예상 범위를 기록하고, 만기에 채점하고, 범위 폭을 보정하는 화면 딸린 시스템.
**Architecture:** 순수 계산(`model`·`score`·`calibrate`)과 입출력(`prices`·`main`)을 나눈다. 예측 원본은 한 번만 쓰고, 화면은 원본·채점·보정 파일에서 매번 다시 만든다.
**Tech Stack:** Python 3.11, pandas, numpy, yfinance, 정적 HTML, GitHub Actions.
**Spec:** `../FORECAST.md`

## Global Constraints
- 기간 5·20·60거래일, 80% 범위, 혼합 0.6/0.4, span 30, 최소 장기 250일, 최소 기록 750일
- 방향 확률 당김 20개분, 5%p 미만이면 "방향 신호 없음"
- 판단 조건: 완료 30건 **그리고** 겹치지 않는 구간 5개. 보정 28일마다 ±10%, 0.7~1.5배
- 예측 원본과 끝난 채점은 수정하지 않는다. 소급 기록하지 않는다. 과거 재현과 실전은 합치지 않는다.

## Review Focus (각 항목은 해당 작업의 테스트로 고정)
1. 금요일 휴장: 첫 실행은 보류, 마지막 실행은 그 주의 마지막 종가로 기록
2. 평일 수동 실행: 새 예측을 기록하지 않음
3. 중간에 액면분할: 수익률이 왜곡되지 않음
4. 한 종목만 수집 실패: 나머지는 기록하고 그 종목은 사유를 남김
5. 채점 자료가 늦게 도착: 채점 불가로 굳히지 않고 다시 시도

## 작업
- [x] **1. 예측 계산** `forecast/config.yaml`, `config.py`, `model.py`
  - `forecast_at(close, h, pos=-1) -> dict | None`, `replay(close, h) -> list[dict]`, `apply_multiplier(raw, m) -> [lo, mid, hi]`
- [x] **2. 기록** `prices.py`, `record.py`
  - `fetch(symbols, now) -> dict[str, Series]`, `make_record(...) -> dict | None`, `write_once(path, obj) -> bool`
- [x] **3. 채점·보정** `score.py`, `calibrate.py`
  - `score_item(item, actual) -> dict`, `mature(...)`, `summarize(rows, key) -> dict`, `step(old, needs) -> float`, `update(...) -> dict`
- [x] **4. 실행·화면** `main.py`, `docs/forecast/index.html`, `docs/nav.js`, `.github/workflows/forecast.yml`, `.gitignore`
  - `run(now, final, root, fetch) -> dict`
- [x] **5. 확인** `python -m unittest tests.test_forecast`, 실제 가격으로 임시 폴더 실행, 화면 확인
