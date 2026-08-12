#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import os as _os_enc, sys as _sys_enc
if _sys_enc.stdout and hasattr(_sys_enc.stdout,"reconfigure"):
    try: _sys_enc.stdout.reconfigure(encoding="utf-8",errors="replace")
    except: pass
if _sys_enc.stderr and hasattr(_sys_enc.stderr,"reconfigure"):
    try: _sys_enc.stderr.reconfigure(encoding="utf-8",errors="replace")
    except: pass

"""
AbudeemDEV — Discord Server Cloner
Flask backend bridge for the HTML UI
Abudeemdev.xyz
"""

import asyncio
import threading
import queue
import time
import json
import webbrowser
from typing import Dict, Optional

from flask import Flask, request, jsonify, send_file, Response
from flask_cors import CORS

# ── Import clone logic from cloner.py ─────────────────────────────────────────
import sys, os
sys.path.insert(0, os.path.dirname(__file__))

import base64
# aiohttp is heavy and only needed during cloning — import it lazily inside the clone thread

# ─────────────────────────────────────────────────────────────────────────────

app   = Flask(__name__)
# Restrict CORS to local origins only — the UI runs on 127.0.0.1.
# This blocks arbitrary websites from talking to the local backend.
CORS(app, origins=[
    r"http://127.0.0.1:*",
    r"http://localhost:*",
])

# ── Local config storage (token + history) ──────────────────────────────────
def _config_dir():
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    d = os.path.join(base, "Abudeem-discord-cloner")
    try: os.makedirs(d, exist_ok=True)
    except Exception: pass
    return d

_CONFIG_PATH  = os.path.join(_config_dir(), "config.json")

def _xor(s, key="Abudeemdev_secret_2024"):
    """Light obfuscation for the saved token (not real crypto, just not plaintext)."""
    out = []
    for i, ch in enumerate(s):
        out.append(chr(ord(ch) ^ ord(key[i % len(key)])))
    return "".join(out)

def load_config():
    try:
        with open(_CONFIG_PATH, encoding="utf-8") as f:
            cfg = json.load(f)
        if cfg.get("token"):
            cfg["token"] = _xor(base64.b64decode(cfg["token"]).decode("latin-1"))
        return cfg
    except Exception:
        return {"token": "", "history": [], "save_token": False}

def save_config(cfg):
    try:
        out = dict(cfg)
        if out.get("token"):
            out["token"] = base64.b64encode(_xor(out["token"]).encode("latin-1")).decode()
        with open(_CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(out, f)
    except Exception as e:
        print("config save error:", e)

# ── Active sessions ────────────────────────────────────────────────────────────
# session_id → { queue, stats, done, error }
sessions: Dict[str, dict] = {}

# ─── Discord API (async, inline) ───────────────────────────────────────────────

API_BASE = "https://discord.com/api/v10"

def clean_token(raw):
    """Normalize a pasted token — strip quotes, prefixes, dashes, and whitespace.
    Handles common copy-paste artifacts so login 'just works'."""
    if not raw:
        return ""
    t = str(raw).strip()
    # Remove wrapping quotes/backticks (possibly repeated)
    for _ in range(3):
        if len(t) >= 2 and t[0] in "\"'`" and t[-1] in "\"'`":
            t = t[1:-1].strip()
    # Strip common auth prefixes (case-insensitive)
    low = t.lower()
    for prefix in ("authorization:", "authorization ", "bearer ", "bot ", "token:", "token=", "token "):
        if low.startswith(prefix):
            t = t[len(prefix):].strip()
            low = t.lower()
    # Strip leading dashes/symbols some people paste before the token
    t = t.lstrip("-–—=:>→ \t").strip()
    # Remove surrounding quotes again after prefix removal
    for _ in range(2):
        if len(t) >= 2 and t[0] in "\"'`" and t[-1] in "\"'`":
            t = t[1:-1].strip()
    # Drop any leading quote/symbol left over, then take the first whitespace-delimited chunk
    t = t.strip("\"'`").strip()
    if t.split():
        t = t.split()[0]
    # Final cleanup of any stray quotes clinging to the token
    t = t.strip("\"'`").strip()
    return t


# ── Protected servers (cannot be cloned with this tool) ──────────────────────
BLACKLIST = {
    "1135392860347314177",   # AbudeemDEV owner's server
}
BLACKLIST_MSG = "This is a private server owned by the tool's developer (AbudeemDEV). It cannot be cloned."

async def api_req(session: "aiohttp.ClientSession", token: str,
                  method: str, path: str,
                  payload=None, form=None, retries=7, max_wait=30.0, on_wait=None):
    url = API_BASE + path
    headers = {
        "Authorization": token,
        "X-RateLimit-Precision": "millisecond",
    }
    if form is None:
        headers["Content-Type"] = "application/json"

    body = json.dumps(payload) if payload and not form else None

    for attempt in range(retries):
        try:
            async with session.request(
                method, url, headers=headers,
                data=form if form else body,
                timeout=aiohttp.ClientTimeout(total=25)
            ) as resp:

                if resp.status == 429:
                    try:
                        d = await resp.json()
                        wait = float(d.get("retry_after", 1.0)) + 0.3
                    except Exception:
                        wait = 2.0
                    # Cap the wait so the UI never appears frozen for minutes
                    wait = min(wait, max_wait)
                    if on_wait:
                        on_wait(wait)
                    await asyncio.sleep(wait)
                    continue

                if resp.status == 204:
                    return None
                if resp.status in (403, 404, 400):
                    return None
                if resp.status >= 500:
                    await asyncio.sleep(min(2 ** attempt, max_wait))
                    continue
                if resp.status >= 400:
                    return None

                return await resp.json()

        except asyncio.TimeoutError:
            await asyncio.sleep(min(1 + attempt, 5))
        except Exception:
            await asyncio.sleep(min(1 + attempt, 5))

    return None

async def fetch_asset(session: "aiohttp.ClientSession", url: str) -> Optional[bytes]:
    for _ in range(4):
        try:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=30)) as r:
                if r.status == 200:
                    return await r.read()
                if r.status == 404:
                    return None
        except Exception:
            await asyncio.sleep(1)
    return None

