"""The running ETABS: attaching to it, one thread to talk to it, and what the tools do with it."""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import shutil
import sys
import time
from collections import Counter
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any, TypeVar

from . import api
from .errors import EtabsError
from .table import Filter, Table, select

T = TypeVar("T")

PROG_ID = "CSI.ETABS.API.ETABSObject"
OBJECT_TYPES = {1: "point", 2: "frame", 3: "cable", 4: "tendon", 5: "area", 6: "solid", 7: "link"}
CASE_STATUS = {1: "not run", 2: "could not start", 3: "not finished", 4: "finished"}
DESIGNS = {
    "concrete_frame": "DesignConcrete.StartDesign",
    "steel_frame": "DesignSteel.StartDesign",
    "composite_beam": "DesignCompositeBeam.StartDesign",
    "composite_column": "DesignCompositeColumn.StartDesign",
    "concrete_slab": "DesignConcreteSlab.StartSlabDesign",
    "concrete_shell": "DesignConcreteShell.StartDesign",
}
# Changes to what is shown or selected, not to the model: no backup is made for them.
_DISPLAY = re.compile(r"(SelectObj|View)\.|SetPresentUnits", re.I)


# ---------------------------------------------------------------- attaching (Windows only)


def _type_library() -> Any:
    """ETABS's type library from its own folder, for a PC where it isn't registered. The newest ETABS first."""
    import comtypes.client

    folder = os.environ.get("ETABS_MCP_ETABS_FOLDER")
    if folder:
        found = [Path(folder) / "ETABSv1.tlb"]
    else:
        root = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Computers and Structures"
        found = sorted(
            root.glob("ETABS */ETABSv1.tlb"),
            key=lambda p: [int(n) for n in re.findall(r"\d+", p.parent.name)],
            reverse=True,
        )
    for path in found:
        if path.is_file():
            return comtypes.client.GetModule(str(path))
    raise EtabsError(
        "ETABSv1.tlb wasn't found. Set ETABS_MCP_ETABS_FOLDER to the folder that holds ETABS.exe, "
        "or run RegisterETABS.exe there as administrator."
    )


def _helper() -> tuple[Any, Any]:
    """CSI's API helper and the module of its type library."""
    import comtypes.client
    import comtypes.gen

    helper = comtypes.client.CreateObject("ETABSv1.Helper")
    module = comtypes.gen.ETABSv1
    return helper.QueryInterface(module.cHelper), module


def _windows_only() -> None:
    if sys.platform != "win32":
        raise EtabsError("ETABS runs on Windows, so this server has to run on the same Windows PC as ETABS.")


def attach() -> tuple[Any, Any]:
    """The running ETABS's API object, and the module of its type library."""
    _windows_only()
    import comtypes
    import comtypes.client

    pid = os.environ.get("ETABS_MCP_PID")
    tried = []
    module = None

    def works(found: Any) -> bool:
        if not found:
            return False
        found.SapModel.GetPresentUnits()
        return True

    try:
        helper, module = _helper()
        found = helper.GetObjectProcess(PROG_ID, int(pid)) if pid else helper.GetObject(PROG_ID)
        if works(found):
            return found, module
        tried.append("the API helper found no running ETABS")
    except (OSError, AttributeError, ValueError, comtypes.COMError) as e:
        tried.append(f"the API helper failed ({e})")
    if not pid:
        # As an Excel macro does it. On some PCs this works where the helper doesn't.
        try:
            module = module or _type_library()
            found = comtypes.client.GetActiveObject(PROG_ID, interface=module.cOAPI)
            if works(found):
                return found, module
        except EtabsError as e:
            tried.append(str(e))
        except (OSError, AttributeError, comtypes.COMError) as e:
            tried.append(f"no active ETABS object ({e})")
    raise EtabsError(
        "Couldn't attach to ETABS. Ask the user to open ETABS with the model. If it is open: run ETABS and this AI "
        "app the same way (both as administrator, or neither), and if that doesn't help run RegisterETABS.exe in "
        f"the ETABS folder once as administrator. Tried: {'; '.join(tried)}."
    )


def launch() -> tuple[Any, Any]:
    _windows_only()
    import comtypes

    try:
        helper, module = _helper()
        started = helper.CreateObjectProgID(PROG_ID)
        if not started or started.ApplicationStart() != 0:
            raise EtabsError("ETABS didn't start. Ask the user to open it.")
        started.SetAsActiveObject()
    except (OSError, AttributeError, comtypes.COMError) as e:
        raise EtabsError(f"ETABS couldn't be started ({e}). Ask the user to open it.") from e
    return started, module


