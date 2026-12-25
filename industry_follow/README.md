# 산업 따라가기 실전 기록

최근 12개월 동안 가장 많이 오른 미국 산업 5개를 매달 저장하고, 앞으로의 실제 성과를 시장과 비교한다. 과거 검증(`research/strategy_search/REPORT.md`)에서 합격하지 못한 규칙이라 참고·관찰용이다. 매수 신호가 아니다.

- 지금 결과: `results/latest.md` / 저장된 기록: `history/연-월.json`(고치지 않는다) / 규칙: `PREREG.md`
- 자동 실행: `.github/workflows/industry_follow.yml`. 매달 1~6일 12:23(한국 시각)에 돌고, 이미 저장한 달은 다시 쓰지 않는다. GitHub 사정으로 몇 시간 늦을 수 있다. master에 있을 때만 예약이 돈다.
- 직접 실행(PowerShell, 저장소 폴더에서): `python -m industry_follow.run` (최신 시세로 결과 화면을 다시 만든다. 1~6일에는 그 달 기록도 저장한다)
