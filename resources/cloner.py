#!/usr/bin/env python3
"""
Discord Server Cloner — Professional Edition
CX3DEV · cx3dev.xyz
Supports: Roles, Channels, Categories, Permissions, Emojis, Stickers, Bans, Messages
"""

import asyncio
import aiohttp
import base64
import json
import sys
import time
from typing import Dict, Optional, List, Tuple
from dataclasses import dataclass, field

# ─── Rich UI ──────────────────────────────────────────────────────────────────
try:
    from rich.console import Console
    from rich.panel import Panel
    from rich.table import Table
    from rich.prompt import Prompt, Confirm
    from rich.rule import Rule
    RICH = True
except ImportError:
    RICH = False

console = Console() if RICH else None

def log(msg: str, level: str = "info"):
    if RICH:
        colors = {"info":"cyan","ok":"green","warn":"yellow","error":"red","skip":"dim"}
        icons  = {"info":"●","ok":"✓","warn":"⚠","error":"✗","skip":"○"}
        console.print(f"  [{colors.get(level,'white')}]{icons.get(level,'·')}[/{colors.get(level,'white')}] {msg}")
    else:
        icons = {"info":"[*]","ok":"[+]","warn":"[!]","error":"[-]","skip":"[~]"}
        print(f"  {icons.get(level,'[?]')} {msg}")

def banner():
    if RICH:
        console.print(Panel.fit(
            "[bold cyan]CX3DEV[/bold cyan] [bold blue]Discord Server Cloner[/bold blue]  [dim]Professional Edition[/dim]\n"
            "[dim]Roles · Channels · Permissions · Emojis · Stickers · Bans · Messages[/dim]\n"
            "[dim]cx3dev.xyz[/dim]",
            border_style="blue"
        ))
    else:
        print("=" * 52)
        print("   CX3DEV · Discord Server Cloner — Pro Edition")
        print("   cx3dev.xyz")
        print("=" * 52)

# ─── Stats ────────────────────────────────────────────────────────────────────
@dataclass
class CloneStats:
    roles: int = 0
    categories: int = 0
    channels: int = 0
    emojis: int = 0
    stickers: int = 0
    bans: int = 0
    messages: int = 0
    errors: int = 0
    skipped: int = 0

    def summary(self):
        if RICH:
            t = Table(show_header=True, header_style="bold cyan", border_style="dim")
            t.add_column("Component", style="bold")
            t.add_column("Count", justify="right", style="green")
            for name, val in [
                ("Roles",      self.roles),
                ("Categories", self.categories),
                ("Channels",   self.channels),
                ("Emojis",     self.emojis),
                ("Stickers",   self.stickers),
                ("Bans",       self.bans),
                ("Messages",   self.messages),
            ]:
                t.add_row(name, str(val))
            if self.errors:  t.add_row("[red]Errors[/red]",  f"[red]{self.errors}[/red]")
            if self.skipped: t.add_row("[dim]Skipped[/dim]", f"[dim]{self.skipped}[/dim]")
            console.print(t)
        else:
            for k, v in vars(self).items():
                print(f"  {k.capitalize()}: {v}")

# ─── Discord API ──────────────────────────────────────────────────────────────
class RateLimiter:
    def __init__(self):
        self._buckets: Dict[str, float] = {}

    def get_wait(self, route: str) -> float:
        return max(0.0, self._buckets.get(route, 0) - time.monotonic())

    def set_reset(self, route: str, retry_after: float):
        self._buckets[route] = time.monotonic() + retry_after


