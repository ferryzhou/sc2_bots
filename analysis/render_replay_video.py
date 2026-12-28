"""Render a StarCraft II .SC2Replay into a 2D tactical MP4 video locally.

Uses the headless Linux SC2 4.10 engine via python-sc2's run_replay() to read
exact per-step unit positions, health/shields, terrain height, and bases for
both players, renders frames with numpy, and pipes raw RGB frames into ffmpeg.

Usage:
    ~/venv/bin/python analysis/render_replay_video.py <replay.SC2Replay> [output.mp4]
    ~/venv/bin/python analysis/render_replay_video.py <replay.SC2Replay> --speed 8 --fps 30
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
from s2clientprotocol import sc2api_pb2 as sc_pb
from sc2.bot_ai import BotAI
from sc2.controller import Controller
from sc2.ids.unit_typeid import UnitTypeId
from sc2.main import run_replay

# Minimal 5x7 uppercase/digit/symbol bitmap font (pure numpy, no Pillow needed)
FONT_5X7: dict[str, list[str]] = {
    "0": ["01110", "10001", "10011", "10101", "11001", "10001", "01110"],
    "1": ["00100", "01100", "00100", "00100", "00100", "00100", "01110"],
    "2": ["01110", "10001", "00001", "00110", "01000", "10000", "11111"],
    "3": ["11110", "00001", "00001", "01110", "00001", "00001", "11110"],
    "4": ["00010", "00110", "01010", "10010", "11111", "00010", "00010"],
    "5": ["11111", "10000", "11110", "00001", "00001", "10001", "01110"],
    "6": ["01110", "10000", "11110", "10001", "10001", "10001", "01110"],
    "7": ["11111", "00001", "00010", "00100", "01000", "01000", "01000"],
    "8": ["01110", "10001", "10001", "01110", "10001", "10001", "01110"],
    "9": ["01110", "10001", "10001", "01111", "00001", "00001", "01110"],
    "A": ["01110", "10001", "10001", "11111", "10001", "10001", "10001"],
    "B": ["11110", "10001", "10001", "11110", "10001", "10001", "11110"],
    "C": ["01110", "10001", "10000", "10000", "10000", "10001", "01110"],
    "D": ["11110", "10001", "10001", "10001", "10001", "10001", "11110"],
    "E": ["11111", "10000", "10000", "11110", "10000", "10000", "11111"],
    "F": ["11111", "10000", "10000", "11110", "10000", "10000", "10000"],
    "G": ["01110", "10001", "10000", "10111", "10001", "10001", "01110"],
    "H": ["10001", "10001", "10001", "11111", "10001", "10001", "10001"],
    "I": ["01110", "00100", "00100", "00100", "00100", "00100", "01110"],
    "J": ["00111", "00010", "00010", "00010", "10010", "10010", "01100"],
    "K": ["10001", "10010", "10100", "11000", "10100", "10010", "10001"],
    "L": ["10000", "10000", "10000", "10000", "10000", "10000", "11111"],
    "M": ["10001", "11011", "10101", "10001", "10001", "10001", "10001"],
    "N": ["10001", "11001", "10101", "10011", "10001", "10001", "10001"],
    "O": ["01110", "10001", "10001", "10001", "10001", "10001", "01110"],
    "P": ["11110", "10001", "10001", "11110", "10000", "10000", "10000"],
    "Q": ["01110", "10001", "10001", "10001", "10101", "10010", "01101"],
    "R": ["11110", "10001", "10001", "11110", "10100", "10010", "10001"],
    "S": ["01111", "10000", "10000", "01110", "00001", "00001", "11110"],
    "T": ["11111", "00100", "00100", "00100", "00100", "00100", "00100"],
    "U": ["10001", "10001", "10001", "10001", "10001", "10001", "01110"],
    "V": ["10001", "10001", "10001", "10001", "10001", "01010", "00100"],
    "W": ["10001", "10001", "10001", "10001", "10101", "11011", "10001"],
    "X": ["10001", "10001", "01010", "00100", "01010", "10001", "10001"],
    "Y": ["10001", "10001", "01010", "00100", "00100", "00100", "00100"],
    "Z": ["11111", "00001", "00010", "00100", "01000", "10000", "11111"],
    ":": ["00000", "00100", "00100", "00000", "00100", "00100", "00000"],
    "/": ["00001", "00010", "00010", "00100", "01000", "01000", "10000"],
    "-": ["00000", "00000", "00000", "11111", "00000", "00000", "00000"],
    ".": ["00000", "00000", "00000", "00000", "00000", "00100", "00100"],
    "|": ["00100", "00100", "00100", "00100", "00100", "00100", "00100"],
    " ": ["00000", "00000", "00000", "00000", "00000", "00000", "00000"],
}

WORKER_TYPES = {UnitTypeId.PROBE, UnitTypeId.SCV, UnitTypeId.DRONE}
TOWN_HALL_TYPES = {
    UnitTypeId.NEXUS,
    UnitTypeId.COMMANDCENTER,
    UnitTypeId.ORBITALCOMMAND,
    UnitTypeId.PLANETARYFORTRESS,
    UnitTypeId.HATCHERY,
    UnitTypeId.LAIR,
    UnitTypeId.HIVE,
}
IGNORE_TYPES = {
    UnitTypeId.LARVA,
    UnitTypeId.EGG,
    UnitTypeId.BROODLING,
    UnitTypeId.INTERCEPTOR,
}


def draw_text(
    img: np.ndarray,
    text: str,
    x: int,
    y: int,
    color: tuple[int, int, int],
    scale: int = 2,
) -> None:
    h, w, _ = img.shape
    cx = x
    for ch in text.upper():
        glyph = FONT_5X7.get(ch, FONT_5X7[" "])
        for gy, row in enumerate(glyph):
            for gx, bit in enumerate(row):
                if bit == "1":
                    y0 = y + gy * scale
                    x0 = cx + gx * scale
                    y1 = min(h, y0 + scale)
                    x1 = min(w, x0 + scale)
                    if y0 >= 0 and x0 >= 0 and y0 < h and x0 < w:
                        img[y0:y1, x0:x1] = color
        cx += 6 * scale


def draw_filled_circle(
    img: np.ndarray,
    cx: int,
    cy: int,
    r: int,
    color: tuple[int, int, int],
    border: tuple[int, int, int] | None = None,
) -> None:
    h, w, _ = img.shape
    y0 = max(0, cy - r)
    y1 = min(h, cy + r + 1)
    x0 = max(0, cx - r)
    x1 = min(w, cx + r + 1)
    if y0 >= y1 or x0 >= x1:
        return
    yy, xx = np.ogrid[y0:y1, x0:x1]
    dist2 = (xx - cx) ** 2 + (yy - cy) ** 2
    mask = dist2 <= r * r
    img[y0:y1, x0:x1][mask] = color
    if border is not None and r >= 3:
        ring = mask & (dist2 >= (r - 1) ** 2)
        img[y0:y1, x0:x1][ring] = border


def draw_filled_rect(
    img: np.ndarray,
    cx: int,
    cy: int,
    half: int,
    color: tuple[int, int, int],
    border: tuple[int, int, int] | None = None,
) -> None:
    h, w, _ = img.shape
    y0 = max(0, cy - half)
    y1 = min(h, cy + half + 1)
    x0 = max(0, cx - half)
    x1 = min(w, cx + half + 1)
    if y0 >= y1 or x0 >= x1:
        return
    img[y0:y1, x0:x1] = color
    if border is not None and (y1 - y0) >= 3 and (x1 - x0) >= 3:
        img[y0, x0:x1] = border
        img[y1 - 1, x0:x1] = border
        img[y0:y1, x0] = border
        img[y0:y1, x1 - 1] = border


def draw_diamond(
    img: np.ndarray,
    cx: int,
    cy: int,
    r: int,
    color: tuple[int, int, int],
) -> None:
    h, w, _ = img.shape
    y0 = max(0, cy - r)
    y1 = min(h, cy + r + 1)
    x0 = max(0, cx - r)
    x1 = min(w, cx + r + 1)
    if y0 >= y1 or x0 >= x1:
        return
    yy, xx = np.ogrid[y0:y1, x0:x1]
    mask = (np.abs(xx - cx) + np.abs(yy - cy)) <= r
    img[y0:y1, x0:x1][mask] = color
    if 0 <= cy < h and 0 <= cx < w:
        img[cy, cx] = (255, 255, 255)


class ReplayVideoRenderer(BotAI):
    def __init__(
        self,
        output_path: str,
        fps: int = 30,
        speed: float = 8.0,
        map_pixels: int = 960,
        title: str = "SC2 REPLAY",
    ):
        super().__init__()
        self.output_path = output_path
        self.fps = fps
        self.speed = speed
        self.map_pixels = map_pixels
        self.title = title
        self.hud_height = 72
        self.ffmpeg_proc: subprocess.Popen | None = None
        self.base_canvas: np.ndarray | None = None
        self.frame_w = 0
        self.frame_h = 0
        self.x0 = 0
        self.y0 = 0
        self.map_w = 1
        self.map_h = 1
        self.scale = 1.0
        self.frames_written = 0
        self.next_render_time = 0.0
        # Game time between successive rendered video frames
        self.game_dt = speed / float(fps)

    async def on_start(self):
        area = self.game_info.playable_area
        self.x0 = int(area.x)
        self.y0 = int(area.y)
        self.map_w = max(1, int(area.width))
        self.map_h = max(1, int(area.height))

        # Scale playable area to fit within map_pixels while preserving aspect ratio
        self.scale = self.map_pixels / float(max(self.map_w, self.map_h))
        pw = int(round(self.map_w * self.scale))
        ph = int(round(self.map_h * self.scale))
        # Ensure even dimensions for yuv420p H.264
        pw += pw % 2
        ph += ph % 2
        self.frame_w = pw
        self.frame_h = ph + self.hud_height
        if self.frame_h % 2:
            self.hud_height += 1
            self.frame_h += 1

        # Build terrain background from terrain_height and pathing_grid
        th = self.game_info.terrain_height.data_numpy  # shape (H, W)
        pg = self.game_info.pathing_grid.data_numpy  # shape (H, W), 1=pathable

        # Slice playable area and flip vertically so SC2 y-up matches image y-down
        th_crop = th[self.y0 : self.y0 + self.map_h, self.x0 : self.x0 + self.map_w][::-1, :]
        pg_crop = pg[self.y0 : self.y0 + self.map_h, self.x0 : self.x0 + self.map_w][::-1, :]

        # Nearest-neighbor upsample to (ph, pw)
        ys = np.clip((np.arange(ph) / self.scale).astype(int), 0, self.map_h - 1)
        xs = np.clip((np.arange(pw) / self.scale).astype(int), 0, self.map_w - 1)
        th_up = th_crop[np.ix_(ys, xs)].astype(np.float32)
        pg_up = pg_crop[np.ix_(ys, xs)]

        # Normalize terrain height for clean contrast
        t_min, t_max = float(th_up.min()), float(th_up.max())
        t_norm = (th_up - t_min) / max(1.0, (t_max - t_min))

        bg = np.zeros((ph, pw, 3), dtype=np.uint8)
        # Playable terrain: slate blue-gray shaded by elevation
        playable = pg_up > 0
        bg[playable, 0] = np.clip(24 + t_norm[playable] * 34, 0, 255).astype(np.uint8)
        bg[playable, 1] = np.clip(32 + t_norm[playable] * 42, 0, 255).astype(np.uint8)
        bg[playable, 2] = np.clip(42 + t_norm[playable] * 50, 0, 255).astype(np.uint8)
        # Unpathable cliffs/void: darker
        unplayable = ~playable
        bg[unplayable, 0] = np.clip(12 + t_norm[unplayable] * 14, 0, 255).astype(np.uint8)
        bg[unplayable, 1] = np.clip(16 + t_norm[unplayable] * 16, 0, 255).astype(np.uint8)
        bg[unplayable, 2] = np.clip(22 + t_norm[unplayable] * 20, 0, 255).astype(np.uint8)

        # Subtle 16-tile grid
        grid_step = int(round(16 * self.scale))
        if grid_step > 8:
            bg[::grid_step, :, :] = np.clip(bg[::grid_step, :, :].astype(np.int16) + 8, 0, 255).astype(np.uint8)
            bg[:, ::grid_step, :] = np.clip(bg[:, ::grid_step, :].astype(np.int16) + 8, 0, 255).astype(np.uint8)

        self.base_canvas = np.zeros((self.frame_h, self.frame_w, 3), dtype=np.uint8)
        self.base_canvas[: self.hud_height, :, :] = (14, 18, 26)
        self.base_canvas[self.hud_height - 2 : self.hud_height, :, :] = (45, 58, 78)
        self.base_canvas[self.hud_height :, :, :] = bg

        cmd = [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-f",
            "rawvideo",
            "-vcodec",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-s",
            f"{self.frame_w}x{self.frame_h}",
            "-r",
            str(self.fps),
            "-i",
            "-",
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            "-crf",
            "20",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            self.output_path,
        ]
        self.ffmpeg_proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
        print(
            f"Rendering {self.frame_w}x{self.frame_h} @ {self.fps}fps "
            f"({self.speed:g}x game speed) -> {self.output_path}"
        )

    def _world_to_px(self, wx: float, wy: float) -> tuple[int, int]:
        px = int(round((wx - self.x0) * self.scale))
        py = self.hud_height + int(round((self.map_h - (wy - self.y0)) * self.scale))
        return px, py

    def _render_frame(self) -> np.ndarray:
        frame = self.base_canvas.copy()

        # Neutral resources
        for mf in self.mineral_field:
            px, py = self._world_to_px(mf.position.x, mf.position.y)
            draw_filled_rect(frame, px, py, max(2, int(0.45 * self.scale)), (75, 195, 255))
        for vg in self.vespene_geyser:
            px, py = self._world_to_px(vg.position.x, vg.position.y)
            draw_filled_rect(frame, px, py, max(3, int(0.8 * self.scale)), (40, 195, 130))

        p1_workers = p1_army = p1_bases = 0
        p2_workers = p2_army = p2_bases = 0

        # Draw structures first, then ground units, then air units
        structures = []
        ground = []
        air = []

        for u in self.all_units:
            owner = u.owner_id
            if owner not in (1, 2):
                continue
            if u.type_id in IGNORE_TYPES:
                continue
            if u.is_structure:
                structures.append(u)
                if u.type_id in TOWN_HALL_TYPES and u.is_ready:
                    if owner == 1:
                        p1_bases += 1
                    else:
                        p2_bases += 1
            else:
                if u.type_id in WORKER_TYPES:
                    if owner == 1:
                        p1_workers += 1
                    else:
                        p2_workers += 1
                else:
                    if owner == 1:
                        p1_army += 1
                    else:
                        p2_army += 1
                if u.is_flying:
                    air.append(u)
                else:
                    ground.append(u)

        # Palette: Player 1 = Cyan/Blue (Protoss), Player 2 = Orange/Red (Zerg)
        for u in structures:
            px, py = self._world_to_px(u.position.x, u.position.y)
            half = max(3, int(round(u.radius * self.scale)))
            if u.owner_id == 1:
                col = (14, 116, 178) if u.is_ready else (12, 68, 108)
                brd = (125, 211, 252) if u.type_id in TOWN_HALL_TYPES else (56, 189, 248)
            else:
                col = (170, 42, 36) if u.is_ready else (105, 30, 28)
                brd = (253, 186, 116) if u.type_id in TOWN_HALL_TYPES else (248, 113, 113)
            draw_filled_rect(frame, px, py, half, col, brd)
            self._draw_hp_bar(frame, px, py - half - 3, max(6, half * 2), u)

        for u in ground:
            px, py = self._world_to_px(u.position.x, u.position.y)
            is_worker = u.type_id in WORKER_TYPES
            r = max(2 if is_worker else 3, int(round(u.radius * self.scale * 1.15)))
            if u.owner_id == 1:
                col = (90, 175, 225) if is_worker else (56, 205, 255)
                brd = None if is_worker else (224, 242, 254)
            else:
                col = (210, 120, 75) if is_worker else (255, 85, 65)
                brd = None if is_worker else (254, 215, 170)
            if u.weapon_cooldown > 0:
                brd = (255, 255, 160)
            draw_filled_circle(frame, px, py, r, col, brd)
            if not is_worker:
                self._draw_hp_bar(frame, px, py - r - 2, max(5, r * 2), u)

        for u in air:
            px, py = self._world_to_px(u.position.x, u.position.y)
            r = max(4, int(round(u.radius * self.scale * 1.25)))
            col = (103, 232, 249) if u.owner_id == 1 else (251, 146, 60)
            draw_diamond(frame, px, py, r, col)
            self._draw_hp_bar(frame, px, py - r - 2, max(6, r * 2), u)

        # HUD top bar
        draw_text(frame, f"TIME {self.time_formatted}  {self.speed:g}X", 16, 12, (235, 242, 250), scale=2)
        draw_text(
            frame,
            f"P1 PHOENIX  B:{p1_bases} W:{p1_workers} A:{p1_army}",
            16,
            40,
            (56, 205, 255),
            scale=2,
        )
        draw_text(
            frame,
            f"P2 OPPONENT B:{p2_bases} W:{p2_workers} A:{p2_army}",
            self.frame_w // 2 + 20,
            40,
            (255, 105, 75),
            scale=2,
        )

        # Army balance bar in top-right HUD
        bar_x0 = self.frame_w // 2 + 20
        bar_x1 = self.frame_w - 20
        bar_y0, bar_y1 = 14, 28
        total_army = max(1, p1_army + p2_army)
        split = bar_x0 + int((bar_x1 - bar_x0) * (p1_army / total_army))
        frame[bar_y0:bar_y1, bar_x0:bar_x1] = (40, 48, 62)
        if p1_army > 0:
            frame[bar_y0:bar_y1, bar_x0:split] = (56, 189, 248)
        if p2_army > 0:
            frame[bar_y0:bar_y1, split:bar_x1] = (249, 115, 22)

        return frame

    def _draw_hp_bar(self, frame: np.ndarray, cx: int, y: int, width: int, u) -> None:
        total_max = u.health_max + u.shield_max
        if total_max <= 0:
            return
        ratio = (u.health + u.shield) / total_max
        if ratio >= 0.99:
            return
        h, w, _ = frame.shape
        if y < self.hud_height or y + 2 >= h:
            return
        x0 = max(0, cx - width // 2)
        x1 = min(w, x0 + width)
        if x1 <= x0:
            return
        frame[y : y + 2, x0:x1] = (20, 20, 20)
        fill = x0 + max(1, int((x1 - x0) * ratio))
        col = (74, 222, 128) if ratio > 0.5 else ((250, 204, 21) if ratio > 0.25 else (239, 68, 68))
        frame[y : y + 2, x0:fill] = col

    async def on_step(self, iteration: int):
        if self.ffmpeg_proc is None or self.ffmpeg_proc.stdin is None:
            return
        if self.time + 1e-6 >= self.next_render_time:
            frame = self._render_frame()
            self.ffmpeg_proc.stdin.write(frame.tobytes())
            self.frames_written += 1
            while self.next_render_time <= self.time + 1e-6:
                self.next_render_time += self.game_dt

    async def on_end(self, game_result):
        if self.ffmpeg_proc is not None:
            # Hold the final frame for 1.5 seconds so the ending is easy to see
            if self.ffmpeg_proc.stdin is not None and self.base_canvas is not None:
                final_frame = self._render_frame()
                for _ in range(int(self.fps * 1.5)):
                    self.ffmpeg_proc.stdin.write(final_frame.tobytes())
                    self.frames_written += 1
                self.ffmpeg_proc.stdin.close()
            self.ffmpeg_proc.wait()
            print(f"Done: wrote {self.frames_written} frames ({self.frames_written / self.fps:.1f}s) to {self.output_path}")


_CF_WORKERS = frozenset({"PROBE", "SCV", "DRONE", "MULE"})
_CF_CASTERS = frozenset({"HIGHTEMPLAR", "SENTRY", "ORACLE", "GHOST", "RAVEN", "VIPER", "INFESTOR"})
_CF_AIR = frozenset({
    "PHOENIX", "VOIDRAY", "ORACLE", "CARRIER", "TEMPEST", "MOTHERSHIP",
    "MUTALISK", "CORRUPTOR", "BROODLORD", "VIPER",
    "VIKINGFIGHTER", "MEDIVAC", "LIBERATOR", "LIBERATORAG", "BANSHEE", "RAVEN", "BATTLECRUISER",
})
_CF_TECH = frozenset({
    "COLOSSUS", "IMMORTAL", "ARCHON", "DISRUPTOR", "SIEGETANK", "SIEGETANKSIEGED",
    "THOR", "THORAP", "LURKERMP", "LURKERMPBURROWED", "ULTRALISK",
})


def _cf_shape_code(uname: str) -> int:
    u = uname.upper()
    if u in _CF_WORKERS:
        return 1
    if u in _CF_CASTERS:
        return 4
    if u in _CF_AIR:
        return 3
    if u in _CF_TECH:
        return 2
    return 0


class CombatFrameExporter(BotAI):
    """Steps a .SC2Replay through headless SC2 4.10 and exports per-frame unit positions + HP/shields."""

    def __init__(
        self,
        out_json: str,
        *,
        sample_hz: float = 2.0,
        windows: list[tuple[float, float]] | None = None,
        replay_name: str = "",
    ) -> None:
        super().__init__()
        self.out_json = out_json
        self.sample_hz = max(0.5, float(sample_hz))
        self.dt = 1.0 / self.sample_hz
        self.next_sample = 0.0
        self.windows = windows
        self.replay_name = replay_name
        self.frames: list[list[object]] = []
        self.bounds: list[float] = [0.0, 200.0, 0.0, 200.0]

    async def on_start(self) -> None:
        area = self.game_info.playable_area
        self.bounds = [
            round(float(area.x), 1),
            round(float(area.x + area.width), 1),
            round(float(area.y), 1),
            round(float(area.y + area.height), 1),
        ]

    def _in_windows(self, t: float) -> bool:
        if not self.windows:
            return True
        return any(lo <= t <= hi for lo, hi in self.windows)

    async def on_step(self, iteration: int) -> None:
        t = float(self.time)
        if t + 1e-6 < self.next_sample:
            return
        while self.next_sample <= t + 1e-6:
            self.next_sample += self.dt
        if not self._in_windows(t):
            return

        row_units: list[list[object]] = []
        for pid, grp in ((1, self.units), (2, self.enemy_units)):
            for u in grp:
                uname = u.type_id.name
                row_units.append(
                    [
                        pid,
                        _cf_shape_code(uname),
                        round(float(u.position.x), 1),
                        round(float(u.position.y), 1),
                        int(round(float(u.health))),
                        int(round(float(u.health_max))),
                        int(round(float(u.shield))),
                        int(round(float(u.shield_max))),
                        uname.title().replace("_", ""),
                    ]
                )
        if row_units:
            self.frames.append([round(t, 2), row_units])

    async def on_end(self, game_result) -> None:
        import json

        payload = {
            "version": "combat_frames_v1",
            "replay": self.replay_name,
            "sample_hz": self.sample_hz,
            "bounds": self.bounds,
            "frames": self.frames,
        }
        out_p = Path(self.out_json)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
        print(f"Exported {len(self.frames)} HD combat frames ({self.sample_hz} Hz) -> {out_p}")


def _feature_kind_code(uname: str) -> str | None:
    low = uname.lower()
    if "richmineral" in low or "labmineral" in low:
        return "rm"
    if "mineralfield" in low or "mineral" in low:
        return "m"
    if "vespenegeyser" in low or "platformgeyser" in low or "geyser" in low:
        return "g"
    if "xelnaga" in low:
        return "t"
    if low.startswith(("destructible", "collapsible", "unbuildable")):
        return "r"
    return None


def _extract_replay_meta_and_stats(
    replay_path: str, lps: float
) -> tuple[dict[str, object], dict[str, list[dict[str, object]]]]:
    """Extract replay metadata and PlayerStatsEvent series via sc2reader (with AI Arena shim)."""
    meta: dict[str, object] = {}
    stats: dict[str, list[dict[str, object]]] = {}
    try:
        analysis_dir = str(Path(__file__).resolve().parent)
        if analysis_dir not in sys.path:
            sys.path.insert(0, analysis_dir)
        import principle_analyzer  # noqa: F401  (installs sc2reader arena shim)
        import sc2reader

        r = sc2reader.load_replay(str(replay_path), load_level=3)
        frames_cnt = int(getattr(r, "frames", 0) or 0)
        played_dt = getattr(r, "date", None)
        meta = {
            "map_name": str(getattr(r, "map_name", "") or ""),
            "played_at_utc": played_dt.isoformat() if played_dt is not None else None,
            "game_version": str(getattr(r, "release_string", "") or ""),
            "base_build": int(getattr(r, "base_build", 0) or 0),
            "game_speed": "Faster",
            "game_loops": frames_cnt,
            "duration_seconds": round(frames_cnt / lps, 2) if frames_cnt > 0 else 0.0,
        }
        default_colors = {1: "#3b82f6", 2: "#ef4444"}
        res_map = {1: "Win", 2: "Loss"}
        players_out: list[dict[str, object]] = []
        r_players = list(getattr(r, "players", []) or [])
        if r_players:
            for idx, p in enumerate(r_players[:2], start=1):
                col = getattr(p, "color", None)
                if isinstance(col, dict):
                    hex_c = f"#{int(col.get('r', 0)) & 255:02x}{int(col.get('g', 0)) & 255:02x}{int(col.get('b', 0)) & 255:02x}"
                elif col is not None and hasattr(col, "r"):
                    hex_c = f"#{int(col.r) & 255:02x}{int(col.g) & 255:02x}{int(col.b) & 255:02x}"
                else:
                    hex_c = default_colors.get(idx, "#3b82f6")
                res_raw = getattr(p, "result", None)
                res_lbl = res_raw if res_raw in ("Win", "Loss") else res_map.get(res_raw, "Unknown")
                players_out.append(
                    {
                        "player_id": int(getattr(p, "pid", idx) or idx),
                        "name": str(getattr(p, "name", f"Player {idx}") or f"Player {idx}"),
                        "race": str(getattr(p, "play_race", None) or getattr(p, "pick_race", "Unknown") or "Unknown"),
                        "result": res_lbl,
                        "team": int(getattr(p, "team_id", idx - 1) if getattr(p, "team_id", None) is not None else idx - 1),
                        "color": hex_c,
                        "is_human": bool(getattr(p, "is_human", False)),
                    }
                )
        else:
            raw_players = (getattr(r, "raw_data", {}) or {}).get("replay.details", {}).get("players", []) or []
            for idx, rp in enumerate(raw_players[:2], start=1):
                col = rp.get("color") or {}
                hex_c = (
                    f"#{int(col.get('r', 0)) & 255:02x}{int(col.get('g', 0)) & 255:02x}{int(col.get('b', 0)) & 255:02x}"
                    if isinstance(col, dict) and "r" in col
                    else default_colors.get(idx, "#3b82f6")
                )
                players_out.append(
                    {
                        "player_id": idx,
                        "name": str(rp.get("name") or f"Player {idx}"),
                        "race": str(rp.get("race") or "Unknown"),
                        "result": res_map.get(rp.get("result"), "Unknown"),
                        "team": int(rp.get("team", idx - 1)),
                        "color": hex_c,
                        "is_human": bool(rp.get("control") == 1),
                    }
                )
        if players_out:
            meta["players"] = players_out

        for ev in getattr(r, "tracker_events", []) or []:
            if type(ev).__name__ != "PlayerStatsEvent":
                continue
            pid = int(getattr(ev, "pid", 0) or 0)
            if pid not in (1, 2):
                continue
            key = str(pid)
            stats.setdefault(key, []).append(
                {
                    "t": round(float(getattr(ev, "frame", 0) or 0) / lps, 1),
                    "supply_used": round(float(getattr(ev, "food_used", 0.0) or 0.0), 1),
                    "supply_made": round(float(getattr(ev, "food_made", 0.0) or 0.0), 1),
                    "army_value": int(
                        round(
                            float(getattr(ev, "minerals_used_active_forces", 0.0) or 0.0)
                            + float(getattr(ev, "vespene_used_active_forces", 0.0) or 0.0)
                        )
                    ),
                    "workers": int(round(float(getattr(ev, "workers_active_count", 0.0) or 0.0))),
                    "income_min": int(round(float(getattr(ev, "minerals_collection_rate", 0.0) or 0.0))),
                    "income_gas": int(round(float(getattr(ev, "vespene_collection_rate", 0.0) or 0.0))),
                    "unspent_min": int(round(float(getattr(ev, "minerals_current", 0.0) or 0.0))),
                    "unspent_gas": int(round(float(getattr(ev, "vespene_current", 0.0) or 0.0))),
                }
            )
    except Exception:
        pass
    return meta, stats


async def export_combat_frames_direct(
    replay_path: str,
    out_json: str,
    *,
    sample_hz: float = 2.0,
    windows: list[tuple[float, float]] | None = None,
    disable_fog: bool = True,
    loops_per_sec: float = 16.0,
    observed_id: int = 1,
) -> int:
    """Step a .SC2Replay directly via SC2Process and export per-frame unit positions & HP/shields.

    Uses `loops_per_sec=16.0` by default to match `sc2reader` (`e.second = game_loop / 16.0`),
    keeping `--windows` and exported timestamps 1:1 aligned with `replay_features.py` and
    `game_coach.py` (eliminating the 1.4x Faster-speed clock offset).
    Writes gzip-compressed JSON automatically when `out_json` ends with `.gz`.
    """
    import gzip
    import json
    from sc2.sc2process import SC2Process

    try:
        from loguru import logger as _loguru_logger
        _loguru_logger.disable("sc2")
    except Exception:
        pass

    lps = max(1.0, float(loops_per_sec))
    sample_hz = max(0.5, float(sample_hz))
    fine_step = max(1, int(round(lps / sample_hz)))
    coarse_step = int(round(10.0 * lps))  # 10s jump when outside requested windows
    sorted_wins = sorted(windows) if windows else None
    max_win_hi = max(hi for _, hi in sorted_wins) if sorted_wins else None

    replay_bytes = Path(replay_path).read_bytes()
    meta, stats = _extract_replay_meta_and_stats(replay_path, lps)

    features: list[list[object]] = []
    blds_by_tag: dict[int, list[object]] = {}
    last_t = 0.0

    async with SC2Process() as server:
        # Query RequestReplayInfo as a fallback/supplement for standalone web playback metadata.
        try:
            ri_res = await server._execute(
                replay_info=sc_pb.RequestReplayInfo(replay_data=replay_bytes, download_data=False)
            )
            if ri_res.status in (1, 2, 3, 4) and ri_res.HasField("replay_info"):
                ri = ri_res.replay_info
                if not meta.get("map_name") and ri.map_name:
                    meta["map_name"] = str(ri.map_name)
                if not meta.get("game_loops") and ri.game_duration_loops:
                    meta["game_loops"] = int(ri.game_duration_loops)
                    meta["duration_seconds"] = round(float(ri.game_duration_loops) / lps, 2)
                if not meta.get("game_version") and ri.game_version:
                    meta["game_version"] = str(ri.game_version)
                if not meta.get("base_build") and ri.base_build:
                    meta["base_build"] = int(ri.base_build)
                meta.setdefault("game_speed", "Faster")
                if not meta.get("players") and ri.player_info:
                    race_map = {1: "Terran", 2: "Zerg", 3: "Protoss", 4: "Random"}
                    res_map = {1: "Win", 2: "Loss"}
                    default_colors = {1: "#3b82f6", 2: "#ef4444"}
                    pl: list[dict[str, object]] = []
                    for idx, pi in enumerate(ri.player_info[:2], start=1):
                        pinfo = pi.player_info
                        pr = pi.player_result
                        pid = int(pinfo.player_id or idx)
                        pl.append(
                            {
                                "player_id": pid,
                                "name": str(getattr(pinfo, "player_name", "") or f"Player {pid}"),
                                "race": race_map.get(int(pinfo.race_actual or pinfo.race_requested or 0), "Unknown"),
                                "result": res_map.get(int(pr.result or 0), "Unknown"),
                                "team": idx - 1,
                                "color": default_colors.get(pid, "#3b82f6"),
                                "is_human": False,
                            }
                        )
                    if pl:
                        meta["players"] = pl
        except Exception:
            pass

        ifopts = sc_pb.InterfaceOptions(
            raw=True,
            score=False,
            show_cloaked=True,
            show_burrowed_shadows=True,
            show_placeholders=False,
            raw_affects_selection=False,
            raw_crop_to_playable_area=False,
        )
        req = sc_pb.RequestStartReplay(
            replay_data=replay_bytes,
            observed_player_id=int(observed_id),
            realtime=False,
            options=ifopts,
            disable_fog=disable_fog,
        )
        res = await server._execute(start_replay=req)
        assert res.status == 4, f"{res.start_replay.error} - {res.start_replay.error_details}"

        ginfo = (await server._execute(game_info=sc_pb.RequestGameInfo())).game_info
        area = ginfo.start_raw.playable_area
        bounds = [
            round(float(area.p0.x), 1),
            round(float(area.p1.x), 1),
            round(float(area.p0.y), 1),
            round(float(area.p1.y), 1),
        ]

        # Extract compact 1-byte-per-tile terrain grid for playable area:
        #   bits 0..3: normalized elevation bucket (0..15)
        #   bit 4 (16): pathable (1) vs unpathable cliff/void (0)
        #   bit 5 (32): ramp / elevation-transition tile (1)
        terrain_payload: dict[str, object] | None = None
        try:
            import base64
            from sc2.game_info import GameInfo

            gi = GameInfo(ginfo)
            th = gi.terrain_height.data_numpy  # (H, W) uint8
            pg = gi.pathing_grid.data_numpy    # (H, W) uint8, >0 = pathable
            x0, x1 = max(0, int(area.p0.x)), min(th.shape[1], int(area.p1.x))
            y0, y1 = max(0, int(area.p0.y)), min(th.shape[0], int(area.p1.y))
            if x1 > x0 and y1 > y0:
                th_c = th[y0:y1, x0:x1].astype(np.float32)
                pg_c = (pg[y0:y1, x0:x1] > 0)
                t_min = float(th_c.min())
                t_max = float(th_c.max())
                h_lvl = np.clip(np.round((th_c - t_min) / max(1.0, t_max - t_min) * 15.0), 0, 15).astype(np.uint8)
                # Detect ramps: pathable tiles with local height gradient
                gx = np.abs(np.diff(th_c, axis=1, prepend=th_c[:, :1]))
                gy = np.abs(np.diff(th_c, axis=0, prepend=th_c[:1, :]))
                is_ramp = pg_c & ((gx >= 2.0) | (gy >= 2.0))
                grid = h_lvl | (pg_c.astype(np.uint8) << 4) | (is_ramp.astype(np.uint8) << 5)
                terrain_payload = {
                    "x0": x0,
                    "y0": y0,
                    "w": int(x1 - x0),
                    "h": int(y1 - y0),
                    "grid": base64.b64encode(grid.tobytes()).decode("ascii"),
                }
        except Exception:
            terrain_payload = None

        from s2clientprotocol import data_pb2

        dresp = (await server._execute(data=sc_pb.RequestData(unit_type_id=True))).data
        type_names: dict[int, str] = {}
        structure_ids: set[int] = set()
        struct_attr = int(data_pb2.Structure)  # 8 (10 is Heroic!)
        for ut in dresp.units:
            type_names[int(ut.unit_id)] = ut.name
            if struct_attr in list(ut.attributes):
                structure_ids.add(int(ut.unit_id))

        features_captured = False
        frames: list[list[object]] = []
        while True:
            obs_res = await server._execute(observation=sc_pb.RequestObservation())
            if obs_res.status != 4:
                break
            obs = obs_res.observation.observation
            t = round(obs.game_loop / lps, 2)
            last_t = max(last_t, t)
            if max_win_hi is not None and t > max_win_hi + 2.0:
                break

            if not features_captured:
                for u in obs.raw_data.units:
                    if u.owner in (1, 2):
                        continue
                    uname = type_names.get(int(u.unit_type), "")
                    fc = _feature_kind_code(uname)
                    if fc is not None:
                        features.append([fc, round(float(u.pos.x), 1), round(float(u.pos.y), 1)])
                features_captured = True

            # Track player building lifecycles on every visited tick (even outside --windows)
            for u in obs.raw_data.units:
                if u.owner not in (1, 2):
                    continue
                uid = int(u.unit_type)
                if uid not in structure_ids:
                    continue
                tag = int(u.tag)
                bp = float(getattr(u, "build_progress", 1.0))
                rec = blds_by_tag.get(tag)
                if rec is None:
                    t_done = t if bp >= 0.999 else -1.0
                    blds_by_tag[tag] = [
                        int(u.owner),
                        type_names.get(uid, str(uid)),
                        round(float(u.pos.x), 1),
                        round(float(u.pos.y), 1),
                        t,
                        t,
                        t_done,
                    ]
                else:
                    rec[5] = t
                    if float(rec[6]) < 0 and bp >= 0.999:
                        rec[6] = t

            in_win = (not sorted_wins) or any(lo <= t <= hi for lo, hi in sorted_wins)
            if in_win:
                row_units: list[list[object]] = []
                for u in obs.raw_data.units:
                    if u.owner not in (1, 2):
                        continue
                    uid = int(u.unit_type)
                    if uid in structure_ids:
                        continue
                    uname = type_names.get(uid, str(uid))
                    row_units.append(
                        [
                            int(u.owner),
                            _cf_shape_code(uname),
                            round(float(u.pos.x), 1),
                            round(float(u.pos.y), 1),
                            int(round(float(u.health))),
                            int(round(float(u.health_max))),
                            int(round(float(u.shield))),
                            int(round(float(u.shield_max))),
                            uname,
                            int(round(float(getattr(u, "weapon_cooldown", 0.0)) * 10.0)),
                        ]
                    )
                if row_units:
                    frames.append([t, row_units])
                step_count = fine_step
            else:
                next_lo = next((lo for lo, _ in (sorted_wins or []) if lo > t), None)
                if next_lo is None:
                    break
                gap_loops = max(fine_step, int((next_lo - t - 1.0) * lps))
                step_count = min(coarse_step, gap_loops) if gap_loops > fine_step else fine_step

            step_res = await server._execute(step=sc_pb.RequestStep(count=step_count))
            if step_res.status != 4:
                break

    survive_cutoff = last_t - max(2.0, 2.0 / sample_hz)
    buildings: list[list[object]] = [
        [rec[0], rec[1], rec[2], rec[3], rec[4], (-1 if float(rec[5]) >= survive_cutoff else rec[5]), rec[6]]
        for rec in blds_by_tag.values()
    ]

    payload: dict[str, object] = {
        "version": "combat_frames_v1",
        "replay": Path(replay_path).name,
        "loops_per_sec": lps,
        "sample_hz": sample_hz,
        "bounds": bounds,
        "frames": frames,
    }
    if terrain_payload is not None:
        payload["terrain"] = terrain_payload
    if meta:
        payload["meta"] = meta
    if stats:
        payload["stats"] = stats
    if buildings:
        payload["buildings"] = buildings
    if features:
        payload["features"] = features

    out_p = Path(out_json)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, separators=(",", ":"))
    if out_p.suffix == ".gz":
        with gzip.open(out_p, "wt", encoding="utf-8", compresslevel=6) as gz:
            gz.write(serialized)
    else:
        out_p.write_text(serialized, encoding="utf-8")
    size_kb = out_p.stat().st_size / 1024.0
    print(f"Exported {len(frames)} HD combat frames ({sample_hz} Hz, {lps} lps, {size_kb:.1f} KB) -> {out_p}")
    return len(frames)


def _parse_windows(spec: str) -> list[tuple[float, float]] | None:
    if not spec.strip():
        return None
    out: list[tuple[float, float]] = []
    for tok in spec.split(","):
        tok = tok.strip()
        if "-" in tok:
            a, b = tok.split("-", 1)
            out.append((float(a), float(b)))
    return out or None


def main() -> None:
    parser = argparse.ArgumentParser(description="Render a .SC2Replay to MP4 or export per-frame HD combat JSON")
    parser.add_argument("replay", help="Path to .SC2Replay file")
    parser.add_argument("output", nargs="?", help="Output .mp4 path (default: replay path with .mp4)")
    parser.add_argument("--fps", type=int, default=30, help="Output video FPS (default: 30)")
    parser.add_argument("--speed", type=float, default=8.0, help="Game speed multiplier (default: 8.0)")
    parser.add_argument("--size", type=int, default=960, help="Map render size in pixels (default: 960)")
    parser.add_argument("--fog", action="store_true", help="Show Player 1 fog of war instead of full observer vision")
    parser.add_argument("--export-combat-frames", type=str, default="", help="Export per-frame unit positions & HP/shields JSON (auto-gzips if suffix is .gz)")
    parser.add_argument("--gzip", action="store_true", help="Compress exported combat frames with gzip (.json.gz)")
    parser.add_argument("--sample-hz", type=float, default=2.0, help="Sampling rate (Hz) for --export-combat-frames (default: 2.0)")
    parser.add_argument("--windows", type=str, default="", help="Optional comma-separated time windows in sec, e.g. '440-495,715-770'")
    parser.add_argument("--loops-per-sec", type=float, default=16.0, help="Loops per second for timestamps/--windows (default: 16.0 to match sc2reader; use 22.4 for Faster real-time)")
    parser.add_argument("--observed-id", type=int, default=1, help="Observed player ID (1 or 2) so SC2 populates weapon_cooldown for that player")
    args = parser.parse_args()

    replay_path = str(Path(args.replay).resolve())
    if not os.path.isfile(replay_path):
        sys.exit(f"Replay not found: {replay_path}")

    if args.export_combat_frames:
        import asyncio

        out_path = str(Path(args.export_combat_frames).resolve())
        if args.gzip and not out_path.endswith(".gz"):
            out_path += ".gz"
        asyncio.run(
            export_combat_frames_direct(
                replay_path=replay_path,
                out_json=out_path,
                sample_hz=args.sample_hz,
                windows=_parse_windows(args.windows),
                disable_fog=(not args.fog),
                loops_per_sec=args.loops_per_sec,
                observed_id=args.observed_id,
            )
        )
        return

    if not args.fog:
        async def _start_replay_no_fog(self, replay_path: str, realtime: bool, observed_id: int = 0):
            ifopts = sc_pb.InterfaceOptions(
                raw=True,
                score=True,
                show_cloaked=True,
                show_burrowed_shadows=True,
                show_placeholders=True,
                raw_affects_selection=True,
                raw_crop_to_playable_area=False,
            )
            req = sc_pb.RequestStartReplay(
                replay_data=Path(replay_path).read_bytes(),
                observed_player_id=observed_id,
                realtime=realtime,
                options=ifopts,
                disable_fog=True,
            )
            result = await self._execute(start_replay=req)
            assert result.status == 4, f"{result.start_replay.error} - {result.start_replay.error_details}"
            return result

        Controller.start_replay = _start_replay_no_fog

    output_path = args.output or str(Path(replay_path).with_suffix(".mp4"))
    output_path = str(Path(output_path).resolve())

    renderer = ReplayVideoRenderer(
        output_path=output_path,
        fps=args.fps,
        speed=args.speed,
        map_pixels=args.size,
        title=Path(replay_path).stem,
    )
    run_replay(renderer, replay_path=replay_path, realtime=False, observed_id=1)


if __name__ == "__main__":
    main()
