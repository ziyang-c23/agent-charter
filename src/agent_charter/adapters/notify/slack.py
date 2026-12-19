from hashlib import sha256
from .webhook import post


def send(config, item, summary):
    text = f"{item} · {summary}"
    if post(config, dict(text=text)).strip() != b"ok":
        raise ValueError("unconfirmed Slack response")
    return "slack:" + sha256(text.encode()).hexdigest()