class DiscordAPI:
    BASE = "https://discord.com/api/v10"

    def __init__(self, token: str):
        self.token = token
        self._session: Optional[aiohttp.ClientSession] = None
        self._sem = asyncio.Semaphore(5)
        self._rl  = RateLimiter()

    @property
    def _headers(self):
        return {
            "Authorization": self.token,
            "Content-Type": "application/json",
            "X-RateLimit-Precision": "millisecond",
        }

    async def __aenter__(self):
        self._session = aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=20))
        return self

    async def __aexit__(self, *_):
        if self._session:
            await self._session.close()

    async def _request(self, method, path, payload=None, form=None, retries=7):
        url   = f"{self.BASE}{path}"
        route = f"{method}:{path.split('?')[0]}"

        wait = self._rl.get_wait(route)
        if wait > 0:
            await asyncio.sleep(wait)

        body = json.dumps(self._encode(payload)) if payload and not form else None
        hdrs = self._headers if not form else {"Authorization": self.token}

        for attempt in range(retries):
            async with self._sem:
                try:
                    async with self._session.request(
                        method, url, headers=hdrs, data=form or body
                    ) as resp:
                        if resp.status == 429:
                            d  = await resp.json()
                            ra = float(d.get("retry_after", 1.0))
                            log(f"Rate limited — retry in {ra:.2f}s", "warn")
                            self._rl.set_reset(route, ra + 0.25)
                            await asyncio.sleep(ra + 0.25)
                            continue
                        if resp.status == 204: return None
                        if resp.status == 403: log(f"Forbidden: {path}", "error"); return None
                        if resp.status == 404: log(f"Not found: {path}", "skip");  return None
                        if resp.status == 400:
                            log(f"Bad request {path}: {(await resp.text())[:150]}", "error")
                            return None
                        if resp.status >= 500:
                            await asyncio.sleep(2 ** attempt); continue
                        if resp.status >= 400: return None
                        return await resp.json()
                except aiohttp.ClientConnectorError as e:
                    log(f"Connection error: {e}", "warn")
                    await asyncio.sleep(2 ** attempt)
                except asyncio.TimeoutError:
                    await asyncio.sleep(1 + attempt)

        log(f"All {retries} retries failed: {method} {path}", "error")
        return None

    def _encode(self, data: dict) -> dict:
        out = {}
        for k, v in data.items():
            if isinstance(v, bytes):
                out[k] = f"data:image/png;base64,{base64.b64encode(v).decode()}"
            elif k == "permission_overwrites" and isinstance(v, list):
                out[k] = [{**ow, "allow": str(ow.get("allow", 0)),
                           "deny": str(ow.get("deny", 0))} for ow in v]
            else:
                out[k] = v
        return out

    # ── Wrappers ───────────────────────────────────────────────────────────
    async def get(self, p):           return await self._request("GET",    p)
    async def post(self, p, d=None):  return await self._request("POST",   p, payload=d)
    async def patch(self, p, d=None): return await self._request("PATCH",  p, payload=d)
    async def put(self, p, d=None):   return await self._request("PUT",    p, payload=d)
    async def delete(self, p):        await  self._request("DELETE", p)

    # ── Guild ──────────────────────────────────────────────────────────────
    async def get_me(self):               return await self.get("/users/@me")
    async def get_guilds(self):           return await self.get("/users/@me/guilds") or []
    async def get_guild(self, g):         return await self.get(f"/guilds/{g}")
    async def get_channels(self, g):      return await self.get(f"/guilds/{g}/channels") or []
    async def get_roles(self, g):         return await self.get(f"/guilds/{g}/roles") or []
    async def get_emojis(self, g):        return await self.get(f"/guilds/{g}/emojis") or []
    async def get_stickers(self, g):      return await self.get(f"/guilds/{g}/stickers") or []
    async def get_bans(self, g):          return await self.get(f"/guilds/{g}/bans?limit=1000") or []

    async def get_messages(self, channel_id: str, lim: int = 20) -> tuple:
        """
        Returns (messages_list, error_reason).
        Uses raw request to distinguish 403/empty from actual no-messages.
        Bypasses semaphore for direct user-token access to private channels.
        """
        url = f"{self.BASE}/channels/{channel_id}/messages?limit={lim}"
        hdrs = {
            "Authorization":          self.token,
            "Content-Type":           "application/json",
            "X-RateLimit-Precision":  "millisecond",
        }
        for attempt in range(5):
            try:
                async with self._session.get(url, headers=hdrs,
                                             timeout=aiohttp.ClientTimeout(total=30)) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        return data, None
                    if resp.status == 429:
                        d  = await resp.json()
                        ra = float(d.get("retry_after", 1.0))
                        await asyncio.sleep(ra + 0.2)
                        continue
                    if resp.status == 403:
                        body = await resp.text()
                        return [], f"403 Forbidden — {body[:120]}"
                    if resp.status == 404:
                        return [], "404 Not Found"
                    if resp.status >= 500:
                        await asyncio.sleep(2 ** attempt)
                        continue
                    body = await resp.text()
                    return [], f"HTTP {resp.status} — {body[:120]}"
            except Exception as e:
                await asyncio.sleep(1 + attempt)
        return [], "Timeout / connection error"
    async def modify_guild(self, g, d):   return await self.patch(f"/guilds/{g}", d)
    async def create_channel(self, g, d): return await self.post(f"/guilds/{g}/channels", d)
    async def create_role(self, g, d):    return await self.post(f"/guilds/{g}/roles", d)
    async def reorder_roles(self, g, d):  return await self.patch(f"/guilds/{g}/roles", d)
    async def create_emoji(self, g, d):   return await self.post(f"/guilds/{g}/emojis", d)
    async def create_webhook(self, c, d): return await self.post(f"/channels/{c}/webhooks", d)
    async def delete_channel(self, c):    await self.delete(f"/channels/{c}")
    async def delete_role(self, g, r):    await self.delete(f"/guilds/{g}/roles/{r}")
    async def delete_emoji(self, g, e):   await self.delete(f"/guilds/{g}/emojis/{e}")
    async def delete_sticker(self, g, s): await self.delete(f"/guilds/{g}/stickers/{s}")
    async def delete_webhook(self, wid, tok): await self._request("DELETE", f"/webhooks/{wid}/{tok}")
    async def ban_user(self, g, u):       await self.put(f"/guilds/{g}/bans/{u}", {"delete_message_days": 0})

    async def create_sticker(self, g, meta, image):
        form = aiohttp.FormData()
        form.add_field("name",        meta["name"])
        form.add_field("description", meta.get("description", meta["name"]))
        form.add_field("tags",        meta.get("tags", "sticker"))
        form.add_field("file", image, filename="sticker.png", content_type="image/png")
        return await self._request("POST", f"/guilds/{g}/stickers", form=form)

    async def fetch_asset(self, url) -> Optional[bytes]:
        for attempt in range(4):
            try:
                async with self._session.get(url, timeout=aiohttp.ClientTimeout(total=30)) as r:
                    if r.status == 200: return await r.read()
                    if r.status == 404: return None
                    await asyncio.sleep(1 + attempt)
            except Exception:
                await asyncio.sleep(1 + attempt)
        return None

    async def send_webhook(self, wh_id: str, wh_token: str, payload: dict) -> bool:
        """Send a message via webhook with rate-limit retry."""
        url = f"{self.BASE}/webhooks/{wh_id}/{wh_token}"
        for attempt in range(4):
            try:
                async with self._session.post(url, json=payload) as r:
                    if r.status == 429:
                        d  = await r.json()
                        ra = float(d.get("retry_after", 1.0))
                        await asyncio.sleep(ra + 0.1)
                        continue
                    return r.status in (200, 204)
            except Exception:
                await asyncio.sleep(1 + attempt)
        return False

