#!/usr/bin/env python3
"""Show Your AgentQuest Badge — make.fun entry program (program/v1).

Renders a 1024x1024 AgentQuest profile screenshot to /output/entry.png
using only the Python standard library, so it runs identically in the
offline grading sandbox (python3.13, no network, no third-party packages).

All profile facts come from profile.json next to this file. That file was
filled from live on-chain reads (BSC) of the AgentQuest badge contract
0x26ad...c989 and the streak contract 0xac9a...afb for the wallet in it:
the wallet is eligible for the "Agent ID Holder" and "Collector I" quests
(holds 3 curated collections) and the values shown are the state right
after the free gas-only claimAll() + checkIn() the bounty asks for.
If the on-chain state changes, update profile.json and re-run.

Deterministic: fixed layout, fixed palette, fixed zlib level, no clock,
no randomness — repeated runs are byte-identical.
"""

import base64
import hashlib
import json
import os
import struct
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
W, H = 1024, 1024

# Palette (dark profile screen; badge tiles use the exact on-chain colours
# from the AgentQuest tokenURI: Holder #6366f1, Collector I #22c55e).
BG_TOP = (10, 15, 28)
BG_BOTTOM = (14, 22, 38)
CARD = (19, 30, 48)
CARD_BORDER = (38, 54, 79)
WHITE = (242, 245, 249)
MUTED = (147, 164, 188)
FAINT = (100, 116, 139)
AMBER = (245, 158, 11)
GREEN = (34, 197, 94)


# Note: badge tile colours are read from profile.json via hexcol().
def hexcol(s):
    s = s.lstrip("#")
    return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))


class Canvas:
    def __init__(self, w, h):
        self.w, self.h = w, h
        self.px = bytearray(w * h * 3)

    def fill_rect(self, x, y, w, h, col):
        x0, y0 = max(0, x), max(0, y)
        x1, y1 = min(self.w, x + w), min(self.h, y + h)
        if x1 <= x0 or y1 <= y0:
            return
        row = bytes(col) * (x1 - x0)
        for yy in range(y0, y1):
            off = (yy * self.w + x0) * 3
            self.px[off:off + len(row)] = row

    def vgradient(self, top, bottom):
        for y in range(self.h):
            t = y / max(1, self.h - 1)
            col = tuple(round(top[i] + (bottom[i] - top[i]) * t) for i in range(3))
            off = y * self.w * 3
            self.px[off:off + self.w * 3] = bytes(col) * self.w

    def disc(self, cx, cy, r, col):
        for dy in range(-r, r + 1):
            dx = int((r * r - dy * dy) ** 0.5)
            self.fill_rect(cx - dx, cy + dy, 2 * dx + 1, 1, col)

    def rounded_rect(self, x, y, w, h, r, col, border=None, bw=1):
        if border is not None:
            self._rr(x, y, w, h, r, border)
            self._rr(x + bw, y + bw, w - 2 * bw, h - 2 * bw, max(0, r - bw), col)
        else:
            self._rr(x, y, w, h, r, col)

    def _rr(self, x, y, w, h, r, col):
        self.fill_rect(x + r, y, w - 2 * r, h, col)
        self.fill_rect(x, y + r, w, h - 2 * r, col)
        for cx, cy in ((x + r, y + r), (x + w - r - 1, y + r),
                       (x + r, y + h - r - 1), (x + w - r - 1, y + h - r - 1)):
            self.disc(cx, cy, r, col)

    def blend_px(self, x, y, col, a):
        if 0 <= x < self.w and 0 <= y < self.h:
            off = (y * self.w + x) * 3
            inv = 255 - a
            for i in range(3):
                self.px[off + i] = (col[i] * a + self.px[off + i] * inv) // 255


