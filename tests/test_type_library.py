"""Against ETABS's own type library, through the real comtypes: Windows only.

Set ETABS_TLB to an ETABSv1.tlb: the one in the ETABS folder, or the one in
CSI's CSIAPIv1-All package on nuget.org, which the CI downloads. ETABS itself
isn't needed: small COM objects made here stand in for its answers, so the
arguments and results cross COM as they would with ETABS.
"""

import os
import re
import sys
from pathlib import Path

import pytest

TLB = os.environ.get("ETABS_TLB")
if sys.platform != "win32" or not TLB:
    pytest.skip("needs Windows and ETABS_TLB", allow_module_level=True)

import comtypes  # noqa: E402
import comtypes.client  # noqa: E402

import fake_etabs  # noqa: E402
from open_etabs_mcp import api  # noqa: E402
from open_etabs_mcp.errors import EtabsError  # noqa: E402
from open_etabs_mcp.etabs import DESIGNS, Session  # noqa: E402

module = comtypes.client.GetModule(TLB)


def test_the_whole_api_is_found():
    found = dict(api.catalogue(module.cSapModel))
    assert len(found) > 1000
    assert "PropFrame.SDShape.GetSolidRect" in found
    assert any(p.startswith("DesignConcrete.ACI318_") for p in found)
    kinds = {p.kind.removesuffix("[]") for m in found.values() for p in m.params}
    assert kinds <= {"str", "int", "float", "bool", "any"}
    for path, method in found.items():
        assert method.signature(path)
    # Nothing that reads may take the model or a file with it.
    reads = {p for p in found if api.is_read(p)}
    assert not {p for p in reads if re.search(r"\.(Set|Add|Delete|Change|Save|Open|Run|Start)", p)} - {
        p for p in reads if p.startswith("Results.")
    }


def test_the_stand_in_has_etabs_signatures():
    for name, methods in fake_etabs.SIGNATURES.items():
        real = module.cSapModel if name == "SapModel" else api.children_of(module.cSapModel)[name]
        for method in methods:
            assert api.methods_of(fake_etabs.INTERFACES[name])[method] == api.methods_of(real)[method], (name, method)


def test_every_call_the_server_makes_exists():
    source = Path(sys.modules[Session.__module__].__file__).read_text(encoding="utf-8")
    paths = set(re.findall(r'call\(\s*"([\w.]+)"', source)) | set(DESIGNS.values())
    assert len(paths) > 15
    found = dict(api.catalogue(module.cSapModel))
    assert paths <= set(found), paths - set(found)


class Frames(comtypes.COMObject):
    _com_interfaces_ = [module.cFrameObj]

    def Count(self, this, kind, out):
        out[0] = 7 if kind == "All" else 1
        return 0

    def GetNameList(self, this, n, names, ret):
        n[0] = 2
        names[0] = ["1", "B é 2"]
        ret[0] = 0
        return 0

    def AddByCoord(self, this, xi, yi, zi, xj, yj, zj, name, prop, user, csys, ret):
        name[0] = f"{xi + xj:g} {prop} {csys}"
        ret[0] = 0 if zj >= 0 else 1
        return 0


class Tables(comtypes.COMObject):
    _com_interfaces_ = [module.cDatabaseTables]
    held = None

    def SetTableForEditingArray(self, this, key, version, fields, n, data, ret):
        Tables.held = (key, version[0], list(fields[0].unpack()), n, list(data[0].unpack()))
        ret[0] = 0
        return 0


class Model(comtypes.COMObject):
    _com_interfaces_ = [module.cSapModel]
    held = []

    def _get_FrameObj(self, this, out):
        return self._give(Frames(), module.cFrameObj, out)

    def _get_DatabaseTables(self, this, out):
        return self._give(Tables(), module.cDatabaseTables, out)

    def _give(self, obj, interface, out):
        found = obj.QueryInterface(interface)
        self.held.append((obj, found))
        found.AddRef()
        out[0] = found
        return 0

    def GetModelFilename(self, this, folder, ret):
        ret[0] = "C:\\x\\Tower.EDB" if folder else "Tower.EDB"
        return 0


@pytest.fixture
def model():
    return Model().QueryInterface(module.cSapModel)


def test_calls_cross_com(model):
    assert api.call(model, "frameobj.count", {}) == {"value": 7}
    assert api.call(model, "FrameObj.Count", {"MyType": "x"}) == {"value": 1}
    assert api.call(model, "GetModelFilename", {"IncludePath": False}) == {"value": "Tower.EDB"}
    got = api.call(model, "FrameObj.GetNameList", {})
    assert got["NumberNames"] == 2 and list(got["MyName"]) == ["1", "B é 2"]
    add = {"XI": 1, "YI": 0, "ZI": 0, "XJ": 2.5, "YJ": 0, "ZJ": 0}
    assert api.call(model, "FrameObj.AddByCoord", add) == {"Name": "3.5 Default Global"}
    with pytest.raises(EtabsError, match="refused FrameObj.AddByCoord"):
        api.call(model, "FrameObj.AddByCoord", {**add, "ZJ": -1})


def test_lists_cross_com(model):
    api.call(
        model,
        "DatabaseTables.SetTableForEditingArray",
        {
            "TableKey": "T",
            "TableVersion": 3,
            "FieldsKeysIncluded": ["a", "b"],
            "NumberRecords": 1,
            "TableData": ["", "é"],
        },
    )
    assert Tables.held == ("T", 3, ["a", "b"], 1, ["", "é"])


def test_units_have_names():
    session = Session.__new__(Session)
    Session.__init__(session, type("E", (), {"SapModel": None})(), module)
    assert session.constants["eUnits_kN_m_C"] == 6 and session.constants["eUnits_kip_ft_F"] == 4