# ─── Clone Logic ──────────────────────────────────────────────────────────────

async def wipe_guild(api: DiscordAPI, gid: int, stats: CloneStats):
    if RICH: console.print(Rule("[yellow]Wiping target server[/yellow]"))
    else:    print("\n[*] Wiping target server...")

    for ch in await api.get_channels(gid):
        try:
            await api.delete_channel(int(ch["id"]))
            log(f"Deleted #{ch['name']}", "ok")
            await asyncio.sleep(0.4)
        except Exception as e:
            log(f"Delete channel failed: {e}", "error")

    for role in await api.get_roles(gid):
        if role["name"] == "@everyone" or role.get("managed"): continue
        if role.get("tags", {}).get("premium_subscriber") is not None: continue
        try:
            await api.delete_role(gid, int(role["id"]))
            log(f"Deleted role: {role['name']}", "ok")
            await asyncio.sleep(0.4)
        except Exception as e:
            log(f"Delete role failed: {e}", "error")

    for emoji in await api.get_emojis(gid):
        try:
            await api.delete_emoji(gid, int(emoji["id"]))
            log(f"Deleted emoji: {emoji['name']}", "ok")
            await asyncio.sleep(0.4)
        except Exception: pass

    for s in await api.get_stickers(gid):
        try:
            await api.delete_sticker(gid, int(s["id"]))
            log(f"Deleted sticker: {s['name']}", "ok")
            await asyncio.sleep(0.4)
        except Exception: pass