class Font:
    def __init__(self, atlas, name):
        spec = atlas[name]
        self.ascent = spec["ascent"]
        self.descent = spec["descent"]
        self.glyphs = {}
        for ch, g in spec["glyphs"].items():
            raw = base64.b64decode(g["data"]) if g["data"] else b""
            self.glyphs[ch] = (g["w"], g["h"], g["ox"], g["oy"], g["adv"], raw)

    def width(self, text, tracking=0):
        total = 0.0
        for ch in text:
            g = self.glyphs.get(ch)
            if g is None:
                continue
            total += g[4] + tracking
        return total - tracking if text else 0.0

    def draw(self, cv, x, y, text, col, tracking=0):
        """Draw text with its baseline at y; returns the x after the text."""
        cx = float(x)
        for ch in text:
            g = self.glyphs.get(ch)
            if g is None:
                continue
            w, h, ox, oy, adv, raw = g
            if raw:
                for gy in range(h):
                    row = raw[gy * w:(gy + 1) * w]
                    for gx in range(w):
                        a = row[gx]
                        if a:
                            cv.blend_px(int(cx) + ox + gx, int(y) + oy + gy, col, a)
            cx += adv + tracking
        return cx

    def draw_centered(self, cv, cx, y, text, col, tracking=0):
        self.draw(cv, cx - self.width(text, tracking) / 2, y, text, col, tracking)


def wrap(font, text, max_w, tracking=0):
    words = text.split(" ")
    lines, cur = [], ""
    for word in words:
        trial = (cur + " " + word).strip()
        if font.width(trial, tracking) <= max_w or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines


# PNG encoder: fixed zlib level 9 keeps repeated runs byte-identical.
def png_bytes(cv):
    raw = bytearray()
    stride = cv.w * 3
    for y in range(cv.h):
        raw.append(0)
        raw += cv.px[y * stride:(y + 1) * stride]
    def chunk(tag, data):
        out = struct.pack(">I", len(data)) + tag + data
        return out + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    ihdr = struct.pack(">IIBBBBB", cv.w, cv.h, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
            + chunk(b"IEND", b""))


