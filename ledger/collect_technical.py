"""기술적 신호 실행 직후 호출: 이번 판정을 원장에 한 번 고정한다. (python -m ledger.collect_technical --market KR|US|ALL)

이번 실행이 만든 technical_signals/output을 읽는다. docs/technical/data는 이 단계 뒤에 갱신되므로 그것을 읽으면 직전 실행 결과가 기록된다
(2026-10-10~12-25 기록이 그랬다)."""
from __future__ import annotations

import argparse
import datetime as dt

from . import adapters, config


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--market", default="ALL", choices=["KR", "US", "ALL"])
    args = p.parse_args()
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    markets = ("kr", "us") if args.market == "ALL" else (args.market.lower(),)
    for market in markets:
        added = adapters.ingest_technical(market, config.ROOT / "technical_signals" / "output" / f"latest_{market}.json", now)
        print(f"ledger: technical/{market} 신규 원장 파일 {added}개")


if __name__ == "__main__":
    main()