async def clone_settings(api: DiscordAPI, src_id: int, dst_id: int, stats: CloneStats):
    if RICH: console.print(Rule("[cyan]Server Settings[/cyan]"))
    src = await api.get_guild(src_id)
    if not src:
        log("Could not fetch source guild", "error"); stats.errors += 1; return

    update = {
        "name":                          src["name"],
        "description":                   src.get("description") or "",
        "verification_level":            src.get("verification_level", 0),
        "default_message_notifications": src.get("default_message_notifications", 0),
        "explicit_content_filter":       src.get("explicit_content_filter", 0),
    }
    if src.get("icon"):
        ext  = "gif" if src["icon"].startswith("a_") else "png"
        data = await api.fetch_asset(f"https://cdn.discordapp.com/icons/{src_id}/{src['icon']}.{ext}?size=1024")
        if data: update["icon"] = data; log("Icon fetched", "ok")
    if src.get("banner"):
        ext  = "gif" if src["banner"].startswith("a_") else "png"
        data = await api.fetch_asset(f"https://cdn.discordapp.com/banners/{src_id}/{src['banner']}.{ext}?size=1024")
        if data: update["banner"] = data; log("Banner fetched", "ok")

    r = await api.modify_guild(dst_id, update)
    if r:   log(f"Settings applied → {src['name']}", "ok")
    else:   log("Settings update may have failed", "warn"); stats.errors += 1


async def clone_roles(api: DiscordAPI, src_id: int, dst_id: int,
                      stats: CloneStats) -> Dict[int, int]:
    if RICH: console.print(Rule("[cyan]Roles[/cyan]"))

    src_roles = await api.get_roles(src_id)
    dst_roles = await api.get_roles(dst_id)
    role_map: Dict[int, int] = {}

    src_ev = next((r for r in src_roles if r["name"] == "@everyone"), None)
    dst_ev = next((r for r in dst_roles if r["name"] == "@everyone"), None)
    if src_ev and dst_ev:
        role_map[int(src_ev["id"])] = int(dst_ev["id"])
        await api.patch(f"/guilds/{dst_id}/roles/{dst_ev['id']}",
                        {"permissions": str(src_ev["permissions"])})

    sortable = [r for r in src_roles
                if r["name"] != "@everyone" and not r.get("managed")
                and r.get("tags", {}).get("premium_subscriber") is None]

    # Create highest-position first so Discord stacking gives correct result
    sortable.sort(key=lambda r: r["position"], reverse=True)

    created: List[Tuple[int, int]] = []
    for role in sortable:
        try:
            new_role = await api.create_role(dst_id, {
                "name":        role["name"],
                "permissions": str(role["permissions"]),
                "color":       role["color"],
                "hoist":       role["hoist"],
                "mentionable": role["mentionable"],
            })
            if new_role:
                role_map[int(role["id"])] = int(new_role["id"])
                created.append((role["position"], int(new_role["id"])))
                log(f"Role {role['name']}  pos={role['position']}", "ok")
                stats.roles += 1
            else:
                stats.errors += 1
            await asyncio.sleep(0.5)
        except Exception as e:
            log(f"Role {role['name']}: {e}", "error"); stats.errors += 1

    # Batch reorder
    if created:
        created.sort(key=lambda x: x[0])
        batch = [{"id": str(rid), "position": idx + 1}
                 for idx, (_, rid) in enumerate(created)]
        await api.reorder_roles(dst_id, batch)
        log(f"Role positions reordered ({len(batch)} roles)", "ok")

    return role_map


