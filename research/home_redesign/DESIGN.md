# 홈 개편 설계와 작업 계획 (2026-12-25, 사용자 승인)

**목적:** 열자마자 시장상황 → 주도 섹터 → 주도 종목이 보이고, 메뉴가 단순해야 한다.

**검토한 안**
- A(선택): 주도 종목 = 지금 제일 강한 종목. "SEPA 통과만" 버튼으로 좁힌다.
- B: 강하면서 SEPA도 통과한 종목만. 한국 11개·미국 5개로 적고 막 뜨는 종목을 놓칠 수 있어 뺐다.

**규칙**
- 홈은 `docs/index.html`(손으로 쓴 정적 화면). 자료는 `today/data.json`, `macro.json`, `leaders/home.json`만 읽는다. 하나가 없어도 나머지는 보인다.
- 섹터·종목 기준은 주도주 지도 하나. 섹터 = 최근 1개월 평균 수익률순. 종목 = 5개 기간 중 상위 20%에 든 개수, 같으면 추세 점수순. 기본 목록은 4개 이상, 섹터를 누르면 그 섹터 상위 종목.
- 시장 결론: 200일선 위/아래로 상승장·하락장. 매크로 risk_off면 "신규 진입 관망"(기존 SEPA 규칙). 새 판정은 만들지 않는다. 오래된 매크로 자료(4일 초과)는 결론에 쓰지 않는다.
- SEPA 표는 `docs/sepa/`로 옮긴다. 다른 주소는 그대로이고 삭제한 페이지는 없다.
- 계산 규칙, 실전 기록, 자동 저장은 바꾸지 않는다.

**작업**
1. `leaders/screen.py: home(D) -> dict` 와 `docs/leaders/home.json` (테스트 `leaders/tests/test_home.py`)
2. `theme_lab/today.py: regimes(rows) -> dict` 를 자료에 추가 (테스트 `tests/test_today_page.py`)
3. `generate_dashboard.py` 출력과 상대 경로를 `docs/sepa/`로, 워크플로 3개 경로 수정
4. `docs/nav.js` 5묶음, `docs/index.html` 새 홈, 주도주 지도에 주소 인자(m, p, s)
5. 휴대폰·PC 화면 확인(자료 누락, 섹터 선택, SEPA 버튼, 시장 전환, 모든 메뉴 주소)
