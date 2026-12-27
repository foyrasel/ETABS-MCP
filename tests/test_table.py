import pytest

from open_etabs_mcp.errors import EtabsError
from open_etabs_mcp.table import MAX_CHARS, Table, View, render, to_number


def drifts() -> Table:
    rows = [["Story2", "EX", "1.10", 12.0], ["Story2", "EY", "1.35", -20.0], ["Story1", "EX", "", 8.0]]
    return Table("Drifts", ["Story", "OutputCase", "Ratio", "Drift"], rows, ["", "", "", "mm"])


def body(out: str) -> list[str]:
    return out.split("\n\n")[1].split("\n")


def test_filters_and_units():
    out = render(drifts(), View(filters=[{"column": "ratio", "op": "gt", "value": 1.05}]))
    assert "3 rows read from ETABS, 2 match" in out
    assert body(out) == ["Story\tOutputCase\tRatio\tDrift [mm]", "Story2\tEX\t1.10\t12", "Story2\tEY\t1.35\t-20"]
    assert len(body(render(drifts(), View(filters=[{"column": "Ratio", "value": "1.1"}])))) == 2
    assert len(body(render(drifts(), View(filters=[{"column": "Story", "op": "ne", "value": "STORY1"}])))) == 3


def test_envelope_names_where_each_extreme_is():
    out = render(drifts(), View(envelope={"columns": ["Drift"], "group_by": ["Story"]}))
    assert body(out)[1:] == [
        "Story2\tDrift\tmm\t12\tOutputCase=EX\t-20\tOutputCase=EY",
        "Story1\tDrift\tmm\t8\tOutputCase=EX\t8\tOutputCase=EX",
    ]
    assert "do not act together" in out


@pytest.mark.parametrize(
    ("order", "by", "want"),
    [
        ("abs_desc", "Drift", ["-20", "12", "8"]),
        ("asc", "Ratio", ["1.10", "1.35", ""]),
        ("desc", "Ratio", ["1.35", "1.10", ""]),
    ],
)
def test_sorting_puts_rows_without_a_number_last(order, by, want):
    out = render(drifts(), View(sort_by=by, order=order, columns=[by, "Story"]))
    assert [line.split("\t")[0] for line in body(out)[1:]] == want


def test_a_page_says_it_is_not_everything():
    assert "Showing 2 to 2 of 3. This is NOT all of them" in render(drifts(), View(limit=1, offset=1))
    assert "Nothing at offset 9: there are 3 rows" in render(drifts(), View(offset=9))
    long = Table("T", ["a"], [["x" * 200]] * 900)
    out = render(long, View(limit=900))
    assert len(out) < MAX_CHARS + 1000 and "NOT all of them" in out


def test_a_wrong_column_is_answered_with_the_right_ones():
    with pytest.raises(EtabsError, match="Story, OutputCase, Ratio, Drift"):
        render(drifts(), View(sort_by="Drft"))


def test_only_plain_numbers_count():
    assert to_number("-1.5E-03") == -0.0015
    assert to_number("+2.") == 2
    assert [to_number(v) for v in ("1,234", "", "nan", "1_0", None, True)] == [None] * 6
