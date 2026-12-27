# Claude 작업 메모

- **TQQQ 변동성조절 운용 / 라오어 백테스트 작업**을 이어받는 세션은 `laoer_backtest/CLAUDE.md`부터 읽는다. 현재 규칙, 계좌 상태, 매일 아침 보고 절차, 체결 반영 방법, 연구 기록이 정리되어 있다.
- **주도주(미니버스식 추세추종) 백테스트**를 이어받으면 `research/leader_backtest/RESEARCH.md`를 먼저 읽는다. 고정 규칙, 실행 이력, 결과, 한계, 다음 후보가 있다.
- **Index Compass(지수별 비중 조절 연구, v2.2 지시서)**를 이어받으면 `index_compass/README.md`와 `index_compass/reports/stage1/REVIEW.md`, `index_compass/reports/stage2/REVIEW.md`, `index_compass/reports/stage3_5/REVIEW.md`를 먼저 읽는다. 원자료(`index_compass/data/`)는 커밋하지 않고, 1차는 봉인 검증 "제외"로 끝났다(`index_compass/reports/stage7/REVIEW.md`). 2023-01~2026-11 구간을 다른 모델로 다시 채점하지 않는다.
- **공개 전략 비교(HAA·영구 포트폴리오·듀얼 모멘텀 등 8종)**를 이어받으면 `research/published_strategies/REPORT.md`와 `PREREG.md`를 먼저 읽는다. 2023년 이후 자료는 아직 열지 않았다.
- **주도주 지도(일·주·월·분기·연 단위 주도 섹터·산업·종목)**를 이어받으면 `leaders/README.md`와 `leaders/PREREG.md`를 먼저 읽는다. 사용자는 자산배분이 아니라 주식 스크리너를 원한다. 2023년 이후 적중 여부는 채점하지 않았고, 2026-12-23부터 `leaders/history`에 쌓는 실전 기록만 채점한다. 저장된 기록은 고치지 않는다.
- **전략 탐색(수익률·승률이 유의미한 주식 선별 규칙 찾기)**을 이어받으면 `research/strategy_search/REPORT.md`와 `PREREG.md`를 먼저 읽는다. 4라운드 300개 모두 탈락했고 2023년 이후는 열지 않았다. 새 자료 없이 라운드를 더하지 않는다.
- **산업 따라가기 실전 기록(매달 미국 산업 상위 5개 저장·채점)**을 이어받으면 `industry_follow/README.md`와 `PREREG.md`를 먼저 읽는다. 저장된 기록과 규칙은 고치지 않고, 12개월 전에는 판단하지 않는다. 2023-01~2026-12 성과는 계산하지 않는다.
- **홈 화면·메뉴 개편**을 이어받으면 `research/home_redesign/DESIGN.md`를 먼저 읽는다. 홈은 `docs/index.html`(손으로 쓴 화면), 메뉴는 `docs/nav.js`의 GROUPS, SEPA 표는 `docs/sepa/`(생성물)이다.
- **20일선 눌림목 백테스트(한국 전 종목)**를 이어받으면 `research/pullback20/LONG_REPORT.md`와 `README.md`를 먼저 읽는다. 코스피 60일선 조건은 2010~2025-09 시험에서 불합격했다. VIX<20·VIX≥30·공포탐욕<25 조건도 2001~2025-09 시험에서 불합격했다(`VIX_REPORT.md`). VIX≥40은 9번뿐인 탐색 결과로, 눌림목이 아니라 지수 진입 쪽에서만 좋아 보였다. 공포탐욕≤20(탐색)은 눌림목·지수 모두 뚜렷한 이점이 없었다. 같은 구간에서 조건만 바꿔 다시 고르지 않는다.
