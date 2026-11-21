import pytest

from quant.data.symbols import Symbol


@pytest.mark.parametrize(
    "text",
    ["600519.SH", "sh600519", "SH.600519", "sh.600519", "600519", " 600519.sh "],
)
def test_parse_accepts_common_spellings(text):
    assert str(Symbol.parse(text)) == "600519.SH"


def test_conversions_to_each_source():
    s = Symbol.parse("000001.SZ")
    assert s.prefixed == "sz000001"
    assert s.baostock == "sz.000001"
    assert s.em_secid == "0.000001"
    assert s.tdx_market == 0
    assert Symbol.parse("510300.SH").em_secid == "1.510300"


@pytest.mark.parametrize(
    ("code", "expected", "kind"),
    [
        ("600519", "600519.SH", "stock"),
        ("688981", "688981.SH", "stock"),
        ("000001", "000001.SZ", "stock"),
        ("300750", "300750.SZ", "stock"),
        ("920819", "920819.BJ", "stock"),
        ("510300", "510300.SH", "fund"),
        ("588000", "588000.SH", "fund"),
        ("159915", "159915.SZ", "fund"),
        ("113052", "113052.SH", "cbond"),
        ("123121", "123121.SZ", "cbond"),
    ],
)
def test_infer_exchange_and_kind(code, expected, kind):
    symbol = Symbol.parse(code)
    assert str(symbol) == expected
    assert symbol.kind == kind


@pytest.mark.parametrize("text", ["60051", "6005190", "600519.HK", "abc", ""])
def test_parse_rejects_bad_input(text):
    with pytest.raises(ValueError):
        Symbol.parse(text)


def test_index_code_requires_explicit_kind():
    # 000300 既可能是深市股票代码段，也是沪深300 指数代码，不能靠代码判断品种
    index = Symbol.parse("000300.SH")
    with pytest.raises(ValueError):
        _ = index.kind