async def fetch_messages(session: "aiohttp.ClientSession", token: str,
                         channel_id: str, limit: int = 20) -> tuple:
    """
    Raw message fetch that bypasses the silent 403 return.
    Returns (messages_list, error_string_or_None).
    """
    url  = f"{API_BASE}/channels/{channel_id}/messages?limit={limit}"
    hdrs = {
        "Authorization":         token,
        "Content-Type":          "application/json",
        "X-RateLimit-Precision": "millisecond",
    }
    for attempt in range(5):
        try:
            async with session.get(url, headers=hdrs,
                                   timeout=aiohttp.ClientTimeout(total=30)) as resp:
                if resp.status == 200:
                    return await resp.json(), None
                if resp.status == 429:
                    d  = await resp.json()
                    ra = float(d.get("retry_after", 1.0))
                    await asyncio.sleep(ra + 0.2)
                    continue
                if resp.status == 403:
                    body = await resp.text()
                    return [], f"403 Forbidden — {body[:120]}"
                if resp.status == 404:
                    return [], "404 channel not found"
                if resp.status >= 500:
                    await asyncio.sleep(2 ** attempt)
                    continue
                body = await resp.text()
                return [], f"HTTP {resp.status} — {body[:120]}"
        except Exception as e:
            await asyncio.sleep(1 + attempt)
    return [], "Timeout / connection error"

# ─── Clone pipeline (async) ────────────────────────────────────────────────────

def push(q: queue.Queue, level: str, msg: str):
    q.put({"level": level, "msg": msg})

