"""홈 화면용 요약: 순서, 고르는 기준, 섹터별 상위 종목."""
from leaders.screen import home


def stock(code, sector, score, n, month=0.1):
    return [code, "이름" + code, sector, "산업", 0.0, 0.0, month, 0.0, 0.0, score, -0.05, n, 1e9]


def data(stocks):
    sec = [["가", 0, 0, .05, 0, 0, .5, 9], ["나", 0, 0, .20, 0, 0, .5, 9], ["다", 0, 0, None, 0, 0, None, 1]]
    return {"만든날": "2026-12-25", "시장": {"한국": {"기준일": "2026-12-24", "섹터": sec, "종목": stocks}}}


def test_sectors_by_month_and_skip_missing():
    assert home(data([]))["markets"]["kr"]["sectors"] == [["나", .20, 9], ["가", .05, 9]]


def test_stocks_order_and_missing_score():
    s = home(data([stock("1", "가", None, 5), stock("2", "가", .7, 5), stock("3", "나", .9, 4), stock("4", "나", .99, 1)]))["markets"]["kr"]["stocks"]
    assert [x["code"] for x in s] == ["2", "1", "3", "4"]
    assert s[0] == {"code": "2", "name": "이름2", "sector": "가", "industry": "산업", "month": .1, "score": .7, "high": -.05, "periods": 5}


def test_keeps_all_leaders_and_ten_per_sector():
    s = home(data([stock(f"a{i}", "가", .5, 4) for i in range(15)] + [stock(f"b{i}", "나", i / 100, 0) for i in range(15)]))["markets"]["kr"]["stocks"]
    assert sum(x["sector"] == "가" for x in s) == 15
    assert [x["code"] for x in s if x["sector"] == "나"] == [f"b{i}" for i in range(14, 4, -1)]
