"""A stand-in for ETABS that runs anywhere.

It has the shape comtypes gives ETABS's objects (`__com_interface__` and
`_methods_`, outputs as a list with ETABS's code last), for the calls the tests
use, with a two-story model behind them. The signatures are ETABS's own;
test_type_library.py checks them against the real type library on Windows.
"""

from __future__ import annotations

import ctypes
from types import SimpleNamespace
from typing import Any


class BSTR(ctypes.c_wchar_p):
    pass


class VARIANT_BOOL(ctypes.c_short):
    pass


SCALARS = {"str": BSTR, "bool": VARIANT_BOOL, "int": ctypes.c_long, "float": ctypes.c_double}

# "name: kind" is given, "&name: kind" goes both ways, "name: kind = default" may be left out.
SIGNATURES: dict[str, dict[str, tuple[str, str]]] = {
    "SapModel": {
        "GetModelFilename": ("IncludePath: bool = True", "str"),
        "GetPresentUnits": ("", "int"),
        "SetPresentUnits": ("Units: int", "int"),
        "GetModelIsLocked": ("", "bool"),
        "SetModelIsLocked": ("Lockit: bool", "int"),
        "GetVersion": ("&Version: str, &MyVersionNumber: float", "int"),
    },
    "LoadPatterns": {"GetNameList": ("&NumberNames: int, &MyName: str[]", "int")},
    "LoadCases": {"GetNameList": ("&NumberNames: int, &MyName: str[], CaseType: int = 0", "int")},
    "RespCombo": {"GetNameList": ("&NumberNames: int, &MyName: str[]", "int")},
    "Analyze": {
        "GetCaseStatus": ("&NumberItems: int, &CaseName: str[], &Status: int[]", "int"),
        "SetRunCaseFlag": ("Name: str, Run: bool, All: bool = False", "int"),
        "RunAnalysis": ("", "int"),
    },
    "DesignConcrete": {"StartDesign": ("", "int")},
    "SelectObj": {
        "GetSelected": ("&NumberItems: int, &ObjectType: int[], &ObjectName: str[]", "int"),
        "ClearSelection": ("", "int"),
    },
    "FrameObj": {
        "Count": ("MyType: str = 'All'", "int"),
        "GetNameList": ("&NumberNames: int, &MyName: str[]", "int"),
        "GetLabelFromName": ("Name: str, &Label: str, &Story: str", "int"),
        "AddByCoord": (
            "XI: float, YI: float, ZI: float, XJ: float, YJ: float, ZJ: float, &Name: str, "
            "PropName: str = 'Default', UserName: str = '', CSys: str = 'Global'",
            "int",
        ),
        "SetSection": (
            "Name: str, PropName: str, ItemType: int = 0, SVarRelStartLoc: float = 0.0, SVarTotalLength: float = 0.0",
            "int",
        ),
    },
    "File": {"Save": ("FileName: str = ''", "int")},
    "Results": {
        "BaseReact": (
            "&NumberResults: int, &LoadCase: str[], &StepType: str[], &StepNum: float[], &FX: float[], &FY: float[], "
            "&FZ: float[], &MX: float[], &ParamMy: float[], &MZ: float[], &GX: float, &GY: float, &GZ: float",
            "int",
        )
    },
    "DatabaseTables": {
        "GetAllTables": (
            "&NumberTables: int, &TableKey: str[], &TableName: str[], &ImportType: int[], &IsEmpty: bool[]",
            "int",
        ),
        "GetAllFieldsInTable": (
            "TableKey: str, &TableVersion: int, &NumberFields: int, &FieldKey: str[], &FieldName: str[], "
            "&Description: str[], &UnitsString: str[], &IsImportable: bool[]",
            "int",
        ),
        "GetTableForDisplayArray": (
            "TableKey: str, &FieldKeyList: str[], GroupName: str, &TableVersion: int, &FieldsKeysIncluded: str[], "
            "&NumberRecords: int, &TableData: str[]",
            "int",
        ),
        "GetTableForEditingArray": (
            "TableKey: str, GroupName: str, &TableVersion: int, &FieldsKeysIncluded: str[], &NumberRecords: int, "
            "&TableData: str[]",
            "int",
        ),
        "SetTableForEditingArray": (
            "TableKey: str, &TableVersion: int, &FieldsKeysIncluded: str[], NumberRecords: int, &TableData: str[]",
            "int",
        ),
        "ApplyEditedTables": (
            "FillImportLog: bool, &NumFatalErrors: int, &NumErrorMsgs: int, &NumWarnMsgs: int, &NumInfoMsgs: int, "
            "&ImportLog: str",
            "int",
        ),
        "CancelTableEditing": ("", "int"),
        "GetLoadCasesSelectedForDisplay": ("&NumberSelectedLoadCases: int, &LoadCaseList: str[]", "int"),
        "SetLoadCasesSelectedForDisplay": ("&LoadCaseList: str[]", "int"),
        "GetLoadCombinationsSelectedForDisplay": (
            "&NumberSelectedLoadCombinations: int, &LoadCombinationList: str[]",
            "int",
        ),
        "SetLoadCombinationsSelectedForDisplay": ("&LoadCombinationList: str[]", "int"),
    },
}


