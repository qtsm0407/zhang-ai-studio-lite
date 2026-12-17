"""Integration checks on the disposable Ubuntu runner only."""
import base64
import io
import os
import subprocess
import sys
import time
from urllib.parse import urljoin
import requests
import urllib3

assert os.environ.get("GITHUB_ACTIONS") == "true"
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
base = "https://localhost:8443"
client = requests.Session()
client.verify = False  # disposable local TLS certificate
def setting(file, key):
    line = subprocess.check_output(["sudo", "grep", "^" + key + "=", "/etc/" + file + ".env"], text=True)
    return line.strip().split("=", 1)[1]

token = setting("studio-mcp", "QB_MCP_TOKEN")
endpoint = base + "/api/mcp"
def rpc(method, params, notification=False):
    payload = {"jsonrpc": "2.0", "method": method, "params": params}
    if not notification:
        payload["id"] = 1
    res = client.post(endpoint, json=payload, timeout=45, headers={
        "Authorization": "Bearer " + token, "Accept": "application/json, text/event-stream"})
    res.raise_for_status()
    if not notification:
        obj = res.json()
        assert "error" not in obj, obj.get("error")
        return obj["result"]

def call(name, /, **params):
    result = rpc("tools/call", {"name": name, "arguments": params})
    assert not result.get("isError"), str(result.get("content"))[:350]
    print(name, "OK")
    return result

for attempt in range(30):
    try:
        if requests.get("http://127.0.0.1:8081/mcp", timeout=2).status_code == 401:
            break
    except requests.ConnectionError:
        pass
    time.sleep(1)
else:
    raise AssertionError("MCP did not start")
assert client.post(endpoint, json={}).status_code == 401
assert client.post(endpoint, json={}, headers={"Authorization":"Bearer invalid"}).status_code == 401
auth = {"Authorization": "Bearer " + token}
assert client.get(base + "/工作台/catalog.json", headers=auth).status_code == 401
assert client.post(base + "/api/material/upload", headers=auth).status_code == 401
init = rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                         "clientInfo": {"name": "studio-ci", "version": "1"}})
print(init["protocolVersion"])
rpc("notifications/initialized", {}, True)
names = {tool["name"] for tool in rpc("tools/list", {})["tools"]}
print(sorted(names))
expected = {"find", "bank_search", "bank_show", "bank_validate", "topics"}
if sys.argv[1] == "read":
    assert names == expected
    call("topics", chapter=1)
    call("find", query="集合")
    call("bank_search", limit=3)
    import asyncio
    import ssl
    from check_mcp import check
    crt = subprocess.check_output(["sudo", "cat", "/var/lib/caddy/.local/share/caddy/pki/authorities/local/root.crt"], text=True)
    for mode in ("auto", "2026-07-28"):
        asyncio.run(check(endpoint, token, mode=mode, context=ssl.create_default_context(cadata=crt)))
    sys.exit(0)

assert names == expected | {"material_upload"}
from docx import Document
from pptx import Presentation
import pymupdf
from playwright.sync_api import sync_playwright
password = setting("studio", "WORKSPACE_PASSWORD")
web = requests.Session()
web.verify = False
web.headers["Origin"] = base
web.post(base + "/api/login", json={"username":"teacher","password":password}).raise_for_status()
word = Document()
word.add_paragraph("集合函数 StudioWord")
slides = Presentation()
slides.slides.add_slide(slides.slide_layouts[0]).shapes.title.text = "集合函数 StudioSlides"
doc, ppt = io.BytesIO(), io.BytesIO()
word.save(doc)
slides.save(ppt)
result = web.post(base + "/api/material/upload", params={"name":"StudioWord.docx","type":"讲义"},
                  data=doc.getvalue(),headers={"Content-Type":"application/octet-stream"})
assert result.ok, result.text[:300]
call("material_upload", name="StudioSlides.pptx", type="课件",
     content_base64=base64.b64encode(ppt.getvalue()).decode())
