#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
R010「更宽展面 + 接缝精细搜索」测量探针（只做测量，不改产品代码）。

本脚本：
  1. 用生产代码构造/解码三类材料：
     - pendulum   青幕摆灯（真实演示，24fps/24kHz 双声道，建议选区）
     - counterbeat 双节拍幕（真实演示，30000/1001 fps / 44.1kHz 双声道，建议选区）
     - counterbeat-walk 同一素材 + walkthrough scan 用的 (0,56) 基底
     - split-priority  人工核对材料：画面极值固定在 d=-18、拾音极值固定在 d=+22
     - tie-grid       人工精确同分材料：8 格/8000 样本周期，δ 相差 8 的候选读数逐位相同
  2. 用生产 interpret + metrics.measure 枚举宽半径全量候选（参考实现/神谕）。
  3. 按 R 切点复算三种优先项的胜出者、极值与同分顺序；做基底平移坐标核对。
  4. 实现「合并计算引擎」（时钟只建一次、采样索引只算一次、整数 SAD/平方和
     显式累加），与生产读数逐位（bit-exact float）核对，并与 loopsill.search.scan
     的真实返回交叉核对。
  5. 计时：朴素逐候选 vs 合并批处理（单遍出三种排序）、读数分项耗时、
     大尺寸上限微基准、精细搜索探针（样本级偏移 / 亚格亮度插值）。
  6. 起真实本地 HTTP 服务，测首屏链路与 scan 端到端等待。

