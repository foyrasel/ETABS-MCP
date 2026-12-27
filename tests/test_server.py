"""The tools, called as an AI app calls them, against the stand-in for ETABS."""

import asyncio
import time

import pytest
from mcp import Client

from fake_etabs import CONSTANTS, FakeEtabs
from open_etabs_mcp.errors import EtabsError
from open_etabs_mcp.etabs import Connection
from open_etabs_mcp.server import create_server


class App:
    """An AI app connected to the server, one call at a time."""

    def __init__(self, etabs: FakeEtabs | None, read_only=False, wait=5.0, backup=True, launch=None):
        def attach():
            if etabs is None:
                raise EtabsError("Couldn't attach to ETABS.")
            return etabs, CONSTANTS

        self.connection = Connection(attach, launch or attach, wait, backup)
        self.server = create_server(self.connection, read_only)

    def do(self, *calls):
        async def go():
            async with Client(self.server) as client:
                return [await client.call_tool(name, args) for name, args in calls]

        return [(r.content[0].text, bool(r.is_error)) for r in asyncio.run(go())]

    def ok(self, name, **args):
        ((text, error),) = self.do((name, args))
        assert not error, text
        return text

    def refused(self, name, **args):
        ((text, error),) = self.do((name, args))
        assert error, text
        return text


@pytest.fixture
def etabs(tmp_path):
    model = tmp_path / "Tower.EDB"
    model.write_bytes(b"the model as saved")
    return FakeEtabs(str(model))


@pytest.fixture
def app(etabs):
    return App(etabs)


def tools(app):
    async def go():
        async with Client(app.server) as client:
            return (await client.list_tools()).tools

    return asyncio.run(go())


# ---- what is offered


def test_changing_tools_are_marked_and_can_be_switched_off(etabs):
    every = {t.name: t.annotations for t in tools(App(etabs))}
    reading = {t.name for t in tools(App(etabs, read_only=True))}
    assert reading == {n for n, a in every.items() if a.read_only_hint}
    assert set(every) - reading == {
        "etabs_start",
        "etabs_api_change",
        "etabs_edit_table",
        "etabs_run_analysis",
        "etabs_run_design",
    }
    assert every["etabs_api_change"].destructive_hint


def test_read_only_can_not_be_got_round(etabs):
    app = App(etabs, read_only=True)
    assert "switched off" in app.refused("etabs_api_read", path="FrameObj.SetSection", args={"Name": "1"})
    assert "switched off (read only)" in app.ok("etabs_status")


# ---- reading


def test_status_gives_the_file_but_not_its_folder(app, tmp_path):
    out = app.ok("etabs_status")
    assert "ETABS 22.1.0" in out and "Model: Tower.EDB" in out and "Present units: kN_m_C" in out
    assert "Load cases with results: Dead, EX\n" in out
    assert str(tmp_path) not in out


def test_loads_and_selection(app):
    assert "Load combinations (1):\nComb1" in app.ok("etabs_loads")
    out = app.ok("etabs_selection")
    assert "frame\t3\tB1\tStory2" in out and "point\t9" in out


def test_a_results_table_for_the_cases_asked_and_the_users_choice_put_back(app, etabs):
    out = app.ok("etabs_read_table", table="story drifts", cases=["ex", "Comb1"], view={"sort_by": "Drift", "limit": 1})
    assert "3 rows read" in out and out.endswith("Story1\tComb1\tX\t0.0080")
    assert etabs.shown == {"cases": ["Dead"], "combos": ["Comb1"]}
    out = app.ok("etabs_read_table", table="Story Drifts")
    assert "2 rows read" in out and "selected for display" in out
    assert 'no load case or combination "EZ"' in app.refused("etabs_read_table", table="Story Drifts", cases=["EZ"])


def test_a_near_miss_is_not_taken_for_the_table(app):
    out = app.refused("etabs_read_table", table="Story")
    assert "Did you mean: Story Drifts; Story Definitions" in out


def test_columns_without_a_name_are_named_only_when_certain(app, etabs):
    t = etabs.tables["Story Definitions"]
    t["all_fields"] = list(t["fields"])
    t["fields"] = ["Tower", None, "Height"]
    assert "Tower\tName\tHeight [m]" in app.ok("etabs_read_table", table="Story Definitions")
    t["fields"] = ["Tower", None, None]
    t["all_fields"] = ["Tower", "Name"]
    assert "Tower\t(unnamed 2)\t(unnamed 3)" in app.ok("etabs_read_table", table="Story Definitions")


def test_finding_tables(app):
    assert "2 rows" not in app.ok("etabs_tables", search="drift")
    out = app.ok("etabs_tables", search="story def")
    assert "Story Definitions\tStory Definitions\tyes, unlocked" in out and "Drifts" not in out
    assert "Height\tHeight\tm" in app.ok("etabs_tables", columns_of="Story Definitions")