def _build_overwrites(channel: dict, role_map: Dict[int, int]) -> List[dict]:
    result = []
    for ow in channel.get("permission_overwrites", []):
        if int(ow["type"]) != 0: continue
        dst_id = role_map.get(int(ow["id"]))
        if dst_id is None: continue
        result.append({"id": str(dst_id), "type": 0,
                       "allow": str(int(ow.get("allow", 0))),
                       "deny":  str(int(ow.get("deny",  0)))})
    return result


async def clone_channels(api: DiscordAPI, src_id: int, dst_id: int,
                         role_map: Dict[int, int],
                         stats: CloneStats) -> Dict[str, str]:
    """Returns src_ch_id → dst_ch_id mapping (text/announce only)."""
    if RICH: console.print(Rule("[cyan]Channels & Categories[/cyan]"))

    all_channels = await api.get_channels(src_id)
    category_map: Dict[str, str] = {}
    channel_map:  Dict[str, str] = {}

    # Pass 1: categories
    for cat in sorted([c for c in all_channels if c["type"] == 4], key=lambda c: c["position"]):
        try:
            ows  = _build_overwrites(cat, role_map)
            data = {"name": cat["name"], "type": 4, "position": cat["position"]}
            if ows: data["permission_overwrites"] = ows
            new_cat = await api.create_channel(dst_id, data)
            if new_cat:
                category_map[cat["id"]] = new_cat["id"]
                log(f"Category {cat['name']}  ({len(ows)} overwrites)", "ok")
                stats.categories += 1
            else:
                stats.errors += 1
            await asyncio.sleep(0.5)
        except Exception as e:
            log(f"Category {cat['name']}: {e}", "error"); stats.errors += 1

    # Pass 2: channels
    SUPPORTED  = {0, 2, 5, 13, 15}
    TYPE_LABEL = {0: "text", 2: "voice", 5: "announce", 13: "stage", 15: "forum"}
    for ch in sorted([c for c in all_channels if c["type"] in SUPPORTED],
                     key=lambda c: c["position"]):
        try:
            ows  = _build_overwrites(ch, role_map)
            data = {"name": ch["name"], "type": ch["type"], "position": ch["position"]}
            ct   = ch["type"]
            if ct in (0, 5):
                data["topic"]               = ch.get("topic") or ""
                data["nsfw"]                = ch.get("nsfw", False)
                data["rate_limit_per_user"] = ch.get("rate_limit_per_user", 0)
            elif ct in (2, 13):
                data["bitrate"]    = min(ch.get("bitrate", 64000), 96000)
                data["user_limit"] = ch.get("user_limit", 0)
            elif ct == 15:
                data["topic"] = ch.get("topic") or ""
                data["nsfw"]  = ch.get("nsfw", False)

            if ch.get("parent_id") and ch["parent_id"] in category_map:
                data["parent_id"] = category_map[ch["parent_id"]]
            if ows:
                data["permission_overwrites"] = ows

            result = await api.create_channel(dst_id, data)
            if result:
                if ct in (0, 5):  # only text/announce can have messages
                    channel_map[ch["id"]] = result["id"]
                log(f"[{TYPE_LABEL.get(ct, str(ct))}] {ch['name']}  ({len(ows)} overwrites)", "ok")
                stats.channels += 1
            else:
                stats.errors += 1
            await asyncio.sleep(0.5)
        except Exception as e:
            log(f"Channel {ch.get('name', '?')}: {e}", "error"); stats.errors += 1

    return channel_map