# ---------------------------------------------------------------- one model, one thread


class Session:
    """What the tools do with ETABS. Used only on the connection's own thread."""

    def __init__(self, etabs: Any, module: Any, backup: bool = True):
        self.etabs = etabs
        self.model = etabs.SapModel
        self.constants = {
            k: int(v)
            for k, v in vars(module).items()
            if re.match(r"e[A-Z]\w*_", k) and isinstance(v, int) and not isinstance(v, bool)
        }
        self.backup = backup
        self._backed_up: set[str] = set()

    def call(self, path: str, **args: Any) -> dict[str, Any]:
        return api.call(self.model, path, args, self.constants)

    # ---- reading

    def path(self) -> Path | None:
        """The model's file, or None when it has never been saved."""
        name = self.call("GetModelFilename", IncludePath=True)["value"] or ""
        # An unsaved model gives an empty name or "(Untitled)", with no folder.
        return Path(name) if re.match(r"([A-Za-z]:)?[\\/]", name) else None

    def units(self) -> str:
        code = self.call("GetPresentUnits")["value"]
        return next((k[7:] for k, v in self.constants.items() if k.startswith("eUnits_") and v == code), str(code))

    def locked(self) -> bool:
        return bool(self.call("GetModelIsLocked")["value"])

    def loads(self) -> dict[str, list[str]]:
        return {
            "Load patterns": list(self.call("LoadPatterns.GetNameList")["MyName"] or []),
            "Load cases": list(self.call("LoadCases.GetNameList")["MyName"] or []),
            "Load combinations": list(self.call("RespCombo.GetNameList")["MyName"] or []),
        }

    def case_status(self) -> list[tuple[str, str]]:
        got = self.call("Analyze.GetCaseStatus")
        return [
            (n, CASE_STATUS.get(s, str(s))) for n, s in zip(got["CaseName"] or [], got["Status"] or [], strict=False)
        ]

    def selection(self) -> Table:
        got = self.call("SelectObj.GetSelected")
        rows = []
        for kind, name in zip(got["ObjectType"] or [], got["ObjectName"] or [], strict=False):
            what = OBJECT_TYPES.get(kind, str(kind))
            label = story = ""
            holder = {"point": "PointObj", "frame": "FrameObj", "area": "AreaObj"}.get(what)
            if holder:
                with contextlib.suppress(EtabsError):
                    found = self.call(f"{holder}.GetLabelFromName", Name=name)
                    label, story = found["Label"], found["Story"]
            rows.append([what, name, label, story])
        return Table("Selected in ETABS", ["type", "unique_name", "label", "story"], rows)

    def tables(self) -> Table:
        got = self.call("DatabaseTables.GetAllTables")
        kinds = {0: "no", 1: "no, only by File > Import", 2: "yes, unlocked", 3: "yes, locked too"}
        rows = [
            [name, key, kinds.get(kind, str(kind)), empty]
            for key, name, kind, empty in zip(
                got["TableKey"], got["TableName"], got["ImportType"], got["IsEmpty"], strict=True
            )
        ]
        return Table("ETABS tables", ["name", "key", "can_be_edited", "empty"], rows)

    def table_key(self, name: str) -> str:
        """The table of exactly that name. A near miss is refused: a wrong table reads like a right one."""
        rows = self.tables().rows
        for label, key, *_ in rows:
            if name.strip().lower() in (str(label).lower(), str(key).lower()):
                return key
        words = name.lower().split()
        near = [r[0] for r in rows if all(w in str(r[0]).lower() for w in words)] or [
            r[0] for r in rows if any(w in str(r[0]).lower() for w in words if len(w) > 3)
        ]
        hint = f" Did you mean: {'; '.join(near[:15])}?" if near else ""
        raise EtabsError(f'ETABS has no table named "{name}".{hint} List them with etabs_tables.')

    def table_fields(self, name: str) -> Table:
        got = self.call("DatabaseTables.GetAllFieldsInTable", TableKey=self.table_key(name))
        rows = zip(
            got["FieldKey"],
            got["FieldName"],
            got["UnitsString"],
            got["IsImportable"],
            got["Description"],
            strict=True,
        )
        return Table(
            f'Columns of "{name}"',
            ["column", "name", "unit", "can_be_edited", "description"],
            [list(r) for r in rows],
        )

    def _units_of(self, key: str) -> tuple[dict[str, str], list[str]]:
        got = self.call("DatabaseTables.GetAllFieldsInTable", TableKey=key)
        keys = [k or "" for k in got["FieldKey"] or []]
        return dict(zip(keys, [u or "" for u in got["UnitsString"] or []], strict=False)), keys

    def _as_table(self, title: str, key: str, got: dict[str, Any]) -> Table:
        fields, data, n = (
            list(got["FieldsKeysIncluded"] or []),
            list(got["TableData"] or []),
            got["NumberRecords"],
        )
        width = len(fields)
        if n and len(data) != n * width:
            raise EtabsError(f"ETABS sent {title} incomplete: {len(data)} cells for {n} rows of {width} columns.")
        units, known = self._units_of(key)
        notes = []
        if not all(fields):
            # ETABS 22 leaves columns of some tables unnamed. They are named only when it is certain which they are.
            absent = [k for k in known if k and k not in fields]
            blank = sum(1 for f in fields if not f)
            names = iter(absent if len(absent) == blank else [])
            fields = [f or next(names, f"(unnamed {i + 1})") for i, f in enumerate(fields)]
            notes.append(f"ETABS sent {blank} columns of this table without a name.")
        rows = [["" if c is None else c for c in data[r * width : (r + 1) * width]] for r in range(n or 0)]
        return Table(title, fields, rows, [units.get(f, "") for f in fields], notes)

    def read_table(self, name: str, cases: list[str] | None = None, group: str = "All") -> Table:
        """A table as ETABS displays it, for the cases asked for; the user's own choice of cases is put back."""
        key = self.table_key(name)
        if not cases:
            got = self.call("DatabaseTables.GetTableForDisplayArray", TableKey=key, GroupName=group)
            table = self._as_table(name, key, got)
            table.notes.append("Results tables hold the load cases and combinations selected for display in ETABS.")
            return table

        known = self.loads()
        wanted: dict[str, list[str]] = {"Load cases": [], "Load combinations": []}
        for c in cases:
            found = False
            for kind, chosen in wanted.items():
                exact = next((n for n in known[kind] if n.lower() == c.lower()), None)
                if exact:
                    chosen.append(exact)
                    found = True
            if not found:
                raise EtabsError(f'The model has no load case or combination "{c}". List them with etabs_loads.')
        lists = [
            ("LoadCases", "LoadCaseList", wanted["Load cases"]),
            ("LoadCombinations", "LoadCombinationList", wanted["Load combinations"]),
        ]
        before = [self.call(f"DatabaseTables.Get{what}SelectedForDisplay")[param] or [] for what, param, _ in lists]
        try:
            for what, param, chosen in lists:
                self.call(f"DatabaseTables.Set{what}SelectedForDisplay", **{param: chosen})
            got = self.call("DatabaseTables.GetTableForDisplayArray", TableKey=key, GroupName=group)
        finally:
            for (what, param, _), old in zip(lists, before, strict=True):
                with contextlib.suppress(EtabsError):
                    self.call(f"DatabaseTables.Set{what}SelectedForDisplay", **{param: list(old)})
        return self._as_table(name, key, got)

    # ---- changing

    def save_backup(self) -> str | None:
        """Copies the model's file aside before the first change to it. Says where, or None when already done."""
        if not self.backup:
            return None
        path = self.path()
        if path is None or not path.is_file():
            return None if "" in self._backed_up else self._first("", "This model has never been saved: no backup.")
        if str(path) in self._backed_up:
            return None
        folder = path.parent / "etabs-mcp-backups"
        copy = folder / f"{path.stem}.{datetime.now():%Y-%m-%d-%H%M%S}{path.suffix}"
        try:
            folder.mkdir(exist_ok=True)
            shutil.copy2(path, copy)
        except OSError as e:
            raise EtabsError(
                f"Nothing was changed: the model's file couldn't be backed up first ({e}). "
                "The user can turn backups off with ETABS_MCP_BACKUP=off."
            ) from e
        return self._first(str(path), f"Backed up the file as last saved to {copy}. Unsaved edits are not in it.")

    def _first(self, key: str, said: str) -> str:
        self._backed_up.add(key)
        return said

    def change(self, calls: list[tuple[str, dict[str, Any]]]) -> tuple[list[dict[str, Any]], str | None, str | None]:
        """Makes the calls in order and stops at the first that fails: what each gave, the backup, the failure."""
        # All are looked up and their arguments checked before the first is made.
        spelled = []
        for path, args in calls:
            _, name, method = api.resolve(self.model, path)
            api.arguments(method, name, args, self.constants)
            spelled.append(name)
        backup = None
        if any(not api.is_read(p) and not _DISPLAY.match(p) for p in spelled):
            backup = self.save_backup()
        done: list[dict[str, Any]] = []
        for path, args in calls:
            try:
                done.append(api.call(self.model, path, args, self.constants))
            except EtabsError as e:
                return done, backup, f"{e}{self._why_locked()}"
        return done, backup, None

    def _why_locked(self) -> str:
        with contextlib.suppress(EtabsError):
            if self.locked():
                return (
                    " The model is locked because it holds analysis results. Unlocking it (SetModelIsLocked, "
                    "Lockit false) deletes those results, so ask the user first."
                )
        return ""

    def edit_table(
        self,
        name: str,
        filters: list[Filter],
        values: dict[str, Any],
        add: list[dict[str, Any]],
        delete: bool,
        apply: bool,
    ) -> tuple[str, Table]:
        """Edits a definition table as ETABS's interactive database editing does. Without `apply`, only shows it."""
        if bool(values) + bool(add) + delete != 1:
            raise EtabsError("Give one of: values (for the rows the filters match), add, or delete=true.")
        if (values or delete) and not filters:
            raise EtabsError("Give filters that say which rows. To change every row, use a filter they all pass.")
        key = self.table_key(name)
        got = self.call("DatabaseTables.GetTableForEditingArray", TableKey=key, GroupName="")
        table = self._as_table(name, key, got)
        sent = list(got["FieldsKeysIncluded"] or [])
        if not all(sent):
            raise EtabsError(f"ETABS sent {name} with unnamed columns, so it can't be edited safely from here.")

        def cell(v: Any) -> str:
            return {True: "Yes", False: "No"}[v] if isinstance(v, bool) else "" if v is None else str(v)

        hit: list[int] = []
        shown: list[list[Any]] = []
        if add:
            for new in add:
                row = [""] * len(table.fields)
                for column, v in new.items():
                    row[table.index(column)] = cell(v)
                table.rows.append(row)
                shown.append(["add", *row])
        else:
            hit = select(table, filters)
            if not hit:
                raise EtabsError(f"No row of {name} matches those filters, so there is nothing to change.")
            for r in hit:
                old = table.rows[r]
                if delete:
                    shown.append(["delete", *old])
                    continue
                row = list(old)
                for column, v in values.items():
                    row[table.index(column)] = cell(v)
                table.rows[r] = row
                shown += [["before", *old], ["after", *row]]
            if delete:
                gone = set(hit)
                table.rows = [row for r, row in enumerate(table.rows) if r not in gone]
        preview = Table(f'Edit of "{name}"', ["row", *table.fields], shown, ["", *table.units])
        count = len(add) or len(hit)
        if not apply:
            return (
                f"PREVIEW ONLY, nothing changed yet: {count} rows. Call again with apply=true to write it.",
                preview,
            )

        said = self.save_backup()
        try:
            self.call(
                "DatabaseTables.SetTableForEditingArray",
                TableKey=key,
                TableVersion=got["TableVersion"],
                FieldsKeysIncluded=sent,
                NumberRecords=len(table.rows),
                TableData=[c for row in table.rows for c in row],
            )
            result = self.call("DatabaseTables.ApplyEditedTables", FillImportLog=True)
        except EtabsError as e:
            with contextlib.suppress(EtabsError):
                self.call("DatabaseTables.CancelTableEditing")
            raise EtabsError(f"{e}{self._why_locked()}") from e
        log = (result["ImportLog"] or "").strip()
        if result["NumFatalErrors"] or result["NumErrorMsgs"]:
            raise EtabsError(
                f"ETABS reported {result['NumFatalErrors']} fatal errors and {result['NumErrorMsgs']} errors, and may "
                f"have taken part of the edit: read the table again. Its log:\n{log[:3000]}{self._why_locked()}"
            )
        # What ETABS holds now, not what was sent.
        after = self._as_table(
            name, key, self.call("DatabaseTables.GetTableForEditingArray", TableKey=key, GroupName="")
        )
        with contextlib.suppress(EtabsError):
            self.call("DatabaseTables.CancelTableEditing")
        preview.notes += [said] if said else []
        differ = 0
        if after.fields == table.fields:
            wanted, held = (Counter(tuple(str(c) for c in r) for r in t.rows) for t in (table, after))
            differ = (wanted - held).total()
        if differ or after.fields != table.fields:
            preview.notes.append(
                f"{differ or 'Some'} rows read back differently from what was sent (ETABS may have rounded, reordered "
                "or refused values): read the table again to check."
            )
        if result["NumWarnMsgs"]:
            preview.notes.append(f"ETABS warned: {log[:2000]}")
        return f"Applied: {count} rows. The table now has {len(after.rows)} rows.", preview

    def run_analysis(self, cases: list[str] | None) -> list[str]:
        if self.path() is None:
            raise EtabsError("Save the model first (File.Save with a FileName): ETABS can't analyse an unsaved model.")
        said = self.save_backup()
        if cases:
            known = {n.lower(): n for n in self.loads()["Load cases"]}
            wrong = [c for c in cases if c.lower() not in known]
            if wrong:
                raise EtabsError(f"Not load cases of this model: {', '.join(wrong)}. (Combinations aren't run.)")
            self.call("Analyze.SetRunCaseFlag", Name="", Run=False, All=True)
            for c in cases:
                self.call("Analyze.SetRunCaseFlag", Name=known[c.lower()], Run=True)
        self.call("Analyze.RunAnalysis")
        status = self.case_status()
        bad = [f"{n}: {s}" for n, s in status if s in ("could not start", "not finished")]
        lines = [f"Analysis run: {sum(s == 'finished' for _, s in status)} of {len(status)} load cases finished."]
        lines += [f"Failed: {', '.join(bad)}"] if bad else []
        idle = [n for n, s in status if s == "not run"]
        lines += [f"Not run: {', '.join(idle)}"] if idle else []
        lines += ["Now only these cases are set to run; the others were switched off."] if cases else []
        return lines + ([said] if said else [])

    def run_design(self, kind: str) -> list[str]:
        said = self.save_backup()
        try:
            self.call(DESIGNS[kind])
        except EtabsError as e:
            raise EtabsError(f"{e} The design needs a finished analysis and members of that kind.") from e
        return ["Design run. Read its results from ETABS's design summary tables."] + ([said] if said else [])