def test_searching_the_api(app):
    out = app.ok("etabs_api_search", search="frame add")
    assert (
        "FrameObj.AddByCoord(XI: float, YI: float, ZI: float, XJ: float, YJ: float, ZJ: float, [Name: str], "
        "PropName: str = 'Default', UserName: str = '', CSys: str = 'Global') -> Name: str" in out
    )
    assert "eItemType_Group = 1" in app.ok("etabs_api_search", search="eItemType")


def test_reading_through_the_api(app):
    assert app.ok("etabs_api_read", path="sapmodel.frameobj.count") == 'FrameObj.Count: {"value": 3}'
    out = app.ok("etabs_api_read", path="Results.BaseReact", view={"columns": ["LoadCase", "FZ"]})
    assert out.endswith("LoadCase\tFZ\nDead\t1200\nEX\t3.5")
    assert "does more than read" in app.refused("etabs_api_read", path="File.Save")
    assert "Close to it: FrameObj.GetNameList" in app.refused("etabs_api_read", path="FrameObj.GetNamesList")
    assert "returned 1" in app.refused("etabs_api_read", path="FrameObj.GetLabelFromName", args={"Name": "99"})


# ---- changing


ADD = {"XI": 0, "YI": 0, "ZI": 3, "XJ": 6, "YJ": 0, "ZJ": 3}


def test_changes_are_made_in_order_after_one_backup(app, etabs, tmp_path):
    etabs.is_locked = False
    out = app.ok(
        "etabs_api_change",
        calls=[
            {"path": "FrameObj.AddByCoord", "args": {**ADD, "propname": "B40"}},
            {"path": "FrameObj.SetSection", "args": {"Name": "4", "PropName": "B50", "ItemType": "eItemType_Objects"}},
        ],
    )
    assert "2 of 2 calls done" in out and '1. FrameObj.AddByCoord: {"Name": "4"}' in out
    assert etabs.frames["4"][2] == "B50"
    assert "add (0.0, 0.0, 3.0, 6.0, 0.0, 3.0, '', 'B40', '', 'Global')" in etabs.log
    copies = list((tmp_path / "etabs-mcp-backups").iterdir())
    assert len(copies) == 1 and copies[0].read_bytes() == b"the model as saved"
    app.ok("etabs_api_change", calls=[{"path": "File.Save"}])
    assert len(list((tmp_path / "etabs-mcp-backups").iterdir())) == 1


def test_a_wrong_argument_anywhere_stops_all_of_it(app, etabs):
    etabs.is_locked = False
    good = {"path": "FrameObj.AddByCoord", "args": ADD}
    for bad, said in [
        ({"path": "FrameObj.SetSection", "args": {"Name": "1"}}, "missing: PropName"),
        ({"path": "FrameObj.SetSection", "args": {"Name": "1", "PropName": "x", "Prop": "y"}}, "unknown: Prop"),
        ({"path": "FrameObj.SetSection", "args": {"Name": 1, "PropName": "x"}}, "Name must be text"),
        ({"path": "FrameObj.SetSection", "args": {"Name": "1", "PropName": "x", "ItemType": 1.5}}, "whole number"),
        ({"path": "FrameObj.Nope"}, "no API call"),
    ]:
        assert said in app.refused("etabs_api_change", calls=[good, bad])
    assert len(etabs.frames) == 3


def test_a_refused_change_says_what_was_done_and_why(app, etabs):
    etabs.is_locked = False
    calls = [
        {"path": "FrameObj.SetSection", "args": {"Name": "1", "PropName": "C50"}},
        {"path": "FrameObj.SetSection", "args": {"Name": "77", "PropName": "C50"}},
        {"path": "FrameObj.SetSection", "args": {"Name": "2", "PropName": "C50"}},
    ]
    out = app.refused("etabs_api_change", calls=calls)
    assert "1 of 3 calls done" in out and "2. FAILED, and nothing after it was done" in out
    assert [f[2] for f in etabs.frames.values()] == ["C50", "C30", "B30"]
    etabs.is_locked = True
    assert "model is locked because it holds analysis results" in app.refused("etabs_api_change", calls=calls[:1])


def test_no_backup_no_change(app, etabs, tmp_path):
    etabs.is_locked = False
    (tmp_path / "etabs-mcp-backups").write_text("a file where the folder should go")
    call = {"path": "FrameObj.SetSection", "args": {"Name": "1", "PropName": "C50"}}
    assert "Nothing was changed" in app.refused("etabs_api_change", calls=[call])
    assert etabs.frames["1"][2] == "C40"
    app.ok("etabs_api_change", calls=[{"path": "SelectObj.ClearSelection"}])  # changes no model, needs no backup
    App(etabs, backup=False).ok("etabs_api_change", calls=[call])
    assert etabs.frames["1"][2] == "C50"


