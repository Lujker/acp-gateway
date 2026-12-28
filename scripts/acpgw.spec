# -*- mode: python ; coding: utf-8 -*-
"""One-file recipe. Run via scripts/build_binary.py to verify the packed data."""

import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

sys.path.insert(0, SPECPATH)
from build_binary import HELPERS, ROOT, build_record

datas = [(str(ROOT / "src" / name), str(Path(name).parent)) for name in HELPERS]
datas.extend(collect_data_files("acp_gateway"))
for distribution in ("acp-gateway", "agent-client-protocol", "mcp"):
    datas.extend(copy_metadata(distribution))
hidden = []
for package in ("acp_gateway", "uvicorn", "websockets", "anyio"):
    hidden.extend(collect_submodules(package))

analysis = Analysis(
    [str(ROOT / "scripts/binary_entry.py")],
    datas=datas,
    hiddenimports=hidden,
)
# Third-party hooks can add metadata themselves, so filter the final table.
data = [item for item in analysis.datas if not build_record(item[0])]
exe = EXE(
    PYZ(analysis.pure),
    analysis.scripts,
    analysis.binaries,
    data,
    [],
    name="acpgw",
    console=True,
    upx=False,
)