async def run_clone(token: str, src_id: str, dst_id: str,
                    options: dict, q: queue.Queue, sess_stats: dict):

    # Final safety layer — refuse protected servers
    if src_id in BLACKLIST or dst_id in BLACKLIST:
        q.put({"level": "error", "msg": BLACKLIST_MSG})
        q.put({"level": "done", "msg": "{}"})
        return

    connector = aiohttp.TCPConnector(limit=10)
    async with aiohttp.ClientSession(connector=connector) as session:

        async def req(method, path, payload=None, form=None):
            return await api_req(session, token, method, path, payload, form)

        async def req_rl(method, path, payload=None, on_wait=None):
            # Like req but notifies on rate-limit waits (used for emojis/stickers)
            return await api_req(session, token, method, path, payload, on_wait=on_wait)

        async def get(path):
            return await req("GET", path)

        stats = {"roles": 0, "categories": 0, "channels": 0,
                 "emojis": 0, "stickers": 0, "soundboard": 0, "bans": 0,
                 "messages": 0, "errors": 0, "skipped": 0}
        channel_map = {}  # populated in channels section

        # ── 1. Wipe ─────────────────────────────────────────────────────────
        if options.get("wipe"):
            push(q, "section", "Wiping Target Server")
            channels = await get(f"/guilds/{dst_id}/channels") or []
            for ch in channels:
                await req("DELETE", f"/channels/{ch['id']}")
                push(q, "ok", f"Deleted #{ch['name']}")
                await asyncio.sleep(0.4)

            roles = await get(f"/guilds/{dst_id}/roles") or []
            for role in roles:
                if role["name"] == "@everyone" or role.get("managed"):
                    continue
                if role.get("tags", {}).get("premium_subscriber") is not None:
                    continue
                await req("DELETE", f"/guilds/{dst_id}/roles/{role['id']}")
                push(q, "ok", f"Deleted role: {role['name']}")
                await asyncio.sleep(0.4)

            emojis = await get(f"/guilds/{dst_id}/emojis") or []
            for e in emojis:
                await req("DELETE", f"/guilds/{dst_id}/emojis/{e['id']}")
                push(q, "ok", f"Deleted emoji: {e['name']}")
                await asyncio.sleep(0.4)

            stickers = await get(f"/guilds/{dst_id}/stickers") or []
            for s in stickers:
                await req("DELETE", f"/guilds/{dst_id}/stickers/{s['id']}")
                push(q, "ok", f"Deleted sticker: {s['name']}")
                await asyncio.sleep(0.4)

            push(q, "progress", "12")

        # ── 2. Settings ─────────────────────────────────────────────────────
        if options.get("settings"):
            push(q, "section", "Server Settings")
            src = await get(f"/guilds/{src_id}")
            if src:
                update = {
                    "name": src["name"],
                    "description": src.get("description") or "",
                    "verification_level": src.get("verification_level", 0),
                    "default_message_notifications": src.get("default_message_notifications", 0),
                    "explicit_content_filter": src.get("explicit_content_filter", 0),
                }
                if src.get("icon"):
                    ext = "gif" if src["icon"].startswith("a_") else "png"
                    img = await fetch_asset(session, f"https://cdn.discordapp.com/icons/{src_id}/{src['icon']}.{ext}?size=1024")
                    if img:
                        update["icon"] = f"data:image/{ext};base64,{base64.b64encode(img).decode()}"
                        push(q, "ok", "Icon fetched")
                if src.get("banner"):
                    ext = "gif" if src["banner"].startswith("a_") else "png"
                    img = await fetch_asset(session, f"https://cdn.discordapp.com/banners/{src_id}/{src['banner']}.{ext}?size=1024")
                    if img:
                        update["banner"] = f"data:image/{ext};base64,{base64.b64encode(img).decode()}"
                        push(q, "ok", "Banner fetched")

                r = await req("PATCH", f"/guilds/{dst_id}", update)
                if r:
                    push(q, "ok", f"Settings applied → {src['name']}")
                else:
                    push(q, "warn", "Settings update may have failed")
                    stats["errors"] += 1

                # If the source is a Community server (has announcement/forum channels),
                # try to enable Community on the target so those channel types can be cloned.
                src_features = src.get("features", [])
                if "COMMUNITY" in src_features:
                    push(q, "info", "Source is a Community server — enabling Community on target...")
                    # Community requires verification level >= LOW and content filter = ALL
                    enable = {
                        "features": ["COMMUNITY"],
                        "verification_level": max(src.get("verification_level", 1), 1),
                        "explicit_content_filter": 2,
                        # rules + updates channels are required; use the first text channel we can find,
                        # Discord will accept these being set after channels are created, so we retry later
                    }
                    # We need at least a rules channel + public updates channel.
                    # Create two helper channels quickly if needed.
                    rules_ch = await req("POST", f"/guilds/{dst_id}/channels", {"name": "rules", "type": 0})
                    updates_ch = await req("POST", f"/guilds/{dst_id}/channels", {"name": "moderator-only", "type": 0})
                    if rules_ch and rules_ch.get("id") and updates_ch and updates_ch.get("id"):
                        enable["rules_channel_id"] = rules_ch["id"]
                        enable["public_updates_channel_id"] = updates_ch["id"]
                        cr = await req("PATCH", f"/guilds/{dst_id}", enable)
                        if cr and "COMMUNITY" in (cr.get("features") or []):
                            push(q, "ok", "Community enabled — announcement & forum channels will clone properly")
                        else:
                            push(q, "warn", "Could not enable Community — announcement channels will become text channels")
            push(q, "progress", "20")

        # ── 3. Roles ─────────────────────────────────────────────────────────
        role_map = {}
        if options.get("roles"):
            push(q, "section", "Roles")
            src_roles = await get(f"/guilds/{src_id}/roles") or []
            dst_roles = await get(f"/guilds/{dst_id}/roles") or []

            src_ev = next((r for r in src_roles if r["name"] == "@everyone"), None)
            dst_ev = next((r for r in dst_roles if r["name"] == "@everyone"), None)
            if src_ev and dst_ev:
                role_map[src_ev["id"]] = dst_ev["id"]
                await req("PATCH", f"/guilds/{dst_id}/roles/{dst_ev['id']}",
                          {"permissions": str(src_ev["permissions"])})

            # Sort highest position first — Discord stacks new roles at position 1
            # so creating top→bottom results in correct final order
            sortable = [r for r in src_roles
                        if r["name"] != "@everyone" and not r.get("managed")
                        and r.get("tags", {}).get("premium_subscriber") is None]
            sortable.sort(key=lambda r: r["position"], reverse=True)

            created = []  # list of (src_position, dst_role_id)
            for role in sortable:
                r = await req("POST", f"/guilds/{dst_id}/roles", {
                    "name":        role["name"],
                    "permissions": str(role["permissions"]),
                    "color":       role["color"],
                    "hoist":       role["hoist"],
                    "mentionable": role["mentionable"],
                })
                if r and r.get("id"):
                    role_map[role["id"]] = r["id"]
                    created.append((role["position"], r["id"]))
                    push(q, "ok", f"Role: {role['name']}")
                    stats["roles"] += 1
                else:
                    stats["errors"] += 1
                await asyncio.sleep(0.5)

            # Batch reorder — PATCH /guilds/{id}/roles with [{id, position}, ...]
            if created:
                # Assign positions: sort by original src position ascending,
                # give them positions 1..N to match the source hierarchy
                created.sort(key=lambda x: x[0])
                batch = [{"id": dst_rid, "position": idx + 1}
                         for idx, (_, dst_rid) in enumerate(created)]
                await req("PATCH", f"/guilds/{dst_id}/roles", batch)
                push(q, "info", f"Role positions reordered ({len(batch)} roles)")

            push(q, "progress", "40")

        # ── 4. Channels ───────────────────────────────────────────────────────
        if options.get("channels"):
            push(q, "section", "Channels & Categories")
            all_ch = await get(f"/guilds/{src_id}/channels") or []
            cat_map = {}

            cats = sorted([c for c in all_ch if c["type"] == 4], key=lambda c: c["position"])
            for cat in cats:
                ows = _build_ows(cat, role_map)
                data = {"name": cat["name"], "type": 4, "position": cat["position"]}
                if ows: data["permission_overwrites"] = ows
                r = await req("POST", f"/guilds/{dst_id}/channels", data)
                if r and r.get("id"):
                    cat_map[cat["id"]] = r["id"]
                    push(q, "ok", f"Category: {cat['name']}")
                    stats["categories"] += 1
                else:
                    stats["errors"] += 1
                await asyncio.sleep(0.5)

            SUPPORTED = {0, 2, 5, 13, 15}
            TYPE_LABEL = {0:"text", 2:"voice", 5:"announce", 13:"stage", 15:"forum"}
            channels = sorted([c for c in all_ch if c["type"] in SUPPORTED], key=lambda c: c["position"])
            channel_map = {}  # src_ch_id → dst_ch_id  (used later for messages)

            for ch in channels:
                ows = _build_ows(ch, role_map)
                data = {"name": ch["name"], "type": ch["type"], "position": ch["position"]}
                ct = ch["type"]
                if ct in (0, 5):
                    data["topic"] = ch.get("topic") or ""
                    data["nsfw"] = ch.get("nsfw", False)
                    data["rate_limit_per_user"] = ch.get("rate_limit_per_user", 0)
                elif ct in (2, 13):
                    data["bitrate"] = min(ch.get("bitrate", 64000), 96000)
                    data["user_limit"] = ch.get("user_limit", 0)
                elif ct == 15:
                    data["topic"] = ch.get("topic") or ""
                    data["nsfw"] = ch.get("nsfw", False)

                if ch.get("parent_id") and ch["parent_id"] in cat_map:
                    data["parent_id"] = cat_map[ch["parent_id"]]
                if ows: data["permission_overwrites"] = ows

                r = await req("POST", f"/guilds/{dst_id}/channels", data)

                # Community-only channel types (announcement=5, stage=13, forum=15) fail
                # if the target server doesn't have the Community feature enabled.
                # Fall back to a compatible type so the channel still gets created.
                if (not r or not r.get("id")) and ct in (5, 13, 15):
                    fallback_type = 2 if ct == 13 else 0   # stage→voice, announce/forum→text
                    data["type"] = fallback_type
                    if fallback_type == 0:
                        data["topic"] = ch.get("topic") or ""
                        data["nsfw"] = ch.get("nsfw", False)
                        data["rate_limit_per_user"] = ch.get("rate_limit_per_user", 0)
                    else:
                        data["bitrate"] = min(ch.get("bitrate", 64000), 96000)
                        data["user_limit"] = ch.get("user_limit", 0)
                    r = await req("POST", f"/guilds/{dst_id}/channels", data)
                    if r and r.get("id"):
                        push(q, "warn", f"{ch['name']}: created as {'text' if fallback_type==0 else 'voice'} (target needs Community for {TYPE_LABEL.get(ct)})")

                if r and r.get("id"):
                    channel_map[ch["id"]] = r["id"]
                    push(q, "ok", f"[{TYPE_LABEL.get(ct,'ch')}] {ch['name']}")
                    stats["channels"] += 1
                else:
                    push(q, "skip", f"Channel skipped: {ch['name']}")
                    stats["skipped"] += 1
                await asyncio.sleep(0.5)

            push(q, "progress", "62")

        # ── 5. Emojis are cloned LAST (see below) — heavy rate limits ─────────

        # ── 6. Stickers ───────────────────────────────────────────────────────
        if options.get("stickers"):
            push(q, "section", "Stickers")
            src_stickers = await get(f"/guilds/{src_id}/stickers") or []

            # Sticker cap by boost tier: 0→5, 1→15, 2→30, 3→60
            dst_g = await get(f"/guilds/{dst_id}") or {}
            s_tier = dst_g.get("premium_tier", 0)
            s_cap = {0: 5, 1: 15, 2: 30, 3: 60}.get(s_tier, 5)
            existing_st = await get(f"/guilds/{dst_id}/stickers") or []
            free_st = max(s_cap - len(existing_st), 0)

            if src_stickers:
                push(q, "info", f"Target sticker limit: {s_cap} (tier {s_tier}). Free slots: {free_st}")
            uploaded_st = 0
            for s in src_stickers:
                if uploaded_st >= free_st:
                    push(q, "warn", f"Sticker slots full ({s_cap}/{s_cap}) — skipping rest")
                    stats["skipped"] += 1
                    continue
                img = await fetch_asset(session, f"https://cdn.discordapp.com/stickers/{s['id']}.png")
                if not img:
                    push(q, "skip", f"Skip sticker: {s['name']}")
                    stats["skipped"] += 1
                    continue
                form = aiohttp.FormData()
                form.add_field("name", s["name"])
                form.add_field("description", s.get("description", s["name"]))
                form.add_field("tags", s.get("tags", "sticker"))
                form.add_field("file", img, filename="sticker.png", content_type="image/png")
                r = await api_req(session, token, "POST", f"/guilds/{dst_id}/stickers", form=form, retries=2, max_wait=8.0)
                if r and r.get("id"):
                    push(q, "ok", f"Sticker: {s['name']}")
                    stats["stickers"] += 1
                    uploaded_st += 1
                else:
                    push(q, "skip", f"Sticker skipped: {s['name']}")
                    stats["skipped"] += 1
                await asyncio.sleep(0.8)
            push(q, "progress", "88")

        # ── 6b. Soundboard ────────────────────────────────────────────────────
        if options.get("soundboard"):
            push(q, "section", "Soundboard")
            sb = await get(f"/guilds/{src_id}/soundboard-sounds")
            sounds = sb.get("items", []) if isinstance(sb, dict) else (sb or [])
            if not sounds:
                push(q, "info", "No soundboard sounds to clone")
            for snd in sounds:
                snd_id = snd.get("sound_id") or snd.get("id")
                name   = snd.get("name", "sound")
                # Fetch the sound file (mp3/ogg)
                audio = await fetch_asset(session, f"https://cdn.discordapp.com/soundboard-sounds/{snd_id}")
                if not audio:
                    push(q, "skip", f"Skip sound: {name}")
                    stats["skipped"] += 1
                    continue
                # Detect mime: Discord soundboard sounds are mp3 or ogg
                mime = "audio/mpeg"
                b64audio = base64.b64encode(audio).decode()
                payload = {
                    "name":  name,
                    "sound": f"data:{mime};base64,{b64audio}",
                }
                if snd.get("volume") is not None:
                    payload["volume"] = snd["volume"]
                if snd.get("emoji_name"):
                    payload["emoji_name"] = snd["emoji_name"]
                r = await req_rl("POST", f"/guilds/{dst_id}/soundboard-sounds", payload)
                if r and (r.get("sound_id") or r.get("id")):
                    push(q, "ok", f"Sound: {name}")
                    stats["soundboard"] += 1
                else:
                    push(q, "skip", f"Sound failed: {name}")
                    stats["skipped"] += 1
                await asyncio.sleep(0.6)
            push(q, "progress", "90")

        # ── 7. Bans ───────────────────────────────────────────────────────────
        if options.get("bans"):
            push(q, "section", "Bans")
            bans = await get(f"/guilds/{src_id}/bans?limit=1000") or []
            for ban in (bans if isinstance(bans, list) else []):
                user = ban.get("user")
                if not user: continue
                await req("PUT", f"/guilds/{dst_id}/bans/{user['id']}", {"delete_message_days": 0})
                push(q, "ok", f"Banned: {user.get('username', user['id'])}")
                stats["bans"] += 1
                await asyncio.sleep(0.4)

        # ── 8. Messages (last N per text channel via webhook) ────────────────
        if options.get("messages"):
            push(q, "section", "Messages")
            # User-selected count (20-80), default 20
            try:
                msg_count = int(options.get("msgCount", 20))
            except (ValueError, TypeError):
                msg_count = 20
            msg_count = max(20, min(msg_count, 80))
            push(q, "info", f"Copying up to {msg_count} messages per channel")

            # Build src channel list — only text/announcement (type 0 or 5)
            # We need ALL channels including ones not in channel_map if cloned separately
            if not channel_map:
                # channels section was skipped — build map from dst channels by name
                src_all  = await get(f"/guilds/{src_id}/channels") or []
                dst_all  = await get(f"/guilds/{dst_id}/channels") or []
                dst_by_name = {c["name"].lower(): c["id"] for c in dst_all}
                channel_map = {}
                for c in src_all:
                    if c["type"] in (0, 5):
                        match = dst_by_name.get(c["name"].lower())
                        if match:
                            channel_map[c["id"]] = match

            text_channels = []
            src_all_ch = await get(f"/guilds/{src_id}/channels") or []
            for c in src_all_ch:
                if c["type"] in (0, 5) and c["id"] in channel_map:
                    text_channels.append(c)

            push(q, "info", f"Cloning messages for {len(text_channels)} text channels")

            for src_ch in text_channels:
                src_ch_id = src_ch["id"]
                dst_ch_id = channel_map[src_ch_id]

                # 1. Fetch last 20 messages using raw fetch (bypasses silent 403)
                msgs_raw, err = await fetch_messages(session, token, src_ch_id, msg_count)
                if err:
                    if "403" in err:
                        push(q, "skip", f"#{src_ch['name']} — no read access (needs View Channel + Read History)")
                    else:
                        push(q, "skip", f"#{src_ch['name']} — {err}")
                    stats["skipped"] += 1
                    continue
                if not msgs_raw:
                    push(q, "skip", f"#{src_ch['name']} — empty channel")
                    stats["skipped"] += 1
                    continue

                # Reverse so oldest is first
                msgs_raw.reverse()

                # 2. Create webhook on dst channel
                wh = await req("POST", f"/channels/{dst_ch_id}/webhooks", {
                    "name": "Abudeem Cloner"
                })
                if not wh or not wh.get("id"):
                    push(q, "error", f"#{src_ch['name']} — webhook creation failed")
                    stats["errors"] += 1
                    continue

                wh_id    = wh["id"]
                wh_token = wh["token"]

                # 3. Send each message via webhook impersonating the original author
                sent = 0
                for msg in msgs_raw:
                    author   = msg.get("author", {})
                    content  = msg.get("content", "")
                    embeds   = msg.get("embeds", [])
                    attachments = msg.get("attachments", [])

                    # Skip system messages and empty messages with no embeds/attachments
                    if msg.get("type", 0) not in (0, 19, 20):
                        continue
                    if not content and not embeds and not attachments:
                        continue

                    # Build avatar url
                    avatar_url = None
                    if author.get("avatar"):
                        avatar_url = f"https://cdn.discordapp.com/avatars/{author['id']}/{author['avatar']}.png?size=128"
                    else:
                        # Default Discord avatar based on discriminator
                        disc = int(author.get("discriminator") or "0") % 5
                        avatar_url = f"https://cdn.discordapp.com/embed/avatars/{disc}.png"

                    username = author.get("global_name") or author.get("username", "Unknown")

                    # Build payload
                    wh_payload: dict = {
                        "username":   username[:80],
                        "avatar_url": avatar_url,
                    }

                    # Append attachment URLs to content since we can't re-upload via webhook
                    extra = ""
                    if attachments:
                        urls = [a["url"] for a in attachments if a.get("url")]
                        if urls:
                            extra = "\n" + "\n".join(urls)

                    full_content = (content + extra).strip()
                    if full_content:
                        wh_payload["content"] = full_content[:2000]

                    # Forward embeds (max 10)
                    if embeds:
                        # Strip proxy/CDN fields Discord rejects
                        clean_embeds = []
                        for emb in embeds[:10]:
                            ce = {k: v for k, v in emb.items()
                                  if k not in ("id", "flags", "reference_id")}
                            # Clean image/thumbnail proxy_url
                            for field in ("image", "thumbnail", "video", "footer"):
                                if field in ce and isinstance(ce[field], dict):
                                    ce[field] = {k2: v2 for k2, v2 in ce[field].items()
                                                 if k2 not in ("proxy_url", "proxy_icon_url", "width", "height")}
                            clean_embeds.append(ce)
                        if clean_embeds:
                            wh_payload["embeds"] = clean_embeds

                    # Skip if nothing to send
                    if not wh_payload.get("content") and not wh_payload.get("embeds"):
                        continue

                    # POST to webhook — use aiohttp directly (no auth header needed)
                    try:
                        async with session.post(
                            f"https://discord.com/api/v10/webhooks/{wh_id}/{wh_token}",
                            json=wh_payload
                        ) as wr:
                            if wr.status == 429:
                                d = await wr.json()
                                await asyncio.sleep(float(d.get("retry_after", 1.0)) + 0.1)
                                # retry once
                                async with session.post(
                                    f"https://discord.com/api/v10/webhooks/{wh_id}/{wh_token}",
                                    json=wh_payload
                                ) as wr2:
                                    if wr2.status in (200, 204):
                                        sent += 1
                                        stats["messages"] += 1
                            elif wr.status in (200, 204):
                                sent += 1
                                stats["messages"] += 1
                    except Exception:
                        pass

                    await asyncio.sleep(0.6)  # webhook rate limit: ~30/min per channel

                # 4. Delete the webhook after use
                await req("DELETE", f"/webhooks/{wh_id}/{wh_token}")

                push(q, "ok", f"#{src_ch['name']} — {sent} messages copied")
                await asyncio.sleep(0.5)

            # ── 8b. Forum posts (threads) ─────────────────────────────────────
            # Forums store content as threads (posts), each with a starter message.
            forum_channels = [c for c in src_all_ch if c["type"] == 15 and c["id"] in channel_map]
            if forum_channels:
                push(q, "section", "Forum Posts")
                forum_all = bool(options.get("forumAll", False))
                try:
                    forum_limit = int(options.get("forumCount", 5))
                except (ValueError, TypeError):
                    forum_limit = 5
                forum_limit = max(5, min(forum_limit, 25))
                if forum_all:
                    push(q, "info", "Copying ALL forum posts (this may take a while)")
                else:
                    push(q, "info", f"Copying up to {forum_limit} posts per forum")

                # Fetch active threads ONCE for the whole guild (not per-forum)
                all_active = []
                active_resp = await get(f"/guilds/{src_id}/threads/active")
                if active_resp and isinstance(active_resp, dict):
                    all_active = active_resp.get("threads", [])

                for fch in forum_channels:
                    src_fid = fch["id"]
                    dst_fid = channel_map[src_fid]
                    dst_ch_info = await get(f"/channels/{dst_fid}")
                    if not dst_ch_info or dst_ch_info.get("type") != 15:
                        push(q, "skip", f"forum/{fch['name']} — target isn't a forum")
                        stats["skipped"] += 1
                        continue

                    # Threads for this forum: active (filtered) + archived
                    threads = [t for t in all_active if t.get("parent_id") == src_fid]
                    archived = await get(f"/channels/{src_fid}/threads/archived/public?limit=50")
                    if archived and isinstance(archived, dict):
                        threads += archived.get("threads", [])

                    if not threads:
                        push(q, "info", f"forum/{fch['name']} — no posts found")
                        continue

                    posts_to_clone = threads if forum_all else threads[:forum_limit]

                    # Create ONE webhook for this whole forum (reused for all posts)
                    fwh = await req("POST", f"/channels/{dst_fid}/webhooks", {"name": "Abudeem Cloner"})
                    fwh_ok = bool(fwh and fwh.get("id"))

                    made = 0
                    for th in posts_to_clone:
                        try:
                            starter, _err = await fetch_messages(session, token, th["id"], 1)
                            first_content = starter[-1].get("content", "") if starter else ""
                            payload = {
                                "name": th.get("name", "post")[:100],
                                "message": {"content": (first_content or th.get("name", "post"))[:2000]}
                            }
                            r = await req("POST", f"/channels/{dst_fid}/threads", payload)
                            if not (r and r.get("id")):
                                push(q, "skip", f"post skipped: {th.get('name','post')[:30]}")
                                continue
                            made += 1
                            stats["messages"] += 1

                            # Copy replies into the new thread using the shared webhook
                            if fwh_ok:
                                replies, _e = await fetch_messages(session, token, th["id"], 10)
                                if replies:
                                    replies.reverse()
                                    for rm in replies[1:]:
                                        c = rm.get("content", "")
                                        if not c:
                                            continue
                                        au = rm.get("author", {})
                                        un = au.get("global_name") or au.get("username", "User")
                                        av = (f"https://cdn.discordapp.com/avatars/{au['id']}/{au['avatar']}.png?size=128"
                                              if au.get("avatar") else None)
                                        try:
                                            async with session.post(
                                                f"https://discord.com/api/v10/webhooks/{fwh['id']}/{fwh['token']}?thread_id={r['id']}",
                                                json={"username": un[:80], "avatar_url": av, "content": c[:2000]},
                                                timeout=aiohttp.ClientTimeout(total=15)
                                            ) as wr:
                                                if wr.status == 429:
                                                    try:
                                                        d = await wr.json()
                                                        await asyncio.sleep(min(float(d.get("retry_after", 1.0)) + 0.2, 10))
                                                    except Exception:
                                                        await asyncio.sleep(2)
                                        except (asyncio.TimeoutError, Exception):
                                            pass
                                        await asyncio.sleep(0.6)
                        except Exception as e:
                            push(q, "skip", f"post error: {str(e)[:40]}")
                            continue
                        await asyncio.sleep(0.7)

                    # Delete the shared webhook after the forum is done
                    if fwh_ok:
                        try:
                            await req("DELETE", f"/webhooks/{fwh['id']}/{fwh['token']}")
                        except Exception:
                            pass

                    push(q, "ok", f"forum/{fch['name']} — {made} posts copied")
                    await asyncio.sleep(0.5)

            push(q, "progress", "92")

        # ── LAST: Emojis (smart limit handling) ───────────────────────────────
        if options.get("emojis"):
            push(q, "section", "Emojis")
            src_emojis = await get(f"/guilds/{src_id}/emojis") or []

            # Separate static vs animated (Discord counts them separately)
            static_src   = [e for e in src_emojis if not e.get("animated")]
            animated_src = [e for e in src_emojis if e.get("animated")]
            total_em = len(src_emojis)

            # Determine target's emoji capacity from its boost tier
            dst_guild = await get(f"/guilds/{dst_id}") or {}
            tier = dst_guild.get("premium_tier", 0)
            # Per-type slots by boost tier (static = animated = same number)
            slots_by_tier = {0: 50, 1: 100, 2: 150, 3: 250}
            cap = slots_by_tier.get(tier, 50)

            # Count emojis already on target
            existing = await get(f"/guilds/{dst_id}/emojis") or []
            cur_static   = len([e for e in existing if not e.get("animated")])
            cur_animated = len([e for e in existing if e.get("animated")])

            free_static   = max(cap - cur_static, 0)
            free_animated = max(cap - cur_animated, 0)

            if total_em == 0:
                push(q, "info", "No emojis to clone")
            else:
                boost_txt = f"Boost Tier {tier}" if tier else "no boost"
                push(q, "info", f"Target limit: {cap} static + {cap} animated ({boost_txt}). Free: {free_static} static, {free_animated} animated")
                if len(static_src) > free_static or len(animated_src) > free_animated:
                    push(q, "warn", f"Source has {len(static_src)} static / {len(animated_src)} animated — some won't fit and will be skipped")

            done_em = 0
            uploaded_static = 0
            uploaded_animated = 0
            static_full = False
            animated_full = False

            for emoji in src_emojis:
                done_em += 1
                is_anim = emoji.get("animated")

                # Skip if that type's slots are already full — no point hammering the API
                if is_anim and (animated_full or uploaded_animated >= free_animated):
                    if not animated_full:
                        animated_full = True
                        push(q, "warn", f"Animated emoji slots full ({cap}/{cap}) — skipping remaining animated")
                    stats["skipped"] += 1
                    continue
                if not is_anim and (static_full or uploaded_static >= free_static):
                    if not static_full:
                        static_full = True
                        push(q, "warn", f"Static emoji slots full ({cap}/{cap}) — skipping remaining static")
                    stats["skipped"] += 1
                    continue

                ext = "gif" if is_anim else "png"
                img = await fetch_asset(session, f"https://cdn.discordapp.com/emojis/{emoji['id']}.{ext}?size=96")
                if not img:
                    push(q, "skip", f"Skip emoji: {emoji['name']}")
                    stats["skipped"] += 1
                    continue

                # Only retry rate limits a couple times; if it's the hard cap, give up fast
                r = await api_req(session, token, "POST", f"/guilds/{dst_id}/emojis",
                                  payload={
                                      "name": emoji["name"],
                                      "image": f"data:image/{ext};base64,{base64.b64encode(img).decode()}"
                                  },
                                  retries=2, max_wait=8.0)

                if r and r.get("id"):
                    push(q, "ok", f":{emoji['name']}: ({done_em}/{total_em})")
                    stats["emojis"] += 1
                    if is_anim: uploaded_animated += 1
                    else:       uploaded_static += 1
                elif r is None:
                    # Could be the 30/min limit OR the hard cap. Probe by checking current count.
                    check = await get(f"/guilds/{dst_id}/emojis") or []
                    now_static   = len([e for e in check if not e.get("animated")])
                    now_animated = len([e for e in check if e.get("animated")])
                    if now_static >= cap and now_animated >= cap:
                        push(q, "warn", "Target emoji limit reached — stopping emoji clone")
                        # mark rest as skipped
                        stats["skipped"] += (total_em - done_em)
                        break
                    # otherwise it's the temporary 30/min limit — brief wait then continue
                    push(q, "warn", f"Emoji rate limit (30/min) — pausing 12s ({done_em}/{total_em})")
                    await asyncio.sleep(12)
                    # retry once
                    r2 = await api_req(session, token, "POST", f"/guilds/{dst_id}/emojis",
                                       payload={
                                           "name": emoji["name"],
                                           "image": f"data:image/{ext};base64,{base64.b64encode(img).decode()}"
                                       }, retries=1, max_wait=8.0)
                    if r2 and r2.get("id"):
                        push(q, "ok", f":{emoji['name']}: ({done_em}/{total_em})")
                        stats["emojis"] += 1
                        if is_anim: uploaded_animated += 1
                        else:       uploaded_static += 1
                    else:
                        push(q, "skip", f"Emoji skipped: {emoji['name']}")
                        stats["skipped"] += 1
                else:
                    push(q, "skip", f"Emoji error: {emoji['name']}")
                    stats["skipped"] += 1

                pct = 92 + int((done_em / max(total_em, 1)) * 7)
                push(q, "progress", str(min(pct, 99)))
                await asyncio.sleep(0.3)

            if stats["emojis"] > 0:
                push(q, "info", f"Emojis done: {stats['emojis']} uploaded")

        # ── Done ──────────────────────────────────────────────────────────────
        push(q, "progress", "100")
        sess_stats.update(stats)
        push(q, "done", json.dumps(stats))


