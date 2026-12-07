"""Verify the packaged stdio command. Live mode performs read-only vendor calls."""
import asyncio
import base64
import json
import os
from pathlib import Path
import sys
import tempfile
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

ROOT = Path(__file__).resolve().parents[1]


async def check(root, live, state):
    config = json.loads((root/"mcp.json").read_bytes())["mcpServers"]["extern-documents"]
    env = {k:os.environ[k] for k in ("PATH","SYSTEMROOT","WINDIR","TEMP","TMP","APPDATA","USERPROFILE","UV_CACHE_DIR","UV_PYTHON","UV_LINK_MODE","UV_OFFLINE") if k in os.environ}
    env["LOCALAPPDATA"]=state
    if live:
        env["EVRIKA_API_TOKEN"]=os.environ["EVRIKA_API_TOKEN"]
    cmd = StdioServerParameters(command=config["command"],args=[v.replace("${PLUGIN_ROOT}",str(root)) for v in config["args"]],cwd=root,env=env)
    async with stdio_client(cmd) as (reader,writer), ClientSession(reader,writer) as session:
        await session.initialize()
        tools = await session.list_tools()
        print("MCP tools",len(tools.tools))
        assert {"issue_invoice","document_from_bill","bill_settlement","ensure_contractor"} <= {t.name for t in tools.tools}
        listing = await session.list_resources()
        assert len(listing.resources)==1
        async def call(name,args):
            res=await session.call_tool(name,args)
            if res.is_error:
                raise RuntimeError("Failed: "+name+" "+res.content[0].text)
            return json.loads(res.content[0].text),res
        setup,_=await call("setup_extern",{})
        if not live:
            assert setup["status"]=="key_required"
            return
        assert setup["status"]=="ready"
        oid=setup["organizations"][0]["id"]
        org={"organization_id":oid}
        for name in ("list_bank_accounts","list_contractors","list_products","list_bills"):
            result,_=await call(name,org if name=="list_bank_accounts" else dict(org,limit=1))
            print(name,"OK")
        if not result["items"]:
            print("No existing invoice");return
        ref=dict(org,bill_id=result["items"][0]["id"])
        summary,_=await call("bill_settlement",ref)
        assert "balance" in summary
        draft,shipment=await call("document_from_bill",dict(ref,draft_pdf=True))
        assert draft["lines"] and draft["kind"]=="upd"
        assert len(shipment.content)==2 and base64.b64decode(shipment.content[1].resource.blob).startswith(b"%PDF-")
        print("bill_settlement and UPD PDF attachment OK")
        meta,pdf=await call("invoice_pdf",ref)
        assert meta["status"]=="issued" and len(pdf.content)==2
        assert base64.b64decode(pdf.content[1].resource.blob).startswith(b"%PDF-")
        print("Existing invoice PDF with embedded resource OK")


if __name__=="__main__":
    root = Path(os.environ.get("EXTERN_SMOKE_ROOT",ROOT/"extern")).resolve()
    with tempfile.TemporaryDirectory() as state:
        asyncio.run(check(root,"--live" in sys.argv,state))
