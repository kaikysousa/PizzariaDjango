"""Gate: preco do carrinho sobrevive a null e a decimal com virgula."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import websocket

ROOT = Path(__file__).resolve().parent.parent
PYTHON = sys.executable
PORT = 8797
DEBUG_PORT = 9335
DB = Path(tempfile.gettempdir()) / "opencode" / "gate-cart-price.sqlite3"
CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
if not os.path.exists(CHROME):
    CHROME = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"

env = dict(os.environ)
env["DJANGO_DB_PATH"] = str(DB)
env["DJANGO_DEBUG"] = "1"


def run(command):
    result = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True)
    if result.returncode != 0:
        print(result.stdout)
        print(result.stderr)
        raise SystemExit(f"FAIL: {' '.join(command)}")
    return result.stdout


class CDP:
    def __init__(self, ws_url):
        self.ws = websocket.create_connection(ws_url, timeout=30)
        self.seq = 0

    def call(self, method, **params):
        self.seq += 1
        self.ws.send(json.dumps({"id": self.seq, "method": method, "params": params}))
        while True:
            message = json.loads(self.ws.recv())
            if message.get("id") == self.seq:
                if "error" in message:
                    raise RuntimeError(message["error"])
                return message.get("result", {})

    def eval(self, expression):
        result = self.call(
            "Runtime.evaluate",
            expression=expression,
            returnByValue=True,
            awaitPromise=True,
        )
        return result.get("result", {}).get("value")


DB.unlink(missing_ok=True)
run([PYTHON, "manage.py", "migrate", "--noinput"])
run([PYTHON, "scripts/seed_products.py"])

server = subprocess.Popen(
    [PYTHON, "manage.py", "runserver", f"127.0.0.1:{PORT}", "--noreload"],
    cwd=ROOT,
    env=env,
    stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL,
)
profile = tempfile.mkdtemp(prefix="gate-cart-price-")
chrome = subprocess.Popen(
    [
        CHROME,
        "--headless=new",
        "--disable-gpu",
        "--no-first-run",
        f"--remote-debugging-port={DEBUG_PORT}",
        f"--user-data-dir={profile}",
        "about:blank",
    ],
    stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL,
)

try:
    for _ in range(80):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/", timeout=1):
                break
        except Exception:
            time.sleep(0.25)
    else:
        raise SystemExit("FAIL: servidor não subiu")

    for _ in range(80):
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{DEBUG_PORT}/json/version", timeout=1
            ):
                break
        except Exception:
            time.sleep(0.25)
    else:
        raise SystemExit("FAIL: Chrome não abriu a porta de depuração")

    request = urllib.request.Request(
        f"http://127.0.0.1:{DEBUG_PORT}/json/new?about:blank", method="PUT"
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        target = json.load(response)
    cdp = CDP(target["webSocketDebuggerUrl"])
    cdp.call("Page.enable")
    cdp.call("Runtime.enable")
    cdp.call("Page.navigate", url=f"http://127.0.0.1:{PORT}/")
    time.sleep(1)

    preco_html = cdp.eval("document.querySelector('.js-adicionar').dataset.preco")
    produto_id = cdp.eval("Number(document.querySelector('.js-adicionar').dataset.id)")
    if not preco_html or "," in preco_html:
        raise SystemExit(f"FAIL: data-preco localizado ou ausente: {preco_html!r}")
    preco_esperado = preco_html.replace(".", ",")

    # Item salvo pela versão antiga: JSON.stringify(NaN) grava null.
    cdp.eval(
        "localStorage.setItem('carrinho:v2', JSON.stringify({"
        f"'{produto_id}': {{ids: [{produto_id}], nome: 'Item antigo', "
        "preco: null, quantidade: 1}}));"
        "location.reload();"
    )
    time.sleep(1)
    total = cdp.eval("document.getElementById('carrinho-total').textContent")
    storage = cdp.eval("localStorage.getItem('carrinho:v2')")
    if not storage or "null" in storage:
        raise SystemExit(f"FAIL: item antigo não foi corrigido: {storage!r}")
    if preco_esperado not in total:
        raise SystemExit(
            f"FAIL: total do item antigo: {total!r} (html={preco_html!r}, "
            f"esperado={preco_esperado!r})"
        )

    # HTML antigo entregava data-preco="35,00" em pt-BR.
    cdp.eval(
        "localStorage.removeItem('carrinho:v2');"
        "location.reload();"
    )
    time.sleep(1)
    cdp.eval(
        "const b = document.querySelector('.js-adicionar');"
        "b.dataset.preco = '35,00'; b.click();"
    )
    time.sleep(0.5)
    total = cdp.eval("document.getElementById('carrinho-total').textContent")
    storage = cdp.eval("localStorage.getItem('carrinho:v2')")
    if not storage or '"preco":null' in storage or '"preco":0' in storage:
        raise SystemExit(f"FAIL: preco com vírgula virou inválido: {storage!r}")
    if "35,00" not in total:
        raise SystemExit(f"FAIL: total do preço com vírgula: {total!r}")

    print(f"html={preco_html} total_com_virgula={total}")
finally:
    for process in (chrome, server):
        process.terminate()
        try:
            process.wait(timeout=8)
        except Exception:
            process.kill()
    shutil.rmtree(profile, ignore_errors=True)
    DB.unlink(missing_ok=True)

print("GATE_CART_PRICE ok")
