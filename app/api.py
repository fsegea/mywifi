from flask import Flask, jsonify, render_template, request
import requests
import json
import os
from datetime import datetime, timezone
from threading import Lock
from concurrent.futures import ThreadPoolExecutor, as_completed

DHCP_LEASES_URL = "http://10.10.0.254/cgi-bin/dhcp-leases.cgi"
HISTORY_FILE = os.environ.get("HISTORY_FILE", "/data/device_history.json")

app = Flask(__name__)

APS = {
    "ap1": "http://10.10.0.5",
    "ap2": "http://10.10.0.7",
    "ap3": "http://10.10.0.9",
}

_history_lock = Lock()


# ── History helpers ────────────────────────────────────────────────────────────

def _load_history() -> dict:
    if not os.path.exists(HISTORY_FILE):
        return {}
    try:
        with open(HISTORY_FILE, "r") as f:
            return json.load(f)
    except Exception as e:
        print(f"Error leyendo historial: {e}")
        return {}


def _save_history(history: dict):
    os.makedirs(os.path.dirname(HISTORY_FILE), exist_ok=True)
    try:
        with open(HISTORY_FILE, "w") as f:
            json.dump(history, f, indent=2)
    except Exception as e:
        print(f"Error guardando historial: {e}")


# ── DHCP ──────────────────────────────────────────────────────────────────────

def get_dhcp_leases():
    try:
        r = requests.get(DHCP_LEASES_URL, timeout=3)
        r.raise_for_status()
        leases = r.json()
        return {entry["mac"].lower(): entry for entry in leases}
    except Exception as e:
        print(f"Error obteniendo leases DHCP: {e}")
        return {}


# ── Routes ────────────────────────────────────────────────────────────────────

@app.route("/")
def index():
    return render_template("index.html")


def _query_ap(ap_name: str, base_url: str, leases: dict) -> list:
    """Consulta un AP y enriquece los clientes con datos DHCP. Thread-safe."""
    url = f"{base_url}/cgi-bin/noauth/wifi-map-json-5.cgi"
    try:
        r = requests.get(url, timeout=5)
        r.raise_for_status()
        clients = r.json()
        for c in clients:
            mac = c.get("mac", "").lower()
            c["ap"] = ap_name
            if mac in leases:
                c["ip"]       = leases[mac].get("ip")
                c["hostname"] = leases[mac].get("hostname")
            else:
                c["ip"]       = None
                c["hostname"] = None
        return clients
    except Exception as e:
        print(f"Error consultando {ap_name}: {e}")
        return []


@app.route("/wifi/clients")
def wifi_clients():
    # DHCP y APs se consultan en paralelo para minimizar latencia.
    # ThreadPoolExecutor lanza un hilo por AP (+ 1 para DHCP) y espera
    # a que todos terminen antes de continuar — el tiempo total es el
    # del AP más lento, no la suma de todos.
    with ThreadPoolExecutor(max_workers=len(APS) + 1) as executor:
        # Lanzamos DHCP en paralelo con los APs
        dhcp_future   = executor.submit(get_dhcp_leases)

        # Necesitamos las leases antes de enriquecer clientes,
        # así que primero esperamos solo a DHCP
        leases = dhcp_future.result()

        # Ahora lanzamos todos los APs a la vez
        ap_futures = {
            executor.submit(_query_ap, ap_name, base_url, leases): ap_name
            for ap_name, base_url in APS.items()
        }

        all_clients = []
        for future in as_completed(ap_futures):
            all_clients.extend(future.result())

    if all_clients:
        _update_history_from_clients(all_clients)

    return jsonify(all_clients)


@app.route("/wifi/kick", methods=["POST"])
def wifi_kick():
    data = request.json
    mac   = data.get("mac")
    iface = data.get("iface")
    ap    = data.get("ap")

    if not mac or not iface or not ap:
        return jsonify({"status": "error", "msg": "missing parameters"}), 400

    if ap not in APS:
        return jsonify({"status": "error", "msg": "unknown ap"}), 400

    url = f"{APS[ap]}/cgi-bin/noauth/kick.cgi?mac={mac}&iface={iface}"

    try:
        r = requests.get(url, timeout=6)
        r.raise_for_status()
        return jsonify(r.json())
    except Exception as e:
        return jsonify({"status": "error", "msg": str(e)}), 500


@app.route("/wifi/leases")
def wifi_leases():
    try:
        r = requests.get(DHCP_LEASES_URL, timeout=3)
        r.raise_for_status()
        return jsonify(r.json())
    except Exception as e:
        return jsonify({"status": "error", "msg": str(e)}), 500


# ── History endpoints ──────────────────────────────────────────────────────────

@app.route("/wifi/history")
def wifi_history():
    with _history_lock:
        history = _load_history()
    entries = sorted(history.values(), key=lambda x: x.get("last_seen", ""), reverse=True)
    return jsonify(entries)


@app.route("/wifi/history", methods=["DELETE"])
def wifi_history_delete():
    """
    Body: { "macs": ["aa:bb:...", ...] }
    Si macs está vacío o no se envía, borra todo.
    """
    data = request.json or {}
    macs = data.get("macs", [])

    with _history_lock:
        history = _load_history()
        if macs:
            for mac in macs:
                history.pop(mac.lower(), None)
        else:
            history = {}
        _save_history(history)

    entries = sorted(history.values(), key=lambda x: x.get("last_seen", ""), reverse=True)
    return jsonify(entries)


def _update_history_from_clients(clients: list):
    now = datetime.now(timezone.utc).isoformat()
    with _history_lock:
        history = _load_history()
        for c in clients:
            mac = c.get("mac", "").lower()
            if not mac:
                continue
            existing = history.get(mac, {})
            history[mac] = {
                "mac":       mac,
                "ip":        c.get("ip") or existing.get("ip"),
                "hostname":  c.get("hostname") or existing.get("hostname"),
                "last_seen": now,
            }
        _save_history(history)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8080, debug=True)
