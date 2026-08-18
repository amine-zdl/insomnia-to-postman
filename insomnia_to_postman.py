#!/usr/bin/env python3
import json
import re
import sys
from pathlib import Path

VAR_RE = re.compile(r"\{\{\s*_\.(.*?)\s*\}\}")


def cv(v):
    """Convert Insomnia {{ _.name }} variables to Postman {{name}}."""
    if not isinstance(v, str):
        return v
    return VAR_RE.sub(lambda m: "{{" + m.group(1).strip() + "}}", v)


def flatten(data, prefix=""):
    """Flatten nested environment objects using dot notation."""
    out = {}
    if not isinstance(data, dict):
        return out
    for k, v in data.items():
        key = f"{prefix}.{k}" if prefix else str(k)
        if isinstance(v, dict):
            out.update(flatten(v, key))
        elif isinstance(v, (list, tuple)):
            out[key] = json.dumps(v, separators=(",", ":"))
        elif v is None:
            out[key] = ""
        else:
            out[key] = str(v)
    return out


def pm_auth(auth, warnings, request_name):
    if not auth or not isinstance(auth, dict):
        return None

    t = (auth.get("type") or "").lower()
    if not t or t in {"none", "noauth"}:
        return None

    if t == "basic":
        return {
            "type": "basic",
            "basic": [
                {"key": "username", "value": cv(auth.get("username", "")), "type": "string"},
                {"key": "password", "value": cv(auth.get("password", "")), "type": "string"},
            ],
        }

    if t == "bearer":
        return {
            "type": "bearer",
            "bearer": [
                {"key": "token", "value": cv(auth.get("token", "")), "type": "string"}
            ],
        }

    if t in {"apikey", "api_key"}:
        add_to = str(auth.get("addTo", auth.get("in", "header"))).lower()
        location = "query" if "query" in add_to else "header"
        return {
            "type": "apikey",
            "apikey": [
                {"key": "key", "value": cv(auth.get("key", "")), "type": "string"},
                {"key": "value", "value": cv(auth.get("value", "")), "type": "string"},
                {"key": "in", "value": location, "type": "string"},
            ],
        }

    warnings.append(
        f'Auth "{t}" on request "{request_name}" was not converted; set it manually in Postman.'
    )
    return None


def pm_body(body):
    if not body or not isinstance(body, dict):
        return None

    mime = (body.get("mimeType") or "").lower()
    params = body.get("params")
    text = body.get("text")

    if mime == "application/x-www-form-urlencoded" and isinstance(params, list):
        return {
            "mode": "urlencoded",
            "urlencoded": [
                {
                    "key": cv(p.get("name", "")),
                    "value": cv(p.get("value", "")),
                    **({"disabled": True} if p.get("disabled") else {}),
                }
                for p in params
                if p.get("name") is not None
            ],
        }

    if mime.startswith("multipart/form-data") and isinstance(params, list):
        formdata = []
        for p in params:
            if p.get("name") is None:
                continue
            item = {
                "key": cv(p.get("name", "")),
                **({"disabled": True} if p.get("disabled") else {}),
            }
            if str(p.get("type", "")).lower() == "file":
                item["type"] = "file"
                item["src"] = cv(p.get("fileName") or p.get("value") or "")
            else:
                item["type"] = "text"
                item["value"] = cv(p.get("value", ""))
            formdata.append(item)
        return {"mode": "formdata", "formdata": formdata}

    if text is not None:
        result = {"mode": "raw", "raw": cv(text)}
        if "json" in mime:
            result["options"] = {"raw": {"language": "json"}}
        elif "xml" in mime:
            result["options"] = {"raw": {"language": "xml"}}
        return result

    return None