def _ctype(kind: str) -> Any:
    if kind.endswith("[]"):
        return type("LP_SAFEARRAY", (), {"_itemtype_": SCALARS[kind[:-2]], "_type_": ctypes.Structure})
    return SCALARS[kind]


def _pointer(ctype: Any) -> Any:
    return type("LP_" + ctype.__name__, (), {"_type_": ctype})


def _interface(name: str, children: dict[str, Any]) -> Any:
    specs = []
    for child, iface in children.items():
        back = _pointer(type("P", (), {"__com_interface__": iface}))
        specs.append(
            SimpleNamespace(
                name=f"_get_{child}", argtypes=(back,), paramflags=((10, "pRetVal"),), idlflags=("propget",)
            )
        )
    for method, (params, returns) in SIGNATURES[name].items():
        argtypes, flags = [], []
        for param in filter(None, params.split(", ")):
            given, _, default = param.partition(" = ")
            label, kind = given.split(": ")
            both = label.startswith("&")
            argtypes.append(_pointer(_ctype(kind)) if both else _ctype(kind))
            way = (17, label, eval(default)) if default else (3 if both else 1, label.lstrip("&"))  # noqa: S307
            flags.append(way)
        argtypes.append(_pointer(_ctype(returns)))
        flags.append((10, "pRetVal"))
        specs.append(SimpleNamespace(name=method, argtypes=tuple(argtypes), paramflags=tuple(flags), idlflags=(1,)))
    return type(f"c{name}", (), {"_methods_": specs})


CHILDREN = {n: _interface(n, {}) for n in SIGNATURES if n != "SapModel"}
INTERFACES = {**CHILDREN, "SapModel": _interface("SapModel", CHILDREN)}
CONSTANTS = SimpleNamespace(eUnits_kN_m_C=6, eUnits_kip_ft_F=4, eItemType_Objects=0, eItemType_Group=1)


def _object(name: str, methods: dict[str, Any]) -> Any:
    kind = type(name, (), {"__com_interface__": INTERFACES[name]})
    obj = kind()
    for method in SIGNATURES[name]:
        setattr(obj, method, methods[method])
    return obj


