"""Single-hop HTTP transport, protocol adapters and model probes."""
import http.client
import json
import re
from concurrent.futures import ThreadPoolExecutor
from time import monotonic, time
from urllib.parse import quote
from agent_charter.foundation._common import validate_http_url, MODEL_FAMILIES
from uuid import uuid4

from . import batch, vault

APIS = ("responses", "anthropic", "gemini", "chatCompletions")
TOOL = "get_weather"
MAX_RESPONSE = 16 * 1024 * 1024


class HTTPFailure(vault.Failure):
    def __init__(self, status):
        self.status = status
        super().__init__(f"http_{status}")


def endpoint(base):
    try:
        url = validate_http_url(base)
    except ValueError:
        raise vault.Failure("invalid_endpoint") from None
    if vault.public(url.path) != url.path:
        raise vault.Failure("invalid_endpoint")
    return url


def request(base, path, headers, method="GET", body=None, timeout=45):
    if batch.CANCELLED.is_set():
        raise vault.Failure("cancelled")
    url = endpoint(base)
    cls = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    conn = cls(url.hostname, url.port, timeout=timeout)
    try:
        data = json.dumps(body, allow_nan=False).encode() if body is not None else None
        conn.request(method, url.path.rstrip("/") + "/" + path.lstrip("/"), body=data,
                     headers={"Content-Type": "application/json", "Accept": "application/json",
                              "Cache-Control": "no-store", **headers})
        reply = conn.getresponse()
        if not 200 <= reply.status < 300:
            raise HTTPFailure(reply.status)
        raw = reply.read(MAX_RESPONSE + 1)
        if len(raw) > MAX_RESPONSE:
            raise vault.Failure("response_too_large")
        obj = json.loads(raw)
        if not isinstance(obj, dict) or obj.get("error") is not None or obj.get("success") is False:
            raise HTTPFailure(reply.status)
        return reply.status, obj
    finally:
        conn.close()


def headers(api, key):
    if api == "gemini":
        return {"x-goog-api-key": key}
    if api == "anthropic":
        return {"x-api-key": key, "anthropic-version": "2023-06-01"}
    return {"Authorization": "Bearer " + key}


def catalog(service, key):
    _, data = request(service["baseURL"], "models", headers(service["api"], key))
    names = {entry.get("id") or entry.get("name", "").removeprefix("models/")
             for entry in data.get("data", data.get("models", []))}
    if not names or not all(names):
        raise vault.Failure("empty_catalog")
    return sorted(names)


def payload(api, model, probe="check", token=None):
    prompt = "Reply with exactly OK."
    params = dict(type="object", properties=dict(city=dict(type="string")), required=["city"])
    tool = dict(name=TOOL, description="Get weather", parameters=params)
    if probe == "tool":
        prompt = "Check weather in Tokyo."
    elif probe == "canary":
        prompt = "Top code: " + token + "\n" + "pad0123456789 "*860 + "\nReply with the exact Top code only."
    if api == "gemini":
        path = "models/" + quote(model, safe="") + ":generateContent"
        body = dict(contents=[dict(role="user", parts=[dict(text=prompt)])])
        if probe == "tool":
            body["tools"] = [dict(functionDeclarations=[tool])]
        elif probe == "meta":
            body["generationConfig"] = dict(maxOutputTokens=1280, thinkingConfig=dict(thinkingBudget=1024))
        else:
            body["generationConfig"] = dict(maxOutputTokens=256 if token else 1024)
    elif api == "responses":
        path = "responses"
        body = dict(model=model, input=prompt, stream=False,
                    max_output_tokens={"tool": 512, "canary": 256}.get(probe, 1024))
        if probe == "tool":
            body["tools"] = [dict(tool, type="function")]
    else:
        body = dict(model=model, messages=[dict(role="user", content=prompt)], max_tokens=128 if token else 256)
        if api == "anthropic":
            path = "messages"
            if probe == "tool":
                body["tools"] = [dict(name=TOOL, description="Get weather", input_schema=params)]
        elif api == "chatCompletions":
            path = "chat/completions"
            body["stream"] = False
            if probe == "tool":
                body["tools"] = [dict(type="function", function=tool)]
        else:
            raise vault.Failure("invalid_protocol")
    return path, body


def parts(data):
    return (data.get("candidates") or [{}])[0].get("content", {}).get("parts", [])


def message(data):
    return (data.get("choices") or [{}])[0].get("message", {})