def request_to_postman(r, warnings):
    headers = []
    for h in r.get("headers") or []:
        if h.get("name") is None:
            continue
        headers.append(
            {
                "key": cv(h.get("name", "")),
                "value": cv(h.get("value", "")),
                **({"disabled": True} if h.get("disabled") else {}),
            }
        )

    url = cv(r.get("url", ""))
    query = []
    for p in r.get("parameters") or []:
        if p.get("name") is None:
            continue
        query.append(
            {
                "key": cv(p.get("name", "")),
                "value": cv(p.get("value", "")),
                **({"disabled": True} if p.get("disabled") else {}),
            }
        )

    pm_url = {"raw": url}
    if query:
        pm_url["query"] = query

    req = {
        "method": (r.get("method") or "GET").upper(),
        "header": headers,
        "url": pm_url,
    }

    body = pm_body(r.get("body"))
    if body:
        req["body"] = body

    auth = pm_auth(r.get("authentication"), warnings, r.get("name", "(unnamed)"))
    if auth:
        req["auth"] = auth

    if r.get("description"):
        req["description"] = cv(r["description"])

    return {
        "name": r.get("name") or "(unnamed request)",
        "request": req,
        "response": [],
    }


def merged_env_data(env, by_id):
    chain = []
    cur = env
    seen = set()
    while cur and cur.get("_id") not in seen:
        seen.add(cur.get("_id"))
        if cur.get("_type") == "environment":
            chain.append(cur.get("data") or {})
        parent = by_id.get(cur.get("parentId"))
        cur = parent if parent and parent.get("_type") == "environment" else None

    merged = {}
    for data in reversed(chain):
        merged.update(flatten(data))
    return merged


def safe_name(name):
    name = re.sub(r'[<>:"/\\|?*]+', "_", name).strip(" .")
    return name or "environment"


def main():
    if len(sys.argv) != 2:
        print(f"Usage: {Path(sys.argv[0]).name} <insomnia-export.json>")
        sys.exit(2)

    src = Path(sys.argv[1])
    with src.open("r", encoding="utf-8") as f:
        data = json.load(f)

    if data.get("_type") != "export" or "resources" not in data:
        raise SystemExit("This does not look like an Insomnia export JSON file.")

    resources = data["resources"]
    by_id = {r.get("_id"): r for r in resources if r.get("_id")}
    warnings = []

    workspace = next((r for r in resources if r.get("_type") == "workspace"), None)
    collection_name = (workspace or {}).get("name") or src.stem

    collection = {
        "info": {
            "name": collection_name,
            "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json",
        },
        "item": [],
    }

    folders = {}
    for r in resources:
        if r.get("_type") == "request_group":
            folders[r["_id"]] = {"name": r.get("name") or "(unnamed folder)", "item": []}

    for r in resources:
        if r.get("_type") != "request_group":
            continue
        node = folders[r["_id"]]
        parent_id = r.get("parentId")
        if parent_id in folders:
            folders[parent_id]["item"].append(node)
        else:
            collection["item"].append(node)

    for r in resources:
        if r.get("_type") != "request":
            continue
        item = request_to_postman(r, warnings)
        parent_id = r.get("parentId")
        if parent_id in folders:
            folders[parent_id]["item"].append(item)
        else:
            collection["item"].append(item)

    supported = {"workspace", "request_group", "request", "environment", "cookie_jar", "api_spec"}
    unsupported = sorted(
        {
            r.get("_type")
            for r in resources
            if r.get("_type") not in supported and r.get("_type")
        }
    )
    if unsupported:
        warnings.append("Unsupported Insomnia resource types found: " + ", ".join(unsupported))

    collection_out = src.with_name(src.stem + ".postman_collection.json")
    with collection_out.open("w", encoding="utf-8") as f:
        json.dump(collection, f, indent=2, ensure_ascii=False)
    print(f"Wrote collection: {collection_out}")

    for env in [r for r in resources if r.get("_type") == "environment"]:
        vals = merged_env_data(env, by_id)
        pm_env = {
            "name": env.get("name") or "Environment",
            "values": [
                {"key": k, "value": cv(v), "enabled": True} for k, v in vals.items()
            ],
            "_postman_variable_scope": "environment",
            "_postman_exported_using": "insomnia_to_postman.py",
        }
        env_out = src.with_name(
            src.stem + "." + safe_name(pm_env["name"]) + ".postman_environment.json"
        )
        with env_out.open("w", encoding="utf-8") as f:
            json.dump(pm_env, f, indent=2, ensure_ascii=False)
        print(f"Wrote environment: {env_out}")

    if warnings:
        print("\nWarnings:")
        for warning in warnings:
            print(" - " + warning)


if __name__ == "__main__":
    main()
