import json
import http.client
import os
from urllib.parse import urlsplit


def post(config, body):
    url = urlsplit(os.environ[config.get("url_env", "CHARTER_WEBHOOK_URL")])
    if url.scheme != "https" or not url.hostname or url.username:
        raise ValueError("HTTPS webhook required")
    conn = http.client.HTTPSConnection(url.hostname, url.port, timeout=15)
    try:
        conn.request(
            "POST",
            (url.path or "/") + ("?" + url.query if url.query else ""),
            json.dumps(body),
            {"Content-Type": "application/json"},
        )
        response = conn.getresponse()
        if not 200 <= response.status < 300:
            raise ValueError("notification rejected")
        return response.read(65536)
    except http.client.HTTPException as exc:
        raise ValueError("unconfirmed webhook response") from exc
    finally:
        conn.close()


def send(config, item, summary):
    return "webhook:" + json.loads(post(config, dict(item=item, summary=summary)))["id"]