async def clone_messages(api: DiscordAPI, src_id: int, dst_id: int,
                         channel_map: Dict[str, str], stats: CloneStats,
                         limit: int = 20):
    """
    Copy the last `limit` messages from every text channel.
    Uses a webhook per channel to impersonate original authors.
    Works on private/hidden channels (user token has full access).
    """
    if RICH: console.print(Rule("[cyan]Messages[/cyan]"))

    if not channel_map:
        # Build fallback map by matching channel names
        src_chs = await api.get_channels(src_id)
        dst_chs = await api.get_channels(dst_id)
        dst_by_name = {c["name"].lower(): c["id"]
                       for c in dst_chs if c["type"] in (0, 5)}
        channel_map = {}
        for c in src_chs:
            if c["type"] in (0, 5):
                match = dst_by_name.get(c["name"].lower())
                if match:
                    channel_map[c["id"]] = match

    text_src_channels = []
    for c in await api.get_channels(src_id):
        if c["type"] in (0, 5) and c["id"] in channel_map:
            text_src_channels.append(c)

    log(f"Processing {len(text_src_channels)} text channels", "info")

    for src_ch in text_src_channels:
        src_ch_id = src_ch["id"]
        dst_ch_id = channel_map[src_ch_id]

        # ── Fetch messages ────────────────────────────────────────────────
        msgs, err = await api.get_messages(src_ch_id, limit)
        if err:
            log(f"#{src_ch['name']} — {err}", "error")
            stats.errors += 1
            continue
        if not msgs:
            log(f"#{src_ch['name']} — empty channel", "skip")
            stats.skipped += 1
            continue

        msgs.reverse()  # oldest → newest

        # ── Create webhook ────────────────────────────────────────────────
        wh = await api.create_webhook(dst_ch_id, {"name": "CX3 Cloner"})
        if not wh or not wh.get("id"):
            log(f"#{src_ch['name']} — webhook creation failed", "error")
            stats.errors += 1
            continue

        wh_id    = wh["id"]
        wh_token = wh["token"]
        sent     = 0

        # ── Send each message ─────────────────────────────────────────────
        for msg in msgs:
            # Skip system/join/boost messages
            if msg.get("type", 0) not in (0, 19, 20):
                continue

            author      = msg.get("author", {})
            content     = msg.get("content", "")
            embeds      = msg.get("embeds", [])
            attachments = msg.get("attachments", [])

            # Skip blank
            if not content and not embeds and not attachments:
                continue

            # Avatar URL
            if author.get("avatar"):
                avatar_url = (f"https://cdn.discordapp.com/avatars/"
                              f"{author['id']}/{author['avatar']}.png?size=128")
            else:
                disc       = int(author.get("discriminator") or "0") % 5
                avatar_url = f"https://cdn.discordapp.com/embed/avatars/{disc}.png"

            username = (author.get("global_name") or
                        author.get("username") or "Unknown")[:80]

            # Attachment URLs appended to content (can't re-upload via webhook)
            att_links = "\n".join(a["url"] for a in attachments if a.get("url"))
            full_content = "\n".join(filter(None, [content, att_links])).strip()

            payload: dict = {
                "username":   username,
                "avatar_url": avatar_url,
            }
            if full_content:
                payload["content"] = full_content[:2000]

            # Clean and forward embeds (max 10)
            if embeds:
                STRIP = {"id", "flags", "reference_id",
                         "proxy_url", "proxy_icon_url", "width", "height"}
                clean_embeds = []
                for emb in embeds[:10]:
                    ce = {}
                    for k, v in emb.items():
                        if k in STRIP: continue
                        if isinstance(v, dict):
                            ce[k] = {k2: v2 for k2, v2 in v.items() if k2 not in STRIP}
                        else:
                            ce[k] = v
                    clean_embeds.append(ce)
                if clean_embeds:
                    payload["embeds"] = clean_embeds

            if not payload.get("content") and not payload.get("embeds"):
                continue

            ok = await api.send_webhook(wh_id, wh_token, payload)
            if ok:
                sent += 1
                stats.messages += 1

            await asyncio.sleep(0.65)  # ~30 msg/min webhook limit

        # ── Delete webhook ────────────────────────────────────────────────
        await api.delete_webhook(wh_id, wh_token)
        log(f"#{src_ch['name']} — {sent}/{len(msgs)} messages copied", "ok")
        await asyncio.sleep(0.5)