def _build_ows(channel: dict, role_map: dict) -> list:
    result = []
    for ow in channel.get("permission_overwrites", []):
        if int(ow["type"]) != 0:
            continue
        dst_id = role_map.get(ow["id"])
        if not dst_id:
            continue
        result.append({
            "id": str(dst_id), "type": 0,
            "allow": str(ow.get("allow", 0)),
            "deny":  str(ow.get("deny",  0)),
        })
    return result


def run_async_clone(token, src_id, dst_id, options, q, sess_stats):
    """Run the async clone pipeline in a dedicated thread."""
    # Lazy import — keeps Flask startup fast
    global aiohttp
    import aiohttp
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        loop.run_until_complete(run_clone(token, src_id, dst_id, options, q, sess_stats))
    except Exception as e:
        q.put({"level": "error", "msg": f"Fatal: {str(e)}"})
        q.put({"level": "done",  "msg": "{}"})
    finally:
        loop.close()


# ─── Flask Routes ──────────────────────────────────────────────────────────────

# Base directory — works for both dev and packaged
_BASE_DIR = os.path.dirname(os.path.abspath(__file__))

def _find_html():
    """Find the HTML file across dev and packaged-exe layouts."""
    candidates = [
        os.path.join(_BASE_DIR, "cx3_discord_cloner.html"),
        # Packaged: server.py in resources/, html may be in app.asar.unpacked or app/
        os.path.join(_BASE_DIR, "app", "cx3_discord_cloner.html"),
        os.path.join(os.path.dirname(_BASE_DIR), "cx3_discord_cloner.html"),
        os.path.join(_BASE_DIR, "..", "app.asar.unpacked", "cx3_discord_cloner.html"),
        os.path.join(_BASE_DIR, "..", "app", "cx3_discord_cloner.html"),
    ]
    for p in candidates:
        ap = os.path.abspath(p)
        if os.path.exists(ap):
            return ap
    return None

