"""Runs the API on this machine against an in-memory DynamoDB (moto), for testing the
app in an emulator without going anywhere near the real AWS tables.

Nothing here talks to AWS: every boto3 call is intercepted by moto, emails are printed
to this console instead of sent, and push notifications are logged instead of sent.
All data is lost when the server stops.

Usage (from webapp/):
    .venv\\Scripts\\python scripts\\local_server.py            # port 8000
Then build the app against it:
    android> gradlew installDebug -PapiBaseUrl=http://10.0.2.2:8000/

Extra local-only endpoints (not part of the real API):
    GET  /local/state                         current fake date + offset
    POST /local/advance-day?days=1            move the fake "today" forward/back
    GET  /local/users                         every user record (incl. streaks)
    POST /local/set-streak                    {"display_name", "game", ...streak fields}
"""
import json
import os
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# Fake credentials so boto3 can never pick up real ones from ~/.aws.
for key in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_SECURITY_TOKEN"):
    os.environ[key] = "local-testing"
os.environ.pop("AWS_PROFILE", None)
os.environ["AWS_REGION"] = os.environ["AWS_DEFAULT_REGION"] = "us-east-1"
os.environ["JWT_SECRET"] = "local-only-secret"
os.environ["ALLOW_DEV_LOGIN"] = "true"
os.environ["RESEND_API_KEY"] = ""
os.environ["RESEND_SENDER_EMAIL"] = "local@example.com"
# Dev-login accounts get a synthetic email; make them developers so the dev panel works.
os.environ.setdefault("DEVELOPER_EMAILS", "dunkertheepic13@gmail.com")

import boto3  # noqa: E402
import yaml  # noqa: E402
from moto import mock_aws  # noqa: E402

_mock = mock_aws()
_mock.start()

from app.config import settings  # noqa: E402


def _create_tables() -> None:
    class _CfnLoader(yaml.SafeLoader):
        pass

    _CfnLoader.add_multi_constructor("!", lambda loader, suffix, node: (
        loader.construct_scalar(node) if isinstance(node, yaml.ScalarNode) else None
    ))
    template = yaml.load((ROOT / "template.yaml").read_text(), Loader=_CfnLoader)
    resources = template["Resources"]
    env = resources["ApiFunction"]["Properties"]["Environment"]["Variables"]
    logical_to_name = {
        logical: getattr(settings, var.lower())
        for var, logical in env.items()
        if var.endswith("_TABLE") and isinstance(logical, str)
    }
    client = boto3.client("dynamodb", region_name=settings.aws_region)
    for logical, res in resources.items():
        if res.get("Type") != "AWS::DynamoDB::Table":
            continue
        props = res["Properties"]
        kwargs = {
            "TableName": logical_to_name[logical],
            "AttributeDefinitions": props["AttributeDefinitions"],
            "KeySchema": props["KeySchema"],
            "BillingMode": "PAY_PER_REQUEST",
        }
        if props.get("GlobalSecondaryIndexes"):
            kwargs["GlobalSecondaryIndexes"] = props["GlobalSecondaryIndexes"]
        client.create_table(**kwargs)
    print(f"Created {len(logical_to_name)} in-memory tables")


_create_tables()

# ---- fake clock: shift "today" for streak testing ---------------------------------
from app.services import dev_service, puzzle_service, score_service, stats_service  # noqa: E402

_real_today_iso = puzzle_service.today_iso
_offset = {"days": 0}
# Optional control file: {"offset_days": N}. Re-read on every call so the fake date can
# be moved without an HTTP client (handy when only the emulator can reach the server).
_CONTROL_FILE = Path(os.environ.get("LOCAL_SERVER_CONTROL", ROOT / "scripts" / "local_server_control.json"))


def _fake_today_iso() -> str:
    try:
        _offset["days"] = int(json.loads(_CONTROL_FILE.read_text()).get("offset_days", _offset["days"]))
    except (OSError, ValueError):
        pass
    return (date.fromisoformat(_real_today_iso()) + timedelta(days=_offset["days"])).isoformat()


for mod in (puzzle_service, dev_service, score_service, stats_service):
    mod.today_iso = _fake_today_iso

# ---- no real emails or pushes ------------------------------------------------------
from app.services import password_reset_service, push_service, verification_service  # noqa: E402


def _print_email(to_address, subject, body):
    print(f"\n=== EMAIL to {to_address}: {subject}\n{body}\n===\n", flush=True)


verification_service.send_email = _print_email
password_reset_service.send_email = _print_email
push_service.send_push = lambda user_id, title, body, data=None: print(f"[push] {user_id}: {title} / {body}")

# ---- app + local-only routes -------------------------------------------------------
from fastapi import Body, HTTPException  # noqa: E402

from app.db import users_table  # noqa: E402
from app.main import app  # noqa: E402

for mod_name, mod in list(sys.modules.items()):
    if mod_name.startswith("app.") and getattr(mod, "send_push", None) is not None and mod is not push_service:
        mod.send_push = push_service.send_push


_applied_seed_ids: set = set()


@app.middleware("http")
async def _apply_control_file(request, call_next):
    """Control file can also carry {"streaks": [{"id": "...", "display_name": ..., "game": ...,
    ...fields}]}; each id is applied once, the same as POST /local/set-streak."""
    try:
        control = json.loads(_CONTROL_FILE.read_text())
    except (OSError, ValueError):
        control = {}
    for seed in control.get("streaks", []):
        if seed.get("id") in _applied_seed_ids:
            continue
        _applied_seed_ids.add(seed.get("id"))
        try:
            local_set_streak({k: v for k, v in seed.items() if k != "id"})
            print(f"[local] applied streak seed {seed.get('id')}", flush=True)
        except HTTPException:
            print(f"[local] streak seed {seed.get('id')}: user not found", flush=True)
    return await call_next(request)


@app.get("/local/state")
def local_state():
    return {"today": _fake_today_iso(), "offset_days": _offset["days"]}


@app.post("/local/advance-day")
def local_advance_day(days: int = 1):
    _fake_today_iso()
    _offset["days"] += days
    try:
        control = json.loads(_CONTROL_FILE.read_text())
    except (OSError, ValueError):
        control = {}
    control["offset_days"] = _offset["days"]
    _CONTROL_FILE.write_text(json.dumps(control))
    return local_state()


@app.get("/local/users")
def local_users():
    return users_table.scan().get("Items", [])


@app.post("/local/set-streak")
def local_set_streak(body: dict = Body(...)):
    name = body.pop("display_name").lower()
    game = body.pop("game")
    users = [u for u in users_table.scan()["Items"] if u.get("display_name_lower") == name]
    if not users:
        raise HTTPException(404, "no such user")
    user = users[0]
    streaks = user.get("streaks", {})
    streak = streaks.get(game, {"current": 0, "longest": 0, "last_played_date": None})
    streak.update(body)
    streak["longest"] = max(int(streak.get("longest", 0)), int(streak.get("current", 0)))
    streaks[game] = streak
    users_table.update_item(
        Key={"user_id": user["user_id"]},
        UpdateExpression="SET streaks = :s",
        ExpressionAttributeValues={":s": streaks},
    )
    return streak


if __name__ == "__main__":
    import argparse

    import uvicorn

    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8000)
    # 127.0.0.1 is enough for the emulator (10.0.2.2 maps to the host's loopback) and
    # avoids exposing the server on the network / a firewall prompt.
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()
    _CONTROL_FILE.write_text(json.dumps({"offset_days": 0}))
    print(f"Local API (in-memory, no AWS) on http://{args.host}:{args.port}  -- emulator: http://10.0.2.2:{args.port}/")
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