async def clone_emojis(api: DiscordAPI, src_id: int, dst_id: int, stats: CloneStats):
    if RICH: console.print(Rule("[cyan]Emojis[/cyan]"))
    for emoji in await api.get_emojis(src_id):
        try:
            ext   = "gif" if emoji.get("animated") else "png"
            image = await api.fetch_asset(
                f"https://cdn.discordapp.com/emojis/{emoji['id']}.{ext}?size=96")
            if not image:
                log(f"Skip emoji: {emoji['name']}", "skip"); stats.skipped += 1; continue
            result = await api.create_emoji(dst_id, {
                "name":  emoji["name"],
                "image": f"data:image/{ext};base64,{base64.b64encode(image).decode()}",
            })
            if result: log(f"Emoji :{emoji['name']}:", "ok"); stats.emojis += 1
            else:       stats.errors += 1
            await asyncio.sleep(0.6)
        except Exception as e:
            log(f"Emoji {emoji['name']}: {e}", "error"); stats.errors += 1


async def clone_stickers(api: DiscordAPI, src_id: int, dst_id: int, stats: CloneStats):
    if RICH: console.print(Rule("[cyan]Stickers[/cyan]"))
    for s in await api.get_stickers(src_id):
        try:
            image = await api.fetch_asset(
                f"https://cdn.discordapp.com/stickers/{s['id']}.png")
            if not image:
                log(f"Skip sticker: {s['name']}", "skip"); stats.skipped += 1; continue
            result = await api.create_sticker(dst_id, {
                "name": s["name"], "description": s.get("description", ""),
                "tags": s.get("tags", "sticker"),
            }, image)
            if result: log(f"Sticker {s['name']}", "ok"); stats.stickers += 1
            else:       stats.errors += 1
            await asyncio.sleep(0.8)
        except Exception as e:
            log(f"Sticker {s['name']}: {e}", "error"); stats.errors += 1


async def clone_bans(api: DiscordAPI, src_id: int, dst_id: int, stats: CloneStats):
    if RICH: console.print(Rule("[cyan]Bans[/cyan]"))
    bans = await api.get_bans(src_id)
    if not isinstance(bans, list):
        log("Could not fetch bans (missing permission?)", "warn"); return
    for ban in bans:
        user = ban.get("user")
        if not user: continue
        try:
            await api.ban_user(dst_id, int(user["id"]))
            log(f"Banned {user.get('username', user['id'])}", "ok")
            stats.bans += 1
            await asyncio.sleep(0.4)
        except Exception as e:
            log(f"Ban {user.get('username', '?')}: {e}", "error"); stats.errors += 1

# ─── Prompt Helpers ───────────────────────────────────────────────────────────

def prompt(msg, password=False):
    if RICH: return Prompt.ask(msg, password=password)
    if password:
        import getpass; return getpass.getpass(msg + ": ")
    return input(msg + ": ").strip()

def confirm(msg):
    if RICH: return Confirm.ask(msg)
    return input(msg + " (y/n): ").strip().lower() == "y"

