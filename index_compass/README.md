# Index Compass v2.2 (1차 MVP)

6개 자산(코스피·코스닥·S&P 500·나스닥 종합·SOX·XLV)을 "자산 + 현금" 가상 계좌로 각각 보고,
사후 수정이 없는 시장 가격 신호만으로 비중(20~100%)을 조절해 단순보유·고정 배분·단순 추세보다
나은지 검증하는 연구 코드다. 실주문 기능은 없다. 기존 SEPA 코드·워크플로·공개 페이지와 분리돼 있다.

- 설정: `config.yaml` 하나
- 원자료: `data/` (커밋 안 함). `data/dev` = ~2022-12-31, `data/sealed` = 2023-01-01~ (개발 코드는 못 읽음)
- 감사 결과: `reports/stage1/` (가격 원본은 들어 있지 않음)

## 현재 진행 상태
| 단계 | 상태 |
|---|---|
| 1 데이터 감사 | **완료 — 보고서 `reports/stage1/stage1_audit.md`, 검토 메모 `reports/stage1/REVIEW.md`** |
| 2 라벨·시간 정렬 | **완료 — 보고서 `reports/stage2/stage2_report.md`, 검토 메모 `reports/stage2/REVIEW.md`** |
| 3~5 점수·확률·비중 | **완료 — 규칙 `PREREG.md`, 결과 해석 `reports/stage3_5/REVIEW.md`** (봉인 후보: 나스닥 하나) |
| 7 봉인 검증 | **완료, 최종 판정 "제외"** (`reports/stage7/REVIEW.md`). 1차 종료, 2차로 가지 않음 |

검증을 통과하기 전에는 예측 확률이나 권장 비중을 출력하지 않는다.

## Windows PowerShell 실행 방법
저장소 최상위 폴더(`sepa-screener`)에서 실행한다.

```powershell
# 1) 가상환경 만들기 (처음 한 번)
python -m venv .venv-ic
# 2) 가상환경 켜기
.\.venv-ic\Scripts\Activate.ps1
# 3) 필요한 라이브러리 설치 (처음 한 번)
pip install -r index_compass\requirements.txt
# 4) (선택) 한국 CD91 금리를 받으려면 한국은행 ECOS 인증키를 이 창에만 넣는다 — 파일에 저장하지 않는다
$env:ECOS_API_KEY = "여기에_발급받은_키"
# 5) 자료 수집: 받은 즉시 개발/봉인 폴더로 나눠 저장
python -m index_compass.collect
# 6) 일부만 다시 받기 (예: CD91만)
python -m index_compass.collect KRCD91
# 7) 데이터 감사 표 만들기
python -m index_compass.audit
# 8) 2단계: 라벨·신호 패널 만들기 (data\derived 에 저장, 요약은 reports\stage2)
python -m index_compass.stage2
# 9) 3~5단계 백테스트(개발 구간)
python -m index_compass.backtest
# 10) 7단계 예행연습(봉인을 열지 않음)
python -m index_compass.seal
# 11) 자동 검사(회귀 테스트) 돌리기 — 인터넷 없이 합성 자료로 검사
python -m pytest index_compass\tests -q
```

## 파일
| 파일 | 하는 일 |
|---|---|
| `config.yaml` | 봉인 날짜, 비용·비중 사전 고정값, 자산·신호 출처, 공개 시점 가정 |
| `guard.py` | 봉인 폴더 읽기 차단(파이썬 open 감시), 개발 파일 날짜 초과 검사 |
| `sources.py` | 수집 어댑터(FinanceDataReader, Yahoo, FRED, ECOS). 기존 `macro.load_history` 를 호출하지 않음 |
| `collect.py` | 수집 → 개발/봉인 분리 저장 → 메타(출처·수집일·단위·시간대·실패 사유) |
| `calendars.py` | 한국·미국 거래일, 실제 마감 시각(조기 폐장·서머타임), 판단 시각, as-of 정렬 |
| `cash.py` | T-bill 할인율 → 투자수익률 변환, 휴일 포함 경과일 이자 |
| `audit.py` | 1단계 감사표와 보고서 |
| `labels.py` | 2단계 라벨(A·B·C 등), 정답 확정 시각, 라벨 성숙 필터 |
| `features.py` | 2단계 신호 가공과 판단 시각 기준 시차 정렬 |
| `execution.py` | 체결·수익 귀속·거래비용 회계 규칙(전략 없음) |
| `stage2.py` | 2단계 실행과 보고서 |
| `model.py`·`policy.py`·`backtest.py` | 3~5단계 규칙 점수, 확률 모델, 비중·비교 |
| `diagnose.py` | 판정에 쓰지 않는 사후 진단 |
| `seal.py` | 7단계 봉인 검증(기본은 예행연습, `--open`은 한 번만) |
| `tests/` | 회귀 테스트 |