class FakeEtabs:
    """Two stories, three frames, dead and earthquake loads."""

    def __init__(self, path: str = ""):
        self.path = path
        self.units = 6
        self.is_locked = True
        self.log: list[str] = []
        self.frames = {"1": ["C1", "Story1", "C40"], "2": ["C1", "Story2", "C30"], "3": ["B1", "Story2", "B30"]}
        self.selected = [(2, "3"), (1, "9")]
        self.run_flags = {"Dead": True, "EX": True, "Modal": False}
        self.status = {"Dead": 4, "EX": 4, "Modal": 1}
        self.shown = {"cases": ["Dead"], "combos": ["Comb1"]}
        self.editing: tuple[str, list[str], list[str]] | None = None
        self.apply_error = ""
        self.tables: dict[str, dict[str, Any]] = {
            "Story Drifts": {
                "fields": ["Story", "OutputCase", "Direction", "Drift"],
                "units": ["", "", "", ""],
                "kind": 0,
                "rows": [
                    ["Story2", "Dead", "X", "0.0001"],
                    ["Story2", "EX", "X", "0.0041"],
                    ["Story1", "EX", "X", "0.0072"],
                    ["Story1", "Comb1", "X", "0.0080"],
                ],
            },
            "Story Definitions": {
                "fields": ["Tower", "Name", "Height"],
                "units": ["", "", "m"],
                "kind": 2,
                "rows": [["T1", "Story2", "3.2"], ["T1", "Story1", "4.5"]],
            },
        }
        d = SIGNATURES
        impl = {name: {m: getattr(self, f"{name}_{m}") for m in d[name]} for name in d}
        self.SapModel = _object("SapModel", impl["SapModel"])
        for name in CHILDREN:
            setattr(self.SapModel, name, _object(name, impl[name]))

    # SapModel
    def SapModel_GetModelFilename(self, folder):
        return self.path

    def SapModel_GetPresentUnits(self):
        return self.units

    def SapModel_SetPresentUnits(self, units):
        self.units = units
        return 0

    def SapModel_GetModelIsLocked(self):
        return self.is_locked

    def SapModel_SetModelIsLocked(self, lock):
        self.is_locked = lock
        if not lock:
            self.status = dict.fromkeys(self.status, 1)
        return 0

    def SapModel_GetVersion(self, version, number):
        return ["22.1.0", 22.1, 0]

    # loads and analysis
    def LoadPatterns_GetNameList(self, n, names):
        return [2, ("Dead", "EX"), 0]

    def LoadCases_GetNameList(self, n, names, kind):
        return [3, tuple(self.run_flags), 0]

    def RespCombo_GetNameList(self, n, names):
        return [1, ("Comb1",), 0]

    def Analyze_GetCaseStatus(self, n, names, status):
        return [len(self.status), tuple(self.status), tuple(self.status.values()), 0]

    def Analyze_SetRunCaseFlag(self, name, run, every):
        for n in self.run_flags:
            if every or n == name:
                self.run_flags[n] = run
        return 0

    def Analyze_RunAnalysis(self):
        self.log.append("run")
        self.is_locked = True
        self.status = {n: 4 if run else 1 for n, run in self.run_flags.items()}
        return 0

    def DesignConcrete_StartDesign(self):
        return 0 if self.status["Dead"] == 4 else 1

    # objects
    def SelectObj_GetSelected(self, n, kinds, names):
        return [len(self.selected), tuple(k for k, _ in self.selected), tuple(n for _, n in self.selected), 0]

    def SelectObj_ClearSelection(self):
        self.selected = []
        return 0

    def FrameObj_Count(self, kind):
        return len(self.frames)

    def FrameObj_GetNameList(self, n, names):
        return [len(self.frames), tuple(self.frames), 0]

    def FrameObj_GetLabelFromName(self, name, label, story):
        return [*self.frames[name][:2], 0] if name in self.frames else ["", "", 1]

    def FrameObj_AddByCoord(self, *args):
        if self.is_locked:
            return ["", 1]
        name = str(len(self.frames) + 1)
        self.frames[name] = ["B9", "Story1", args[7]]
        self.log.append(f"add {args}")
        return [name, 0]

    def FrameObj_SetSection(self, name, section, item, start, length):
        if self.is_locked or name not in self.frames:
            return 1
        self.frames[name][2] = section
        return 0

    def File_Save(self, name):
        self.path = name or self.path
        self.log.append("save")
        return 0

    def Results_BaseReact(self, *args):
        z = (0.0, 0.0)
        return [2, ("Dead", "EX"), ("", "Max"), z, z, z, (1200.0, 3.5), z, z, z, 0.0, 0.0, 0.0, 0]

    # tables
    def DatabaseTables_GetAllTables(self, *args):
        t = self.tables
        return [len(t), tuple(t), tuple(t), tuple(v["kind"] for v in t.values()), tuple(False for _ in t), 0]

    def DatabaseTables_GetAllFieldsInTable(self, key, *args):
        t = self.tables[key]
        names = tuple(t.get("all_fields", t["fields"]))
        return [1, len(names), names, names, names, tuple(t["units"]), tuple(True for _ in names), 0]

    def DatabaseTables_GetTableForDisplayArray(self, key, fields, group, *args):
        t = self.tables[key]
        rows = t["rows"]
        if "OutputCase" in t["fields"]:
            rows = [r for r in rows if r[1] in self.shown["cases"] + self.shown["combos"]]
        return [(), 1, tuple(t["fields"]), len(rows), tuple(c for r in rows for c in r), 0]

    def DatabaseTables_GetTableForEditingArray(self, key, group, *args):
        t = self.tables[key]
        if t["kind"] < 2:
            return [0, (), 0, (), 1]
        return [1, tuple(t["fields"]), len(t["rows"]), tuple(c for r in t["rows"] for c in r), 0]

    def DatabaseTables_SetTableForEditingArray(self, key, version, fields, n, data):
        assert len(data) == n * len(fields) and all(isinstance(c, str) for c in data)
        self.editing = (key, fields, data)
        return [version, fields, data, 0]

    def DatabaseTables_ApplyEditedTables(self, fill, *args):
        assert self.editing
        if self.is_locked or self.apply_error:
            return [0, 1, 0, 0, self.apply_error or "The model is locked.", 0]
        key, fields, data = self.editing
        w = len(fields)
        self.tables[key]["rows"] = [list(data[i : i + w]) for i in range(0, len(data), w)]
        return [0, 0, 0, 1, "", 0]

    def DatabaseTables_CancelTableEditing(self):
        self.editing = None
        return 0

    def DatabaseTables_GetLoadCasesSelectedForDisplay(self, *args):
        return [len(self.shown["cases"]), tuple(self.shown["cases"]), 0]

    def DatabaseTables_SetLoadCasesSelectedForDisplay(self, names):
        self.shown["cases"] = list(names)
        return [names, 0]

    def DatabaseTables_GetLoadCombinationsSelectedForDisplay(self, *args):
        return [len(self.shown["combos"]), tuple(self.shown["combos"]), 0]

    def DatabaseTables_SetLoadCombinationsSelectedForDisplay(self, names):
        self.shown["combos"] = list(names)
        return [names, 0]