_HTML_CACHE = None

def _find_tutorials_dir():
    """Locate the tutorials folder across dev and packaged layouts."""
    candidates = [
        os.path.join(_BASE_DIR, "tutorials"),
        os.path.join(_BASE_DIR, "app", "tutorials"),
        os.path.join(os.path.dirname(_BASE_DIR), "tutorials"),
        os.path.join(_BASE_DIR, "..", "tutorials"),
    ]
    for p in candidates:
        ap = os.path.abspath(p)
        if os.path.isdir(ap):
            return ap
    return None

@app.route("/tutorials/<path:filename>")
def serve_tutorial(filename):
    # Only allow simple video filenames (no path traversal)
    if "/" in filename or "\\" in filename or ".." in filename:
        return "", 404
    tdir = _find_tutorials_dir()
    if not tdir:
        return "", 404
    fp = os.path.join(tdir, filename)
    if not os.path.exists(fp):
        return "", 404
    return send_file(fp)

@app.route("/")
def index():
    global _HTML_CACHE
    if _HTML_CACHE is not None:
        return _HTML_CACHE, 200, {"Content-Type": "text/html; charset=utf-8"}
    html_path = _find_html()
    if not html_path:
        searched = "\n".join([
            os.path.join(_BASE_DIR, "cx3_discord_cloner.html"),
            os.path.join(_BASE_DIR, "app", "cx3_discord_cloner.html"),
        ])
        return f"<h2>HTML not found</h2><pre>Searched:\n{searched}\n\nFiles in {_BASE_DIR}:\n{os.listdir(_BASE_DIR)}</pre>", 404
    with open(html_path, "rb") as f:
        _HTML_CACHE = f.read()
    return _HTML_CACHE, 200, {"Content-Type": "text/html; charset=utf-8"}