产物全部写入 results/。任何核对失败以非零码退出。
"""
from __future__ import annotations

import json
import math
import os
import platform
import struct
import sys
import tempfile
import time
import urllib.error
import urllib.request
from array import array
from collections import defaultdict
from fractions import Fraction
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))

from loopsill.demos import demo_capture  # noqa: E402
from loopsill.errors import MediaError  # noqa: E402
from loopsill.metrics import audio_edge, measure  # noqa: E402
from loopsill.pcm import Audio, encode_wav  # noqa: E402
from loopsill.picture import luma_difference  # noqa: E402
from loopsill.search import scan as production_scan  # noqa: E402
from loopsill.selection import interpret, source_clock  # noqa: E402
from loopsill.server import ProjectionServer  # noqa: E402
from loopsill.source import decode_capture  # noqa: E402
from loopsill.workbench import Workbench  # noqa: E402
from loopsill.y4m import Video, encode_y4m  # noqa: E402

OUT = HERE / "results"
OUT.mkdir(exist_ok=True)

FOCUSES = {"balanced": (1, 1), "picture": (3, 1), "sound": (1, 3)}
R_CUTOFFS = [8, 12, 16, 24, 32, 48, 64, 96, 120]
R_SWEEP = 160
TIMING_REPEATS = 7


# ---------------------------------------------------------------------------
# 材料构造
# ---------------------------------------------------------------------------

def _y_plane(width, height, value_at):
    plane = bytearray(width * height)
    for y in range(height):
        for x in range(width):
            plane[y * width + x] = max(0, min(255, value_at(x, y)))
    return bytes(plane)


def build_split_priority():
    """画面在 d=-18 处有唯一零差对 (42,109)；拾音在 d=+22 处有唯一复制段。"""
    w, h, n, sr = 128, 72, 200, 24000
    marker = {42, 109}
    frames = []
    for i in range(n):
        tag = 170 if i in marker else (30 if i % 2 == 0 else 150)
        y = _y_plane(w, h, lambda x, yy, tag=tag: 24 + (x * 28) // w + (yy * 12) // h + tag)
        chroma = bytes([128]) * (w * h // 4)
        frames.append(y + chroma + chroma)
    video = Video(w, h, Fraction(24, 1), tuple(frames))
    pic = encode_y4m(video, frames)

    pcm = [0] * (n * 1000)
    state = 20240104
    for i in range(len(pcm)):  # 确定性 LCG 背景噪声
        state = (state * 1103515245 + 12345) & 0x7FFFFFFF
        pcm[i] = -14000 + state % 28001
    motif = [round(12000 * math.sin(2 * math.pi * i / 240)) for i in range(240)]
    for i, value in enumerate(motif):  # d=+22 的头/尾 10ms 窗口复制同一 motif
        pcm[82000 + i] = value       # post = (60+22)*1000
        pcm[149760 + i] = value      # pre-240 = (128+22)*1000-240
    # 把画面最优 d=-18 的两个声窗刻意做成「强而不同」的素材，
    # 保证拾音权重不会因为背景噪声偶然偏低而倒向画面极值。
    for i in range(240):
        pcm[42000 + i] = round(22000 * math.sin(2 * math.pi * 100 * i / 240))   # 头窗 100Hz
        pcm[109760 + i] = round(22000 * math.sin(2 * math.pi * 150 * i / 240))  # 尾窗 150Hz
    audio = Audio(sr, 1, array("h", pcm))
    sound = encode_wav(audio)
    cap = decode_capture(pic, sound)
    raw = {"start": 60, "end": 128, "overlap": 4, "offset": 0}
    return {"name": "split-priority", "label": "双优先项分离核对材料",
            "capture": cap, "bases": [("base", raw)], "upload": (pic, sound)}


def build_tie_grid():
    """视频 8 格周期、音频 8000 样本周期；δ 相差 8 的候选读数逐位相同。"""
    w, h, n, sr = 128, 72, 96, 24000
    tags = [10, 40, 80, 120, 90, 60, 30, 20]
    frames = []
    for i in range(n):
        tag = tags[i % 8]
        y = _y_plane(w, h, lambda x, yy, tag=tag: 24 + (x * 28) // w + (yy * 12) // h + tag)
        chroma = bytes([128]) * (w * h // 4)
        frames.append(y + chroma + chroma)
    video = Video(w, h, Fraction(24, 1), tuple(frames))
    pic = encode_y4m(video, frames)

    period = []
    for i in range(8000):
        phase = (i % 8000) / 8000
        click = 3000 * (1 - phase * 40) if phase < 1 / 40 else 0
        period.append(round(9000 * math.sin(2 * math.pi * 150 * i / sr) + click))
    audio = Audio(sr, 1, array("h", period * 12))
    sound = encode_wav(audio)
    cap = decode_capture(pic, sound)
    bases = [
        ("base-24-72", {"start": 24, "end": 72, "overlap": 4, "offset": 0}),
        ("base-25-73", {"start": 25, "end": 73, "overlap": 4, "offset": 0}),
    ]
    return {"name": "tie-grid", "label": "精确同分顺序材料",
            "capture": cap, "bases": bases, "upload": (pic, sound)}


def build_materials():
    materials = []
    for kind, name in [("pendulum", "pendulum"), ("counterbeat", "counterbeat")]:
        pic, sound, artwork = demo_capture(kind)
        cap = decode_capture(pic, sound)
        bases = [("suggested", dict(artwork))]
        if kind == "counterbeat":
            walk = dict(artwork, start=0, end=56)
            bases.append(("walk-0-56", walk))
        materials.append({"name": name, "label": kind, "capture": cap,
                          "bases": bases, "upload": (pic, sound)})
    materials.append(build_split_priority())
    materials.append(build_tie_grid())
    return materials


# ---------------------------------------------------------------------------
# 参考枚举（生产路径）与排序
# ---------------------------------------------------------------------------

def cost_of(luma, ac, focus):
    pw, sw = FOCUSES[focus]
    return (pw * luma + sw * ac) / (pw + sw)


def reference_sweep(cap, raw, radius):
    """与 loopsill.search.scan 同一循环体，但不设半径上限、返回全部行。"""
    rows, omitted = [], []
    for delta in range(-radius, radius + 1):
        payload = dict(raw)
        payload.update(start=raw["start"] + delta, end=raw["end"] + delta)
        try:
            selection = interpret(cap, payload)
        except MediaError as exc:
            omitted.append({"delta": delta, "reason": str(exc)})
            continue
        evidence = measure(cap, selection)
        ac = max((c["jump"] + c["window_rms"]) / 2 for c in evidence["channels"])
        rows.append({
            "delta": delta,
            "selection": selection.record(),
            "luma": evidence["luma"],
            "channels": evidence["channels"],
            "audio_cost": ac,
            "first_sample": evidence["first_sample"],
            "end_sample": evidence["end_sample"],
            "window_samples": evidence["window_samples"],
        })
    return rows, omitted


def ordered_deltas(rows, focus, radius=None):
    pool = rows if radius is None else [r for r in rows if abs(r["delta"]) <= radius]
    return sorted(pool, key=lambda r: (cost_of(r["luma"], r["audio_cost"], focus),
                                       abs(r["delta"]), r["delta"]))


def winner_view(ordered, focus, radius):
    top = ordered[:8]
    w = ordered[0]
    return {
        "radius": radius,
        "winner_delta": w["delta"],
        "winner_selection": [w["selection"]["start"], w["selection"]["end"]],
        "winner_cost": cost_of(w["luma"], w["audio_cost"], focus),
        "top8_delta": [r["delta"] for r in top],
        "top8_cost": [cost_of(r["luma"], r["audio_cost"], focus) for r in top],
    }


def tie_groups(rows, focus):
    groups = defaultdict(list)
    for r in rows:
        groups[cost_of(r["luma"], r["audio_cost"], focus)].append(r["delta"])
    return [{"cost": cost, "deltas": sorted(ds)}
            for cost, ds in groups.items() if len(ds) > 1]


def extrema(rows, radius=None):
    pool = rows if radius is None else [r for r in rows if abs(r["delta"]) <= radius]
    bl = min(pool, key=lambda r: (r["luma"], abs(r["delta"]), r["delta"]))
    ba = min(pool, key=lambda r: (r["audio_cost"], abs(r["delta"]), r["delta"]))
    return {
        "luma": {"delta": bl["delta"], "value": bl["luma"],
                 "abs_selection": [bl["selection"]["start"], bl["selection"]["end"]]},
        "audio": {"delta": ba["delta"], "value": ba["audio_cost"],
                  "abs_selection": [ba["selection"]["start"], ba["selection"]["end"]]},
    }


# ---------------------------------------------------------------------------
# 合并计算引擎（方向 B 原型；数值必须与参考逐位一致）
# ---------------------------------------------------------------------------

def merged_sweep(cap, raw, radius):
    """时钟/采样索引只建一次；整数累加复刻 metrics 的运算顺序。"""
    video, audio = cap.video, cap.audio
    clock = source_clock(cap, raw["offset"])
    w, h = video.width, video.height
    stride = max(1, min(w, h) // 64)
    indices = [y * w + x for y in range(0, h, stride) for x in range(0, w, stride)]
    chans, sr, pcm = audio.channels, audio.sample_rate, audio.pcm
    width_base = sr // 100
    rows, omitted = [], []
    for delta in range(-radius, radius + 1):
        payload = dict(raw)
        payload.update(start=raw["start"] + delta, end=raw["end"] + delta)
        try:
            selection = interpret(cap, payload)
        except MediaError:
            omitted.append(delta)
            continue
        first_frame, last_frame = selection.start, selection.end - 1
        start_sample = clock.sample(selection.start)
        end_sample = clock.sample(selection.end)
        width = min(width_base, end_sample - start_sample)
        # 亮度：整数 SAD，遍历顺序与 picture.luma_difference 完全一致
        first_bytes, last_bytes = video.frames[first_frame], video.frames[last_frame]
        sad = 0
        for idx in indices:
            sad += abs(last_bytes[idx] - first_bytes[idx])
        luma = sad / (255 * len(indices))
        # 声画边缘：逐声道、同顺序整数平方和
        channels = []
        for ch in range(chans):
            jump = abs(pcm[(end_sample - 1) * chans + ch]
                        - pcm[start_sample * chans + ch]) / 65535
            total = 0
            for i in range(width):
                d = (pcm[(end_sample - width + i) * chans + ch]
                     - pcm[(start_sample + i) * chans + ch])
                total += d * d
            rms = math.sqrt(total / width) / 65535
            channels.append({"jump": jump, "window_rms": rms})
        ac = max((c["jump"] + c["window_rms"]) / 2 for c in channels)
        rows.append({"delta": delta, "luma": luma, "channels": channels,
                     "audio_cost": ac, "first_sample": start_sample,
                     "end_sample": end_sample, "window_samples": width})
    return rows, omitted


def compare_engines(ref_rows, merged_rows):
    ref = {r["delta"]: r for r in ref_rows}
    mer = {r["delta"]: r for r in merged_rows}
    mismatches = []
    if set(ref) != set(mer):
        mismatches.append(f"delta 集合不同: {sorted(set(ref) ^ set(mer))}")
    for d in sorted(set(ref) & set(mer)):
        a, b = ref[d], mer[d]
        if a["luma"] != b["luma"]:
            mismatches.append(f"d={d} luma {a['luma']!r} != {b['luma']!r}")
        if a["audio_cost"] != b["audio_cost"]:
            mismatches.append(f"d={d} ac {a['audio_cost']!r} != {b['audio_cost']!r}")
        for k, (ca, cb) in enumerate(zip(a["channels"], b["channels"])):
            if ca["jump"] != cb["jump"] or ca["window_rms"] != cb["window_rms"]:
                mismatches.append(f"d={d} ch{k} 读数不一致")
    rank_ok = True
    rank_detail = {}
    for focus in FOCUSES:
        ro = [r["delta"] for r in ordered_deltas(ref_rows, focus)]
        mo = [r["delta"] for r in ordered_deltas(merged_rows, focus)]
        rank_detail[focus] = (ro == mo)
        rank_ok &= ro == mo
    return {"bitwise_readings_equal": not mismatches,
            "ranking_equal_all_focus": rank_ok,
            "ranking_equal_by_focus": rank_detail,
            "mismatches": mismatches[:20]}


# ---------------------------------------------------------------------------
# 精细搜索探针（测量原型，不进入产品代码）
# ---------------------------------------------------------------------------

def fine_audio_curve(cap, raw, center_delta, span=64):
    """以样本为单位整体平移接缝锚点 φ，复测 audio_edge（帧亮度不变，可合并）。"""
    sel = interpret(cap, dict(raw, start=raw["start"] + center_delta,
                              end=raw["end"] + center_delta))
    clock = source_clock(cap, raw["offset"])
    post0 = clock.sample(sel.start)
    pre0 = clock.sample(sel.end)
    width = min(cap.audio.sample_rate // 100, pre0 - post0)
    curve = []
    for phi in range(-span, span + 1):
        ev_ch = audio_edge(cap.audio, pre0 + phi, post0 + phi, width)
        ac = max((c["jump"] + c["window_rms"]) / 2 for c in ev_ch)
        curve.append({"phi": phi, "audio_cost": ac})
    best = min(curve, key=lambda p: (p["audio_cost"], abs(p["phi"]), p["phi"]))
    base = next(p for p in curve if p["phi"] == 0)
    return {"center_delta": center_delta, "width": width, "curve": curve,
            "best_phi": best["phi"], "best_cost": best["audio_cost"],
            "phi0_cost": base["audio_cost"],
            "improvement": base["audio_cost"] - best["audio_cost"]}


def fine_luma_curve(cap, raw, center_delta, steps=8):
    """亚格（τ=k/steps）平移端点帧，测亮度差曲线与单次插值开销。"""
    video = cap.video
    w, h = video.width, video.height
    stride = max(1, min(w, h) // 64)
    idx = [y * w + x for y in range(0, h, stride) for x in range(0, w, stride)]
    head_i = raw["start"] + center_delta
    tail_i = raw["end"] + center_delta - 1
    curves = []
    t0 = time.perf_counter()
    for k in range(steps):
        # 头端点在 head_i / head_i+1 间；尾端点在 tail_i / tail_i+1 间
        ha, hb = video.frames[head_i], video.frames[head_i + 1]
        ta, tb = video.frames[tail_i], video.frames[tail_i + 1]
        sad = 0
        for j in idx:
            hv = (2 * (ha[j] * (steps - k) + hb[j] * k) + steps) // (2 * steps)
            tv = (2 * (ta[j] * (steps - k) + tb[j] * k) + steps) // (2 * steps)
            sad += abs(tv - hv)
        curves.append({"tau": k / steps, "luma": sad / (255 * len(idx))})
    elapsed = time.perf_counter() - t0
    best = min(curves, key=lambda p: (p["luma"], p["tau"]))
    return {"center_delta": center_delta, "steps": steps, "curve": curves,
            "best_tau": best["tau"], "best_luma": best["luma"],
            "tau0_luma": curves[0]["luma"],
            "elapsed_s_for_full_curve": elapsed,
            "per_tau_ms": elapsed * 1000 / steps}


# ---------------------------------------------------------------------------
# 计时
# ---------------------------------------------------------------------------

def bench(fn, repeats=TIMING_REPEATS):
    fn()  # 预热
    samples = []
    for _ in range(repeats):
        t0 = time.perf_counter()
        fn()
        samples.append(time.perf_counter() - t0)
    samples.sort()
    return {"min_s": samples[0], "median_s": samples[len(samples) // 2],
            "mean_s": sum(samples) / len(samples), "repeats": repeats}


def timing_stage(materials, analysis):
    timing = {"in_process": [], "breakdown": {}, "scale_microbench": {}, "demo_build": {}}
    for mat in materials:
        cap = mat["capture"]
        for base_name, raw in mat["bases"]:
            for radius in (8, 24, 48, 96, 120):
                ref_rows, _ = reference_sweep(cap, raw, radius)

                def naive_one(radius=radius, focus="balanced"):
                    rows, _ = reference_sweep(cap, raw, radius)
                    ordered_deltas(rows, focus)
                    return rows

                def merged_three(radius=radius):
                    rows, _ = merged_sweep(cap, raw, radius)
                    return {f: [r["delta"] for r in ordered_deltas(rows, f)] for f in FOCUSES}

                timing["in_process"].append({
                    "material": mat["name"], "base": base_name, "radius": radius,
                    "eligible": len(ref_rows),
                    "naive_one_focus": bench(naive_one),
                    "merged_three_focus": bench(merged_three),
                })
            # 生产函数真实调用（R=8/24 受 MAX_SCAN_RADIUS 约束）
            sel0 = interpret(cap, raw)
            for radius in (8, 24):
                timing["in_process"].append({
                    "material": mat["name"], "base": base_name, "radius": radius,
                    "production_scan_balanced": bench(
                        lambda sel0=sel0, radius=radius, cap=cap:
                        production_scan(cap, sel0, radius, "balanced")),
                })

    # 读数分项耗时（split-priority 基底，R=120）
    mat = next(m for m in materials if m["name"] == "split-priority")
    cap, raw = mat["capture"], mat["bases"][0][1]
    rows, _ = reference_sweep(cap, raw, 120)
    clock = source_clock(cap, raw["offset"])
    t_luma = t_audio = t_clock = 0.0
    for r in rows:
        sel = interpret(cap, dict(raw, start=r["selection"]["start"], end=r["selection"]["end"]))
        t0 = time.perf_counter()
        ss, es = clock.sample(sel.start), clock.sample(sel.end)
        t_clock += time.perf_counter() - t0
        t0 = time.perf_counter()
        luma_difference(cap.video.frames[sel.end - 1], cap.video.frames[sel.start],
                        cap.video.width, cap.video.height)
        t_luma += time.perf_counter() - t0
        width = min(cap.audio.sample_rate // 100, es - ss)
        t0 = time.perf_counter()
        audio_edge(cap.audio, es, ss, width)
        t_audio += time.perf_counter() - t0
    n = len(rows)
    timing["breakdown"]["split_priority_R120"] = {
        "candidates": n,
        "clock_total_ms": t_clock * 1000, "luma_total_ms": t_luma * 1000,
        "audio_total_ms": t_audio * 1000,
        "clock_per_candidate_us": t_clock * 1e6 / n,
        "luma_per_candidate_us": t_luma * 1e6 / n,
        "audio_per_candidate_us": t_audio * 1e6 / n,
        "luma_share": t_luma / (t_luma + t_audio + t_clock),
        "audio_share": t_audio / (t_luma + t_audio + t_clock),
        "clock_share": t_clock / (t_luma + t_audio + t_clock),
    }

    # 上限尺寸微基准：640x360 + 48kHz 立体声（采样点数受 stride 自适应封顶）
    big_video = Video(640, 360, Fraction(24, 1),
                      tuple(bytes((i * 37 + x) & 255 for x in range(640 * 360))
                            for i in range(40)))
    big_audio = Audio(48000, 2, array("h", [0] * (40 * 2000 * 2)))
    idx = [y * 640 + x for y in range(0, 360, max(1, 360 // 64))
           for x in range(0, 640, max(1, 360 // 64))]
    def big_luma_once():
        a, b = big_video.frames[10], big_video.frames[14]
        total = 0
        for j in idx:
            total += abs(a[j] - b[j])
        return total / (255 * len(idx))
    def big_audio_once():
        return audio_edge(big_audio, 20000, 10000, 480)
    timing["scale_microbench"]["640x360_48k_stereo"] = {
        "sampled_pixels": len(idx),
        "luma_one_us": bench(big_luma_once, repeats=21)["median_s"] * 1e6,
        "audio_one_ms": bench(big_audio_once, repeats=21)["median_s"] * 1000,
        "est_scan_R24_ms": (bench(big_luma_once, repeats=21)["median_s"]
                            + bench(big_audio_once, repeats=21)["median_s"]) * 49 * 1000,
        "est_scan_R120_ms": (bench(big_luma_once, repeats=21)["median_s"]
                             + bench(big_audio_once, repeats=21)["median_s"]) * 241 * 1000,
    }

    for kind in ("pendulum", "counterbeat"):
        timing["demo_build"][kind] = bench(lambda k=kind: demo_capture(k), repeats=5)
    return timing


def http_stage(materials):
    """起真实服务，测首屏链路与 scan 端到端等待（临时数据目录，用完即删）。"""
    result = {"chain": [], "scan": [], "cap_reject_R25": None}
    with tempfile.TemporaryDirectory(prefix="r010-http-") as root:
        app = Workbench(root)
        server = ProjectionServer(("127.0.0.1", 0), app)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}"

        def call(method, path, body=None, raw=None, ctype="application/json"):
            data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
            req = urllib.request.Request(base + path, data=data, method=method,
                                         headers={"Content-Type": ctype} if data is not None else {})
            t0 = time.perf_counter()
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    payload = resp.read()
                    status = resp.status
            except urllib.error.HTTPError as exc:  # noqa: F401
                payload = exc.read()
                status = exc.code
            dt = time.perf_counter() - t0
            return status, payload, dt

        try:
            for path in ("/", "/static/main.js", "/api/captures"):
                st, _, dt = call("GET", path)
                result["chain"].append({"step": f"GET {path}", "status": st, "ms": dt * 1000})
            ids = {}
            for kind in ("pendulum", "counterbeat"):
                st, payload, dt = call("POST", f"/api/demos/{kind}", body={})
                item = json.loads(payload)
                ids[kind] = item["id"]
                result["chain"].append({"step": f"POST /api/demos/{kind}", "status": st, "ms": dt * 1000})
            st, payload, dt = call("GET", "/api/captures")
            result["chain"].append({"step": "GET /api/captures(注册后)", "status": st, "ms": dt * 1000})
            for kind, cid in ids.items():
                st, _, dt = call("GET", f"/api/captures/{cid}")
                result["chain"].append({"step": f"GET /api/captures/{{id}} {kind}", "status": st, "ms": dt * 1000})

            split = next(m for m in materials if m["name"] == "split-priority")
            pic, sound = split["upload"]
            upload = struct.pack(">I", len(pic)) + pic + sound
            st, payload, dt = call("POST", "/api/captures?label=split-priority",
                                   raw=upload, ctype="application/octet-stream")
            split_id = json.loads(payload)["id"]
            result["chain"].append({"step": "POST /api/captures split-priority", "status": st, "ms": dt * 1000})
            ids["split-priority"] = split_id

            scan_targets = [
                ("pendulum", ids["pendulum"], next(m for m in materials if m["name"] == "pendulum")["bases"][0][1]),
                ("counterbeat", ids["counterbeat"],
                 next(m for m in materials if m["name"] == "counterbeat")["bases"][0][1]),
                ("counterbeat-walk", ids["counterbeat"],
                 next(m for m in materials if m["name"] == "counterbeat")["bases"][1][1]),
                ("split-priority", split_id, split["bases"][0][1]),
                ("tie-grid", None, None),
            ]
            # tie-grid 也登记上传
            tie = next(m for m in materials if m["name"] == "tie-grid")
            tpic, tsnd = tie["upload"]
            st, payload, _ = call("POST", "/api/captures?label=tie-grid",
                                   raw=struct.pack(">I", len(tpic)) + tpic + tsnd,
                                   ctype="application/octet-stream")
            ids["tie-grid"] = json.loads(payload)["id"]
            scan_targets[-1] = ("tie-grid", ids["tie-grid"], tie["bases"][0][1])

            for name, cid, raw in scan_targets:
                for radius in (8, 24):
                    for focus in ("balanced", "picture", "sound"):
                        body = {"selection": raw, "radius": radius, "focus": focus}
                        # 预热一次（解码缓存），再测 5 次
                        call("POST", f"/api/captures/{cid}/scan", body=body)
                        dts = []
                        for _ in range(5):
                            _, payload, dt = call("POST", f"/api/captures/{cid}/scan", body=body)
                            dts.append(dt * 1000)
                        parsed = json.loads(payload)
                        result["scan"].append({
                            "material": name, "radius": radius, "focus": focus,
                            "eligible": parsed["eligible"], "omitted": parsed["omitted"],
                            "winner_delta": parsed["rows"][0]["delta"],
                            "winner_selection": parsed["rows"][0]["selection"],
                            "ms_min": min(dts), "ms_median": sorted(dts)[2], "ms_max": max(dts),
                        })
            # 当前上限 R=25 必须被拒（400）
            st, payload, dt = call("POST", f"/api/captures/{ids['pendulum']}/scan",
                                   body={"selection": next(m for m in materials if m["name"] == "pendulum")["bases"][0][1],
                                         "radius": 25, "focus": "balanced"})
            result["cap_reject_R25"] = {"status": st, "body": json.loads(payload), "ms": dt * 1000}
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
    return result


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def main():
    materials = build_materials()
    report = {"environment": {"python": sys.version.split()[0], "platform": platform.platform(),
                              "machine": platform.machine()},
              "r_sweep": R_SWEEP, "r_cutoffs": R_CUTOFFS,
              "focus_weights": FOCUSES, "materials": []}
    csv_lines = ["material,base,delta,luma,jump0,rms0,jump1,rms1,audio_cost,cost_balanced,cost_picture,cost_sound"]
    checks = []

    for mat in materials:
        cap = mat["capture"]
        mat_report = {"name": mat["name"], "label": mat["label"],
                      "width": cap.video.width, "height": cap.video.height,
                      "fps": [cap.video.rate.numerator, cap.video.rate.denominator],
                      "frame_count": len(cap.video.frames), "sample_rate": cap.audio.sample_rate,
                      "channels": cap.audio.channels, "sample_count": cap.audio.frames,
                      "bases": []}
        for base_name, raw in mat["bases"]:
            ref_rows, omitted = reference_sweep(cap, raw, R_SWEEP)
            # 第二次独立枚举，验证可复现
            ref_rows_2, _ = reference_sweep(cap, raw, R_SWEEP)
            repeatable = json.dumps(ref_rows, sort_keys=True) == json.dumps(ref_rows_2, sort_keys=True)
            checks.append(f"{mat['name']}/{base_name} 重复枚举一致: {repeatable}")

            merged_rows, merged_omitted = merged_sweep(cap, raw, R_SWEEP)
            equiv = compare_engines(ref_rows, merged_rows)
            checks.append(f"{mat['name']}/{base_name} 双引擎逐位一致: "
                          f"{equiv['bitwise_readings_equal'] and equiv['ranking_equal_all_focus']}")
            if not (equiv["bitwise_readings_equal"] and equiv["ranking_equal_all_focus"]):
                print("EQUIV FAIL", mat["name"], base_name, equiv["mismatches"])

            # 生产 scan 交叉核对（R=8/24）
            sel0 = interpret(cap, raw)
            prod_checks = []
            for radius in (8, 24):
                for focus in FOCUSES:
                    prod = production_scan(cap, sel0, radius, focus)
                    ref_order = ordered_deltas(ref_rows, focus, radius)
                    ref_top8 = [r["delta"] for r in ref_order[:8]]
                    prod_top8 = [r["delta"] for r in prod["rows"]]
                    ok = prod_top8 == ref_top8
                    prod_checks.append({"radius": radius, "focus": focus, "match": ok,
                                       "production_top8": prod_top8, "reference_top8": ref_top8,
                                       "eligible": prod["eligible"], "omitted": prod["omitted"]})
                    if not ok:
                        checks.append(f"生产 scan 交叉核对失败 {mat['name']}/{base_name} R{radius} {focus}")

            legal_ds = [r["delta"] for r in ref_rows]
            base_report = {
                "base": base_name, "raw": raw,
                "eligible_count": len(ref_rows),
                "omitted_in_sweep": len(omitted),
                "legal_delta_range": [min(legal_ds), max(legal_ds)] if legal_ds else None,
                "repeatable_second_pass": repeatable,
                "engine_equivalence": equiv,
                "production_crosscheck": prod_checks,
                "extrema_full": extrema(ref_rows),
                "tie_groups_full": {f: tie_groups(ref_rows, f) for f in FOCUSES},
                "cutoffs": {},
            }
            for radius in R_CUTOFFS + ["full"]:
                key = "full" if radius == "full" else radius
                cutoff_rows = ref_rows if radius == "full" else [r for r in ref_rows if abs(r["delta"]) <= radius]
                cutoff = {"eligible_in_cutoff": len(cutoff_rows),
                          "extrema": extrema(ref_rows, None if radius == "full" else radius),
                          "focus": {}}
                for focus in FOCUSES:
                    ordered = ordered_deltas(ref_rows, focus, None if radius == "full" else radius)
                    cutoff["focus"][focus] = winner_view(ordered, focus, key)
                base_report["cutoffs"][str(key)] = cutoff

            # 全量候选写 CSV
            for r in sorted(ref_rows, key=lambda x: x["delta"]):
                ch = r["channels"]
                j0, r0 = ch[0]["jump"], ch[0]["window_rms"]
                j1, r1 = (ch[1]["jump"], ch[1]["window_rms"]) if len(ch) > 1 else ("", "")
                csv_lines.append(",".join(map(str, [
                    mat["name"], base_name, r["delta"], f"{r['luma']:.12f}",
                    f"{j0:.12f}", f"{r0:.12f}",
                    f"{j1:.12f}" if j1 != "" else "", f"{r1:.12f}" if r1 != "" else "",
                    f"{r['audio_cost']:.12f}",
                    f"{cost_of(r['luma'], r['audio_cost'], 'balanced'):.12f}",
                    f"{cost_of(r['luma'], r['audio_cost'], 'picture'):.12f}",
                    f"{cost_of(r['luma'], r['audio_cost'], 'sound'):.12f}"])))
            mat_report["bases"].append(base_report)
        report["materials"].append(mat_report)

    # 核对材料的分离性质自检：画面优先必须落在 d=-18，拾音优先必须落在 d=+22
    separation = {}
    sp_mat = next(m for m in materials if m["name"] == "split-priority")
    sp_rows, _ = reference_sweep(sp_mat["capture"], sp_mat["bases"][0][1], R_SWEEP)
    sp_order = {f: [r["delta"] for r in ordered_deltas(sp_rows, f)] for f in FOCUSES}
    sp_cost = {f: {r["delta"]: cost_of(r["luma"], r["audio_cost"], f) for r in sp_rows}
               for f in FOCUSES}
    sp_sorted_pic = sorted(sp_cost["picture"].values())
    sp_sorted_snd = sorted(sp_cost["sound"].values())
    sep = {
        "picture_winner": sp_order["picture"][0], "sound_winner": sp_order["sound"][0],
        "balanced_winner": sp_order["balanced"][0],
        "picture_target": -18, "sound_target": 22,
        "picture_margin_second_minus_winner": sp_sorted_pic[1] - sp_sorted_pic[0],
        "sound_margin_second_minus_winner": sp_sorted_snd[1] - sp_sorted_snd[0],
        "r24_picture_winner": [r["delta"] for r in ordered_deltas(sp_rows, "picture", 24)][0],
        "r24_sound_winner": [r["delta"] for r in ordered_deltas(sp_rows, "sound", 24)][0],
    }
    sep["separated"] = (sep["picture_winner"] == -18 and sep["sound_winner"] == 22
                        and sep["picture_winner"] != sep["sound_winner"]
                        and sep["r24_picture_winner"] == -18 and sep["r24_sound_winner"] == 22)
    separation["split_priority"] = sep
    checks.append(f"split-priority 优先项分离: {sep['separated']} "
                  f"(picture d={sep['picture_winner']}, sound d={sep['sound_winner']}, "
                  f"R24: p={sep['r24_picture_winner']}/s={sep['r24_sound_winner']})")

    # 真实演示材料上的自然分离（pendulum：画面 d=8 / 拾音 d=9）
    pd_mat = next(m for m in materials if m["name"] == "pendulum")
    pd_rows, _ = reference_sweep(pd_mat["capture"], pd_mat["bases"][0][1], R_SWEEP)
    pd_order = {f: [r["delta"] for r in ordered_deltas(pd_rows, f)] for f in FOCUSES}
    separation["pendulum_natural"] = {f: pd_order[f][0] for f in FOCUSES}
    separation["pendulum_natural_separated"] = pd_order["picture"][0] != pd_order["sound"][0]
    checks.append(f"pendulum 自然分离: picture d={pd_order['picture'][0]} / "
                  f"sound d={pd_order['sound'][0]} / balanced d={pd_order['balanced'][0]}")
    report["separation_check"] = separation

    # 基底平移核对：split-priority 与 tie-grid 增加第二基底已在材料里；
    # 这里显式产出绝对选区映射。
    translation = []
    sp = next(m for m in report["materials"] if m["name"] == "split-priority")
    b1 = sp["bases"][0]
    translation.append({
        "material": "split-priority",
        "picture_target": {"base1_delta": -18, "abs_selection": [42, 110],
                           "base2_present": False,
                           "note": "该材料只建一个基底；绝对坐标以 selection 字段为准"},
        "sound_target": {"base1_delta": 22, "abs_selection": [82, 150]},
    })
    tg = next(m for m in report["materials"] if m["name"] == "tie-grid")
    t1, t2 = tg["bases"][0], tg["bases"][1]
    for focus in FOCUSES:
        w1 = t1["cutoffs"]["full"]["focus"][focus]["winner_selection"]
        w2 = t2["cutoffs"]["full"]["focus"][focus]["winner_selection"]
        d1 = t1["cutoffs"]["full"]["focus"][focus]["winner_delta"]
        d2 = t2["cutoffs"]["full"]["focus"][focus]["winner_delta"]
        translation.append({"material": "tie-grid", "focus": focus,
                            "base1": {"raw": t1["raw"], "delta": d1, "selection": w1},
                            "base2": {"raw": t2["raw"], "delta": d2, "selection": w2},
                            "same_absolute_selection": w1 == w2,
                            "delta_label_shift": d2 - d1})
    report["base_translation"] = translation

    # 精细搜索探针
    fine = {}
    fine_timings = {}
    pend = next(m for m in materials if m["name"] == "pendulum")
    pend_cap = pend["capture"]
    pend_raw = pend["bases"][0][1]
    fine["pendulum_picture_winner_d8_audio_curve"] = fine_audio_curve(pend_cap, pend_raw, 8, 48)
    fine["pendulum_sound_winner_d9_audio_curve"] = fine_audio_curve(pend_cap, pend_raw, 9, 48)
    fl = fine_luma_curve(pend_cap, pend_raw, 8)
    fine_timings["pendulum_d8_luma_subframe"] = {"elapsed_s": fl.pop("elapsed_s_for_full_curve"),
                                                 "per_tau_ms": fl.pop("per_tau_ms")}
    fine["pendulum_d8_luma_subframe"] = fl
    sp_mat = next(m for m in materials if m["name"] == "split-priority")
    sp_cap, sp_raw = sp_mat["capture"], sp_mat["bases"][0][1]
    fine["split_picture_d-18_audio_curve"] = fine_audio_curve(sp_cap, sp_raw, -18, 32)
    fine["split_sound_d22_audio_curve"] = fine_audio_curve(sp_cap, sp_raw, 22, 32)
    fl = fine_luma_curve(sp_cap, sp_raw, -18)
    fine_timings["split_picture_d-18_luma_subframe"] = {"elapsed_s": fl.pop("elapsed_s_for_full_curve"),
                                                          "per_tau_ms": fl.pop("per_tau_ms")}
    fine["split_picture_d-18_luma_subframe"] = fl
    fl = fine_luma_curve(sp_cap, sp_raw, 22)
    fine_timings["split_sound_d22_luma_subframe"] = {"elapsed_s": fl.pop("elapsed_s_for_full_curve"),
                                                      "per_tau_ms": fl.pop("per_tau_ms")}
    fine["split_sound_d22_luma_subframe"] = fl
    report["fine_probes"] = fine

    # 计时与 HTTP
    print("[stage] timing ...", flush=True)
    timing = timing_stage(materials, report)
    timing["fine_curves"] = fine_timings
    print("[stage] http ...", flush=True)
    http = http_stage(materials)
    report["timing"] = timing
    report["http"] = http

    (OUT / "summary.json").write_text(json.dumps(report, ensure_ascii=False, indent=1, sort_keys=False))
    (OUT / "candidate-table.csv").write_text("\n".join(csv_lines) + "\n", encoding="utf-8")
    (OUT / "timing.json").write_text(json.dumps(timing, ensure_ascii=False, indent=1))
    (OUT / "http-timing.json").write_text(json.dumps(http, ensure_ascii=False, indent=1))

    # 控制台摘要
    print("\n=== 核对 ===")
    for c in checks:
        print(" ", c)
    print("\n=== 全法律范围胜出者（R=full）===")
    for mat in report["materials"]:
        for b in mat["bases"]:
            line = [f"{mat['name']}/{b['base']} eligible={b['eligible_count']} "
                    f"range={b['legal_delta_range']}"]
            for focus in FOCUSES:
                w = b["cutoffs"]["full"]["focus"][focus]
                line.append(f"{focus}:d={w['winner_delta']}@{w['winner_selection']}")
            e = b["extrema_full"]
            line.append(f"lumaMin d={e['luma']['delta']}({e['luma']['value']:.6f}) "
                       f"audioMin d={e['audio']['delta']}({e['audio']['value']:.6f})")
            print("  " + " | ".join(line))
    print("\n=== R 切点：split-priority 胜出 δ ===")
    spb = sp["bases"][0]
    for key in R_CUTOFFS + ["full"]:
        seg = []
        for focus in FOCUSES:
            w = spb["cutoffs"][str(key)]["focus"][focus]
            seg.append(f"{focus}={w['winner_delta']}")
        print(f"  R={key:>4}: " + " ".join(seg))
    print("\n=== HTTP scan 中位等待(ms) ===")
    for row in http["scan"]:
        print(f"  {row['material']:<18} R{row['radius']:<2} {row['focus']:<9} "
              f"med={row['ms_median']:7.2f} min={row['ms_min']:7.2f} winner=d{row['winner_delta']}")
    print(f"  R25 拒绝: status={http['cap_reject_R25']['status']}")

    failed = any("失败" in c or "False" in c for c in checks)
    print("\nRESULT:", "ALL CHECKS PASSED" if not failed else "CHECK FAILURE")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