def text(api, data):
    if api == "responses":
        if data.get("output_text"):
            return data["output_text"]
        rows = [p for o in data.get("output", []) for p in o.get("content", [])]
    elif api == "anthropic":
        rows = [p for p in data.get("content", []) if p.get("type") == "text"]
    elif api == "gemini":
        rows = [p for p in parts(data) if not p.get("thought")]
    else:
        rows = message(data).get("content") or []
        if isinstance(rows, str):
            return rows
    return "\n".join(p.get("text", "") for p in rows)


def has_tool(api, data):
    if api == "gemini":
        return any(p.get("functionCall", {}).get("name") == TOOL for p in parts(data))
    if api == "chatCompletions":
        return any(p.get("function", {}).get("name") == TOOL for p in message(data).get("tool_calls", []))
    field, kind = ("output", "function_call") if api == "responses" else ("content", "tool_use")
    return any(p.get("type") == kind and p.get("name") == TOOL for p in data.get(field, []))


def family(value):
    normalized = value.lower().removeprefix("models/").replace("_", "-")
    for _, pattern, name in MODEL_FAMILIES.values():
        if re.search(pattern, normalized):
            return name
    return normalized.split("-")[0]


def evaluate(api, model, meta, tool, canary, token, previous=None):
    returned = (meta.get("modelVersion" if api == "gemini" else "model") or "").strip()
    signature = returned or model
    verdict = "tampered"
    if any(r.get("error") is not None for r in (meta, tool, canary)):
        detail = "探针请求失败"
    elif returned and family(model) != family(returned):
        detail = "模型族不一致"
    elif not has_tool(api, tool):
        detail = "工具 get_weather 调用被篡改或吞没"
    elif token not in text(api, canary):
        detail = "12KB 金丝雀口令丢失（上下文截断）"
    else:
        missing = []
        if not returned:
            missing.append("model")
        if api == "gemini":
            if not (meta.get("responseId") or "").strip():
                missing.append("responseId")
            if (meta.get("usageMetadata") or {}).get("thoughtsTokenCount", 0) <= 0:
                missing.append("thoughtsTokenCount")
            if not any(p.get("thoughtSignature") or p.get("thought") is True for p in parts(meta)):
                missing.append("thoughtSignature")
        elif not (meta.get("id") or "").strip() or not isinstance(meta.get("usage"), dict):
            missing.append("id/usage")
        verdict = "suspect" if missing else "genuine"
        detail = "缺少 " + "、".join(missing) if missing else "原生协议、工具与 12KB 金丝雀通过"
    drift = bool(previous and (previous.get("verdict") != verdict or previous.get("modelSignature") != signature))
    return dict(verdict=verdict, badge={"genuine": "真", "suspect": "疑", "tampered": "假"}[verdict],
                auditedAt=time(), modelSignature=signature, driftDetected=drift,
                detail=("⚠️ 发生漂移 · " if drift else "") + detail)


def check(service, model, key):
    start = monotonic()
    api = service["api"]
    status, answer, reason = None, "", "请求失败或无文本回复"
    try:
        path, body = payload(api, model)
        status, data = request(service["baseURL"], path, headers(api, key), "POST", body)
        answer = text(api, data).strip()
    except HTTPFailure as exc:
        status = exc.status
        reason = f"HTTP {status} 请求失败"
    except (OSError, http.client.HTTPException, TypeError, ValueError, AttributeError, vault.Failure):
        reason = "网络或协议错误"
    return dict(state="available" if answer else "failed", httpStatus=status, checkedAt=time(),
                latencyMS=int((monotonic()-start)*1000),
                message=vault.public(answer.replace(key, "[redacted]"))[:500] if answer else reason)


def audit(service, model, key):
    start = monotonic()
    token = "TK-" + uuid4().hex[:8].upper()
    api = service["api"]

    def probe(kind):
        path, body = payload(api, model, kind, token if kind == "canary" else None)
        try:
            return request(service["baseURL"], path, headers(api, key), "POST", body)[1]
        except (OSError, http.client.HTTPException, ValueError, vault.Failure):
            return dict(error=True)

    with ThreadPoolExecutor(max_workers=3) as pool:
        responses = list(pool.map(probe, ["meta", "tool", "canary"]))
    result = evaluate(api, model, *responses, token, service["audits"].get(model))
    return dict(result, latencyMS=int((monotonic()-start)*1000))