@app.route("/api/login", methods=["POST"])
def api_login():
    token = clean_token(request.json.get("token", ""))
    if not token:
        return jsonify({"ok": False, "error": "No token"}), 400

    import urllib.request
    import urllib.error

    def discord_get(path):
        req = urllib.request.Request(
            f"{API_BASE}{path}",
            headers={"Authorization": token, "User-Agent": "Mozilla/5.0"}
        )
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read().decode())

    try:
        me = discord_get("/users/@me")
    except urllib.error.HTTPError as e:
        if e.code == 401:
            return jsonify({"ok": False, "error": "Invalid token"}), 401
        return jsonify({"ok": False, "error": f"Discord error {e.code}"}), 401
    except Exception as e:
        return jsonify({"ok": False, "error": f"Connection failed: {str(e)}"}), 500

    try:
        guilds = discord_get("/users/@me/guilds")
    except Exception:
        guilds = []

    def guild_perms(g):
        # Discord permissions bitfield. Administrator = 0x8, Manage Guild = 0x20
        try:
            perms = int(g.get("permissions", 0))
        except (ValueError, TypeError):
            perms = 0
        is_owner = g.get("owner", False)
        is_admin = bool(perms & 0x8)            # Administrator
        can_manage = bool(perms & 0x20)         # Manage Guild
        return {
            "owner":     is_owner,
            "admin":     is_admin or is_owner,
            "canManage": is_owner or is_admin or can_manage,
        }

    # Build full avatar URL
    if me.get("avatar"):
        avatar_url = f"https://cdn.discordapp.com/avatars/{me['id']}/{me['avatar']}.png?size=128"
    else:
        # Default avatar
        try:
            idx = (int(me["id"]) >> 22) % 6 if me.get("discriminator", "0") == "0" else int(me.get("discriminator", "0")) % 5
        except (ValueError, TypeError):
            idx = 0
        avatar_url = f"https://cdn.discordapp.com/embed/avatars/{idx}.png"

    return jsonify({
        "ok": True,
        "blacklist": list(BLACKLIST),
        "user": {
            "id":            me["id"],
            "username":      me.get("global_name") or me["username"],
            "handle":        me["username"],
            "discriminator": me.get("discriminator", "0"),
            "avatar":        me.get("avatar"),
            "avatar_url":    avatar_url,
        },
        "guilds": [{
            "id":   g["id"],
            "name": g["name"],
            "icon": g.get("icon"),
            "blacklisted": g["id"] in BLACKLIST,
            **guild_perms(g)
        } for g in guilds]
    })