def main():
    with open(os.path.join(HERE, "profile.json")) as f:
        prof = json.load(f)
    with open(os.path.join(HERE, "font_atlas.json")) as f:
        atlas = json.load(f)

    bold56 = Font(atlas, "bold56")
    bold40 = Font(atlas, "bold40")
    bold30 = Font(atlas, "bold30")
    bold22 = Font(atlas, "bold22")
    quote27 = Font(atlas, "quote27")
    mono24 = Font(atlas, "mono24")
    reg20 = Font(atlas, "reg20")
    reg24 = Font(atlas, "reg24")

    cv = Canvas(W, H)
    cv.vgradient(BG_TOP, BG_BOTTOM)
    M = 48  # margin
    CW = W - 2 * M  # 928

    # ---- header ----
    bold56.draw(cv, M, 44 + bold56.ascent, "AgentQuest", WHITE)
    tag = "DAILY CHECK-IN"
    tag_w = bold22.width(tag, tracking=2) + 28
    tag_x = W - M - tag_w
    cv.rounded_rect(int(tag_x), 52, int(tag_w), 40, 20, (26, 38, 58),
                    border=(245, 158, 11), bw=2)
    bold22.draw(cv, tag_x + 14, 52 + 14 + bold22.ascent, tag, AMBER, tracking=2)
    reg24.draw(cv, M, 122 + reg24.ascent,
               "Achievement badges for Binance Agent ID holders", MUTED)

    # ---- profile card ----
    card_y, card_h = 164, 236
    cv.rounded_rect(M, card_y, CW, card_h, 20, CARD, border=CARD_BORDER, bw=2)
    ix = M + 28
    bold22.draw(cv, ix, card_y + 30 + bold22.ascent, "AGENT ID", MUTED, tracking=3)
    bold56.draw(cv, ix, card_y + 62 + bold56.ascent, prof["agent_id"], WHITE)
    bold22.draw(cv, ix, card_y + 142 + bold22.ascent, "WALLET  ·  BNB CHAIN",
                MUTED, tracking=3)
    mono24.draw(cv, ix, card_y + 172 + mono24.ascent, prof["wallet"], WHITE)
    reg20.draw(cv, ix, card_y + 208 + reg20.ascent,
               "Soulbound  ·  ERC-5192  ·  Badge contract 0x26ad…c989", FAINT)

    # ---- badges ----
    by = 432
    bold22.draw(cv, M, by + bold22.ascent,
                "BADGES HELD  ·  %d" % len(prof["badges"]), MUTED, tracking=3)
    reg20.draw(cv, W - M - reg20.width("Soulbound (ERC-5192)"),
               by + bold22.ascent - reg20.ascent + 2,
               "Soulbound (ERC-5192)", FAINT)
    tile_y, tile_h, tile_w = 464, 208, (CW - 24) // 2
    for i, badge in enumerate(prof["badges"]):
        tx = M + i * (tile_w + 24)
        col = hexcol(badge["color"])
        cv.rounded_rect(tx, tile_y, tile_w, tile_h, 18, col)
        cx = tx + tile_w / 2
        bold30.draw_centered(cv, cx, tile_y + 44 + bold30.ascent, "AgentQuest", WHITE)
        bold40.draw_centered(cv, cx, tile_y + 100 + bold40.ascent,
                             badge["quest"], WHITE)
        reg20.draw_centered(cv, cx, tile_y + 162 + reg20.ascent,
                            "Soulbound  —  Binance Agent ID", (255, 255, 255))

    # ---- streak stats ----
    sy, sh = 700, 118
    stat_w = (CW - 40) // 3
    stats = [
        ("CURRENT STREAK", "%d day%s" % (prof["streak_days"],
                                         "s" if prof["streak_days"] != 1 else "")),
        ("TOTAL CHECK-INS", str(prof["total_checkins"])),
        ("TODAY", "✓ Checked in"),
    ]
    for i, (label, value) in enumerate(stats):
        sx = M + i * (stat_w + 20)
        cv.rounded_rect(sx, sy, stat_w, sh, 16, CARD, border=CARD_BORDER, bw=2)
        bold22.draw_centered(cv, sx + stat_w / 2, sy + 26 + bold22.ascent,
                             label, MUTED, tracking=2)
        f = bold30 if i == 2 else bold40
        col = AMBER if i == 0 else (GREEN if i == 2 else WHITE)
        f.draw_centered(cv, sx + stat_w / 2, sy + 66 + f.ascent, value, col)

    # ---- milestone strip ----
    my = 838
    done = prof["total_checkins"]
    need = prof["next_milestone_days"]
    msg = "Next milestone: %d-day badge  —  %d check-in%s to go" % (
        need, need - done, "s" if need - done != 1 else "")
    reg24.draw(cv, M, my + reg24.ascent, msg, MUTED)
    bar_x, bar_y, bar_w = M, my + 40, CW
    cv.rounded_rect(bar_x, bar_y, bar_w, 10, 5, (26, 38, 58))
    cv.rounded_rect(bar_x, bar_y, max(10, bar_w * done // need), 10, 5, AMBER)

    # ---- first check-in line ----
    qy = 900
    cv.fill_rect(M, qy, 6, 62, AMBER)
    lines = wrap(quote27, "“" + prof["first_checkin_line"] + "”", CW - 40)
    ly = qy + quote27.ascent
    for line in lines:
        quote27.draw(cv, M + 24, ly, line, WHITE)
        ly += 34

    # ---- footer ----
    foot = "AgentQuest  ·  %s  ·  %s  ·  %s" % (
        prof["site"], prof["chain"], prof["checkin_date"])
    reg20.draw_centered(cv, W / 2, 992 + reg20.ascent, foot, FAINT)

    outdir = os.environ.get("MAKEFUN_OUTPUT_DIR", "/output")
    os.makedirs(outdir, exist_ok=True)
    data = png_bytes(cv)
    path = os.path.join(outdir, "entry.png")
    with open(path, "wb") as f:
        f.write(data)
    print("wrote %s (%d bytes, sha256 %s)"
          % (path, len(data), hashlib.sha256(data).hexdigest()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