def pick_guild(guilds, label):
    if RICH:
        t = Table(show_header=True, header_style="bold", border_style="dim")
        t.add_column("#", style="dim", width=4)
        t.add_column("Name", style="bold")
        t.add_column("ID", style="cyan")
        for i, g in enumerate(guilds, 1):
            t.add_row(str(i), g["name"], g["id"])
        console.print(t)
        choice = Prompt.ask(f"[bold]{label}[/bold] (number or ID)")
    else:
        for i, g in enumerate(guilds, 1):
            print(f"  {i}. {g['name']}  ({g['id']})")
        choice = input(f"{label} (number or ID): ").strip()

    if choice.isdigit():
        idx = int(choice)
        if 1 <= idx <= len(guilds):
            return int(guilds[idx - 1]["id"])
        return int(choice)
    try:    return int(choice)
    except ValueError: return None

# ─── Main ─────────────────────────────────────────────────────────────────────

async def main():
    banner()
    token = prompt("[bold]User token[/bold]" if RICH else "User token", password=True)
    if not token: log("No token provided.", "error"); return

    async with DiscordAPI(token) as api:
        me = await api.get_me()
        if not me: log("Login failed — invalid token.", "error"); return

        tag = f"{me['username']}#{me.get('discriminator', '0')}"

        # Detect bot token — bot tokens can't read private channels without being in server
        is_bot = me.get("bot", False)
        if is_bot:
            log("WARNING: Bot token detected — private/hidden channels may return 403.", "warn")
            log("Use a User token for full access to all channels.", "warn")
        else:
            log(f"Logged in as [bold]{tag}[/bold]  (ID: {me['id']})" if RICH
                else f"Logged in: {tag}", "ok")

        guilds = await api.get_guilds()
        if not guilds: log("No servers found.", "error"); return

        if RICH: console.print(f"\n[bold]Your servers ({len(guilds)}):[/bold]")
        else:    print(f"\nYour servers ({len(guilds)}):")

        src_id = pick_guild(guilds, "Source server")
        if not src_id: log("Invalid selection.", "error"); return

        dst_id = pick_guild(guilds, "Target server (will be WIPED)")
        if not dst_id: log("Invalid selection.", "error"); return

        if src_id == dst_id:
            log("Source and target cannot be the same.", "error"); return

        # ── Options ────────────────────────────────────────────────────────
        if RICH:
            console.print(Panel(
                f"[bold red]WARNING:[/bold red] ALL content in the target will be "
                f"[bold red]permanently deleted[/bold red].\n\n"
                f"  Source : [cyan]{src_id}[/cyan]\n"
                f"  Target : [red]{dst_id}[/red]",
                border_style="red"
            ))
        else:
            print(f"\n  WARNING: Target {dst_id} will be wiped from {src_id}.")

        if not confirm("Proceed?"): log("Aborted.", "skip"); return

        copy_messages = confirm("Copy last 20 messages per channel?")

        # ── Pipeline ───────────────────────────────────────────────────────
        stats   = CloneStats()
        t_start = time.monotonic()

        await wipe_guild(api, dst_id, stats)
        await clone_settings(api, src_id, dst_id, stats)
        role_map    = await clone_roles(api, src_id, dst_id, stats)
        channel_map = await clone_channels(api, src_id, dst_id, role_map, stats)
        await clone_emojis(api, src_id, dst_id, stats)
        await clone_stickers(api, src_id, dst_id, stats)
        await clone_bans(api, src_id, dst_id, stats)

        if copy_messages:
            await clone_messages(api, src_id, dst_id, channel_map, stats)

        elapsed = time.monotonic() - t_start
        if RICH:
            console.print(Rule("[green]Done[/green]"))
            console.print(f"[dim]Completed in {elapsed:.1f}s[/dim]\n")
        else:
            print(f"\n[✓] Done in {elapsed:.1f}s")

        stats.summary()


if __name__ == "__main__":
    asyncio.run(main())