def test_editing_a_table_shows_it_first_and_then_writes_it(app, etabs):
    etabs.is_locked = False
    edit = {
        "table": "Story Definitions",
        "filters": [{"column": "Name", "value": "Story1"}],
        "values": {"Height": 5},
    }
    out = app.ok("etabs_edit_table", **edit)
    assert "PREVIEW ONLY" in out and "before\tT1\tStory1\t4.5\nafter\tT1\tStory1\t5" in out
    assert etabs.tables["Story Definitions"]["rows"][1][2] == "4.5"
    out = app.ok("etabs_edit_table", **edit, apply=True)
    assert "Applied: 1 rows" in out and "Backed up" in out and "read back differently" not in out
    assert etabs.tables["Story Definitions"]["rows"] == [["T1", "Story2", "3.2"], ["T1", "Story1", "5"]]
    app.ok("etabs_edit_table", table="Story Definitions", add=[{"Name": "Story3", "Height": 3}], apply=True)
    app.ok("etabs_edit_table", table="Story Definitions", filters=edit["filters"], delete=True, apply=True)
    assert [r[1] for r in etabs.tables["Story Definitions"]["rows"]] == ["Story2", "Story3"]


def test_table_edits_that_are_refused(app, etabs):
    height = {"Height": 5}
    where = [{"column": "Name", "value": "Story9"}]
    assert "Give filters" in app.refused("etabs_edit_table", table="Story Definitions", values=height)
    assert "Give one of" in app.refused("etabs_edit_table", table="Story Definitions", filters=where)
    assert "No row" in app.refused("etabs_edit_table", table="Story Definitions", filters=where, values=height)
    where[0]["value"] = "Story1"
    out = app.refused("etabs_edit_table", table="Story Definitions", filters=where, values=height, apply=True)
    assert "1 errors" in out and "model is locked" in out


def test_analysis_and_design(app, etabs):
    out = app.ok("etabs_run_analysis", cases=["modal"])
    assert "1 of 3 load cases finished" in out and "Not run: Dead, EX" in out
    assert etabs.run_flags == {"Dead": False, "EX": False, "Modal": True}
    assert "needs a finished analysis" in app.refused("etabs_run_design", kind="concrete_frame")
    assert "Not load cases" in app.refused("etabs_run_analysis", cases=["Comb1"])
    etabs.path = ""
    assert "Save the model first" in app.refused("etabs_run_analysis")


# ---- the connection


def test_a_long_analysis_goes_on_and_is_reported(etabs):
    app = App(etabs, wait=0.2)
    quick = etabs.SapModel.Analyze.RunAnalysis

    def slow():
        time.sleep(0.6)
        return quick()

    etabs.SapModel.Analyze.RunAnalysis = slow
    assert "has NOT failed" in app.refused("etabs_run_analysis")
    assert "still busy with the analysis" in app.ok("etabs_status")
    assert "This was not done" in app.refused("etabs_run_analysis")
    time.sleep(0.7)
    out = app.ok("etabs_status")
    assert out.startswith("the analysis has finished. Analysis run: 2 of 3 load cases finished")
    assert etabs.log.count("run") == 1
    assert "has finished" not in app.ok("etabs_status")


def test_calls_made_together_take_turns(app, etabs):
    active, most = 0, 0
    real = etabs.SapModel.FrameObj.Count

    def count(kind):
        nonlocal active, most
        active += 1
        most = max(most, active)
        time.sleep(0.03)
        active -= 1
        return real(kind)

    etabs.SapModel.FrameObj.Count = count

    async def go():
        async with Client(app.server) as client:
            return await asyncio.gather(
                *[client.call_tool("etabs_api_read", {"path": "FrameObj.Count"}) for _ in range(5)]
            )

    assert not any(r.is_error for r in asyncio.run(go()))
    assert most == 1


def test_etabs_closed_and_opened_again(etabs):
    app = App(etabs)
    app.ok("etabs_status")
    works = etabs.SapModel.GetPresentUnits
    fails = iter([True])

    def gone():
        if next(fails, False):
            raise OSError("The RPC server is unavailable")
        return works()

    etabs.SapModel.GetPresentUnits = gone
    app.ok("etabs_status")


def test_starting_etabs_only_when_asked(etabs):
    started = []

    def launch():
        started.append(1)
        return etabs, CONSTANTS

    app = App(None, launch=launch)
    assert "Couldn't attach" in app.refused("etabs_status")
    assert not started
    app.ok("etabs_start")
    app.ok("etabs_status")
    assert started == [1]


def test_off_windows_it_says_why():
    import sys

    if sys.platform == "win32":
        pytest.skip("Windows")
    app = App(None)
    app.connection = Connection()
    app.server = create_server(app.connection, False)
    assert "runs on Windows" in app.refused("etabs_status")
