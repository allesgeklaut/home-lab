"""Switch only Open WebUI image generation and editing to the chatgpt-images
shim, with private rollback. Targets the image connections framework that
Open WebUI v0.13 actually serves requests with.

The legacy single-engine keys (image_generation.engine and friends) stopped
driving requests once the connections migration ran: /images/generations and
/images/edit resolve ``image_generation.default_model`` / ``images.edit.default_model``
(``{connection_id}:{model_id}``) against the ``images.connections`` list. This
script therefore:

  - adds (or refreshes) an openai-type connection pointing at the shim,
    with the LiteLLM gateway key and model_ids ["chatgpt-image"],
  - sets both default_model keys to that connection's chatgpt-image model,
  - disables comfyui-type connections so ComfyUI stays reachable only through
    its MCP, kept in place for rollback.

Run on the host. Never prints credentials; never modifies chat settings.
Open WebUI's per-key config is read from SQLite on every request, so no
restart is needed.
"""

import argparse
import json
import os
import sqlite3
import tempfile
import time
import uuid
from pathlib import Path

CONNECTIONS_KEY = "images.connections"
GENERATION_DEFAULT_KEY = "image_generation.default_model"
EDIT_DEFAULT_KEY = "images.edit.default_model"
KEYS = (CONNECTIONS_KEY, GENERATION_DEFAULT_KEY, EDIT_DEFAULT_KEY)

ADAPTER_URL = "http://chatgpt-images:8180/v1"
MODEL_ID = "chatgpt-image"


def upsert(connection, key, value):
    connection.execute(
        "INSERT INTO config(key,value,updated_at) VALUES(?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
        (key, json.dumps(value), int(time.time())),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", default="/opt/stacks/webui/data/webui.db")
    parser.add_argument("--gateway-key", default="/opt/secrets/litellm.key")
    parser.add_argument("--restore", type=Path, help="Restore only the keys saved by this script")
    args = parser.parse_args()
    # Refuse SQLite's default create-on-missing behavior.
    database = Path(args.database).resolve(strict=True)
    connection = sqlite3.connect(database, timeout=20)
    try:
        connection.execute("BEGIN IMMEDIATE")
        if args.restore:
            previous = json.loads(args.restore.read_text())
            if not isinstance(previous, dict) or set(previous) != set(KEYS):
                raise SystemExit("Not an image connections backup")
            for key, row in previous.items():
                if row is None:
                    connection.execute("DELETE FROM config WHERE key=?", (key,))
                else:
                    connection.execute(
                        "INSERT INTO config(key,value,updated_at) VALUES(?,?,?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
                        (key, row[0], row[1]),
                    )
            connection.commit()
            print("Restored previous image connections and default models. Chat settings unchanged.")
            return

        token = Path(args.gateway_key).read_text().strip()
        if not token:
            raise SystemExit("Gateway key file is empty")
        row = connection.execute("SELECT value FROM config WHERE key=?", (CONNECTIONS_KEY,)).fetchone()
        connections = json.loads(row[0]) if row else []
        if not isinstance(connections, list):
            raise SystemExit(f"{CONNECTIONS_KEY} is not a list; refusing to touch it")

        # Private rollback of exactly the keys this script writes.
        directory = Path(tempfile.mkdtemp(prefix="webui-image-connections-", dir="/tmp/opencode"))
        backup = directory / "previous.json"
        previous = {
            key: connection.execute("SELECT value,updated_at FROM config WHERE key=?", (key,)).fetchone()
            for key in KEYS
        }
        fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as output:
            json.dump(previous, output)

        # Refresh the shim connection if it exists, else append a new one.
        shim = next((c for c in connections if isinstance(c, dict) and c.get("url") == ADAPTER_URL), None)
        if shim is None:
            shim = {"id": str(uuid.uuid4())}
            connections.append(shim)
        shim.update(
            {
                "name": "ChatGPT Images",
                "type": "openai",
                "url": ADAPTER_URL,
                "key": token,
                "config": {
                    "enable": True,
                    "capabilities": {"image_generation": True, "image_edit": True},
                    "model_ids": [MODEL_ID],
                    "access_grants": [{"principal_type": "user", "principal_id": "*", "permission": "read"}],
                    "auth_type": "bearer",
                    "headers": {},
                    "size": "1024x1024",
                    "edit_size": "",
                    "steps": None,
                    "api_version": "",
                    "params": {"quality": "high", "output_format": "png"},
                    "endpoint_method": "",
                },
            }
        )

        # ComfyUI stays available to Open WebUI only through its MCP.
        disabled = []
        for c in connections:
            if isinstance(c, dict) and c is not shim and c.get("type") == "comfyui":
                config = c.setdefault("config", {})
                if config.get("enable", True):
                    config["enable"] = False
                    disabled.append(c.get("name") or c.get("id"))

        model_ref = f"{shim['id']}:{MODEL_ID}"
        upsert(connection, CONNECTIONS_KEY, connections)
        upsert(connection, GENERATION_DEFAULT_KEY, model_ref)
        upsert(connection, EDIT_DEFAULT_KEY, model_ref)
        connection.commit()
        print(f"Image generation and editing default to {model_ref}.")
        if disabled:
            print(f"Disabled comfyui connection(s): {', '.join(disabled)} (kept for rollback).")
        print("Chat settings unchanged.")
        print("Private rollback file:", backup)
    finally:
        connection.close()


if __name__ == "__main__":
    main()
