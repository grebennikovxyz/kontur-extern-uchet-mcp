"""Build a deterministic archive and independently verify the release contents."""
import hashlib
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "extern"
FILES = (".codex-plugin/plugin.json","api.py","bank_accounts.py","banks.py","card_file.py","choices.py","invoice.py",
         "ledger.py","mcp.json","mcp_skills.py","pairing.py","payment.py","plugin.json","pyproject.toml","registry.py","schemas.json",
         "plugin_catalog.py", "server.py","shipment.py","skills/extern-documents/SKILL.md","upd.py","uv.lock","vault.py","workflow.py")


def build():
    manifest = json.loads((SOURCE/"plugin.json").read_bytes())
    comp = json.loads((SOURCE/FILES[0]).read_bytes())
    assert all(manifest[k]==comp[k] for k in ("name","version"))
    config = json.loads((SOURCE/"mcp.json").read_bytes())
    assert config["mcpServers"][manifest["name"]]["args"][-1] == "${PLUGIN_ROOT}/server.py"
    out = ROOT/"dist"/(manifest["name"]+"-"+manifest["version"]+".zip")
    out.parent.mkdir(exist_ok=True)
    with ZipFile(out,"w") as z:
        for name in FILES:
            item = ZipInfo(name)
            item.create_system = 3
            item.external_attr = 0o100644 << 16
            z.writestr(item,(SOURCE/name).read_bytes(),compress_type=ZIP_DEFLATED)
    with ZipFile(out) as z:
        assert z.testzip() is None and set(z.namelist())==set(FILES)
        assert all(z.read(n)==(SOURCE/n).read_bytes() for n in FILES)
    print(out.name,hashlib.sha256(out.read_bytes()).hexdigest())
    return out


if __name__=="__main__":
    build()