# Generate real legacy Office binaries with a disposable, separate LibreOffice profile.
for ext, source, name, kind in [("doc", doc, "LegacyWord", "讲义"), ("ppt", ppt, "LegacySlides", "课件")]:
    cmd = ["sudo", "docker", "exec", "-i", "studio-office"]
    subprocess.run(cmd + ["sh", "-c", f"cat > /tmp/legacy.{ext}x"], input=source.getvalue(), check=True)
    subprocess.run(cmd + ["soffice", "-env:UserInstallation=file:///tmp/legacy-profile", "--headless",
                          "--convert-to", ext, "--outdir", "/tmp", "/tmp/legacy." + ext + "x"], check=True, timeout=45)
    binary = subprocess.check_output(cmd + ["cat", "/tmp/legacy." + ext])
    assert binary.startswith(bytes.fromhex("d0cf11e0"))
    legacy = web.post(base + "/api/material/upload", params={"name":name+"."+ext,"type":kind},
                      data=binary,headers={"Content-Type":"application/octet-stream"})
    legacy.raise_for_status()
url = base + "/工作台/catalog.json"
for attempt in range(90):
    items = web.get(url).json()["items"]
    if len(items) == 4 and all(x["preview"] == "pdf" for x in items):
        break
    time.sleep(1)
else:
    raise AssertionError(str(items)[:600])
for item in items:
    status = web.get(base + "/api/material/preview", params={"id":item["id"]}).json()["data"]
    assert status == {"state":"ready","href":item["preview_href"]}
    href = urljoin(url, item["preview_href"])
    assert requests.get(href, verify=False, allow_redirects=False).status_code in (302, 401, 403)
    pdf = web.get(href)
    pdf.raise_for_status()
    with pymupdf.open(stream=pdf.content, filetype="pdf") as pages:
        text = pages[0].get_text().replace(" ","")
        assert "Studio" in text and "集合函数" in text, text[:100]
    print(item["format"], "PDF OK")
assert "StudioWord" in str(call("find", query="StudioWord"))
with sync_playwright() as pw:
    browser = pw.chromium.launch(channel="chrome", headless=True)
    page = browser.new_page(ignore_https_errors=True)
    page.set_default_timeout(12000)
    page.goto(base + "/login")
    page.fill("#username", "teacher")
    page.fill("#password", password)
    page.click("#login-submit")
    for label in ("StudioWord", "StudioSlides", "LegacyWord", "LegacySlides"):
        page.locator("a.resource-title", has_text=label).first.click()
        frame = page.locator("#ql-body iframe")
        frame.wait_for(state="attached")
        assert ".pdf" in frame.get_attribute("src")
        page.keyboard.press("Escape")
        print(label, "preview OK")
    browser.close()
# The original file remains retrievable if conversion is unavailable.
subprocess.run(["sudo", "docker", "stop", "studio-office"], check=True, timeout=40)
bad = web.post(base + "/api/material/upload", params={"name":"Unavailable.docx","type":"讲义"},
               data=doc.getvalue(),headers={"Content-Type":"application/octet-stream"})
bad.raise_for_status()
row = next(x for x in web.get(url).json()["items"] if "Unavailable" in x["path"])
for _ in range(20):
    state = web.get(base + "/api/material/preview", params={"id":row["id"]}).json()["data"]["state"]
    if state == "failed":
        break
    time.sleep(1)
assert state == "failed"
assert web.get(urljoin(url,row["href"])).content == doc.getvalue()
subprocess.run(["sudo","bash","server/office.sh"],check=True)
subprocess.run(["sudo","-u","studio","env","WORKSPACE_CONVERTER_URL=http://127.0.0.1:3001",
                ".venv/bin/python","workspace.py","convert","--retry-failed"],cwd="/opt/studio",check=True)
assert web.get(base + "/api/material/preview", params={"id":row["id"]}).json()["data"]["state"] == "ready"
print("Offline converter and retry OK")