@app.route("/api/clone/start", methods=["POST"])
def clone_start():
    data    = request.json or {}
    token   = clean_token(data.get("token", ""))
    src_id  = str(data.get("src_id", ""))
    dst_id  = str(data.get("dst_id", ""))
    options = data.get("options", {})

    if not token or not src_id or not dst_id:
        return jsonify({"ok": False, "error": "Missing fields"}), 400

    # Validate IDs are Discord snowflakes (17-20 digit numbers) — prevents
    # injection of arbitrary strings into API paths.
    if not (src_id.isdigit() and dst_id.isdigit() and 17 <= len(src_id) <= 20 and 17 <= len(dst_id) <= 20):
        return jsonify({"ok": False, "error": "Invalid server ID"}), 400
    if src_id == dst_id:
        return jsonify({"ok": False, "error": "Source and target must differ"}), 400

    # Block protected servers
    if src_id in BLACKLIST or dst_id in BLACKLIST:
        return jsonify({"ok": False, "error": BLACKLIST_MSG, "blacklisted": True}), 403

    import uuid
    session_id = "Abudeem_" + uuid.uuid4().hex[:10]

    q          = queue.Queue()
    sess_stats = {}
    sessions[session_id] = {"queue": q, "stats": sess_stats, "done": False}

    t = threading.Thread(
        target=run_async_clone,
        args=(token, src_id, dst_id, options, q, sess_stats),
        daemon=True
    )
    t.start()

    return jsonify({"ok": True, "session_id": session_id})