class Connection:
    """
    The one thread that talks to ETABS. Its API objects belong to the thread
    that made them, and ETABS keeps one selection of output cases, so nothing
    may overlap.
    """

    def __init__(
        self,
        attach: Callable[[], tuple[Any, Any]] = attach,
        launch: Callable[[], tuple[Any, Any]] = launch,
        wait: float = 45.0,
        backup: bool = True,
    ):
        self._attach, self._launch = attach, launch
        self._wait = wait  # below the 60 seconds after which many AI apps give a tool up
        self._backup = backup
        self._thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix="etabs")
        self._session: Session | None = None
        self._overdue: tuple[str, float, Future[Any]] | None = None
        self._last = ""

    def _open(self, start: bool) -> Session:
        if self._session is not None:
            try:
                self._session.call("GetPresentUnits")
                return self._session
            except Exception:  # ETABS was closed, or closed and opened again
                self._session = None
        made = None
        try:
            made = self._attach()
        except EtabsError:
            if not start:
                raise
        self._session = Session(*(made or self._launch()), backup=self._backup)
        return self._session

    def busy(self) -> str | None:
        """What outlasted its tool call and is still going on."""
        if self._overdue and not self._overdue[2].done():
            what, since, _ = self._overdue
            return f"ETABS is still busy with {what}, started {time.monotonic() - since:.0f} seconds ago."
        return None

    def finished(self) -> str:
        """How a job that outlasted its tool call ended, said once."""
        said, self._last = self._last, ""
        return said

    async def run(self, what: str, job: Callable[[Session], T], start: bool = False) -> T:
        if said := self.busy():
            raise EtabsError(f"{said} This was not done. Try again later; etabs_status says when it is free.")
        # Calls made together wait for each other in the thread's queue.
        future = self._thread.submit(lambda: job(self._open(start)))
        began = time.monotonic()
        try:
            return await asyncio.wait_for(asyncio.shield(asyncio.wrap_future(future)), self._wait)
        except TimeoutError:
            if future.done():
                raise
            if future.cancel():
                raise EtabsError(f"ETABS was busy all the while, so this was not done: {what}. Try again.") from None
            self._overdue = (what, began, future)
            future.add_done_callback(lambda f: self._note(what, f))
            raise EtabsError(
                f"ETABS is still working on {what} and goes on with it. It has NOT failed: don't start it again. "
                "Ask etabs_status in a while; it says how it ended."
            ) from None

    def _note(self, what: str, future: Future[Any]) -> None:
        error = future.exception()
        if error:
            self._last = f"{what} failed: {error}"
        else:
            result = future.result()
            detail = "\n".join(result) if isinstance(result, list) and all(isinstance(r, str) for r in result) else ""
            self._last = f"{what} has finished. {detail}".strip()
