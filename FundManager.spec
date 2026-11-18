# Qt uses the ICU DLL supplied by Windows. A same-named DLL elsewhere on PATH
# can be auto-collected and shadow the system DLL with incompatible exports.
analysis = Analysis(["main.py"])
analysis.binaries = [
    entry for entry in analysis.binaries
    if entry[0].lower() not in {"icuuc.dll", "icudt78.dll"}
]
archive = PYZ(analysis.pure)
exe = EXE(
    archive, analysis.scripts, analysis.binaries, analysis.datas, [],
    name="FundManager", console=False, upx=False,
)