@app.route("/api/clone/stream/<session_id>")
def clone_stream(session_id):
    """SSE endpoint — streams log events to the browser."""
    sess = sessions.get(session_id)
    if not sess:
        return jsonify({"error": "Session not found"}), 404

    q = sess["queue"]

    def generate():
        yield "retry: 1000\n\n"
        while True:
            try:
                item = q.get(timeout=30)
                yield f"data: {json.dumps(item)}\n\n"
                if item.get("level") == "done":
                    sessions.pop(session_id, None)
                    break
            except queue.Empty:
                yield ": keepalive\n\n"

    return Response(
        generate(),
        mimetype="text/event-stream",
        headers={
            "Cache-Control":    "no-cache",
            "X-Accel-Buffering":"no",
            "Connection":       "keep-alive",
        }
    )


@app.route("/api/config", methods=["GET"])
def get_config():
    cfg = load_config()
    return jsonify({
        "save_token": cfg.get("save_token", False),
        "token":      cfg.get("token", "") if cfg.get("save_token") else "",
        "history":    cfg.get("history", [])[:20],
    })

@app.route("/api/config/token", methods=["POST"])
def set_token():
    data = request.json or {}
    cfg = load_config()
    cfg["save_token"] = bool(data.get("save", False))
    cfg["token"] = clean_token(data.get("token", "")) if cfg["save_token"] else ""
    save_config(cfg)
    return jsonify({"ok": True})

@app.route("/api/history", methods=["POST"])
def add_history():
    data = request.json or {}
    cfg = load_config()
    hist = cfg.get("history", [])
    hist.insert(0, {
        "src_name": data.get("src_name", ""),
        "dst_name": data.get("dst_name", ""),
        "src_id":   data.get("src_id", ""),
        "dst_id":   data.get("dst_id", ""),
        "src_icon": data.get("src_icon"),
        "dst_icon": data.get("dst_icon"),
        "stats":    data.get("stats", {}),
        "duration": data.get("duration", ""),
        "time":     time.strftime("%Y-%m-%d %H:%M"),
    })
    cfg["history"] = hist[:20]
    save_config(cfg)
    return jsonify({"ok": True, "history": cfg["history"]})

@app.route("/api/history/clear", methods=["POST"])
def clear_history():
    cfg = load_config()
    cfg["history"] = []
    save_config(cfg)
    return jsonify({"ok": True})


@app.route("/api/ping")
def ping():
    return jsonify({"ok": True, "version": "2.0", "brand": "AbudeemDEV"})


# ─── Launch ────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import os as _os, sys as _sys

    # Bind address. Default 127.0.0.1 (safe, behind nginx).
    # For direct public exposure without a reverse proxy, set Abudeem_HOST=0.0.0.0
    HOST       = _os.environ.get("Abudeem_HOST", "127.0.0.1")
    PORT       = int(_os.environ.get("Abudeem_PORT", 7821))
    NO_BROWSER = _os.environ.get("Abudeem_NO_BROWSER", "0") == "1"

    print("AbudeemDEV | Discord Server Cloner v2.0 | Abudeemdev.xyz")
    print(f"Server: http://{HOST}:{PORT}")

    if not NO_BROWSER:
        def _open():
            import time, webbrowser
            time.sleep(1.2)
            webbrowser.open(f"http://127.0.0.1:{PORT}")
        import threading
        threading.Thread(target=_open, daemon=True).start()

    app.run(host=HOST, port=PORT, debug=False, threaded=True, use_reloader=False)
