from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

source = Path(SPECPATH).parent / "src"

analysis = Analysis(
    [str(source / "paperflow" / "__main__.py")],
    pathex=[str(source)],
    binaries=collect_dynamic_libs("sqlite_vec") + collect_dynamic_libs("onnxruntime"),
    datas=collect_data_files("docx"),
    hiddenimports=[
        "uvicorn.logging",
        "uvicorn.loops.auto",
        "uvicorn.protocols.http.auto",
        "uvicorn.protocols.websockets.auto",
        "uvicorn.lifespan.on",
    ],
    excludes=["docling", "pytest", "tkinter"],
)
archive = PYZ(analysis.pure)
exe = EXE(
    archive, analysis.scripts, [("X utf8", None, "OPTION")],
    exclude_binaries=True, name="pf", console=True, upx=False,
)
bundle = COLLECT(exe, analysis.binaries, analysis.datas, name="pf", upx=False)
