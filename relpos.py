"""
相對位置約束：長方形框 + 框內的圓。改框的寬、高時，圓依規則跟著移動（老師的「長方形裡 4 個圈」例子）

兩種規則（--mode）：
  offset：每個圓與「最近的兩條邊」保持固定距離 → 框變小時，圓貼著各自的角落一起移動
  ratio ：每個圓的位置是框寬、高的固定比例（例如寬度的 20%）→ 框變小時，圓按比例往內移動
兩種規則下，圓的大小都固定不變（加直徑尺寸）。

做法：完全交給 AutoCAD 的參數化約束（求解器是 AutoCAD 自己的），本程式只負責「加哪些約束」：
  框：4 個角點重合、上下邊水平、左右邊垂直、左下角固定、寬 W 與高 H 兩個尺寸
  圓：直徑尺寸、以及「角點 → 圓心」的水平距離與垂直距離各一個
       offset：距離 = 固定數值；ratio：距離 = 運算式（例如 box1W*0.2）
  這樣每個圖元都被完全約束，改 W、H 時 AutoCAD 只有一種解，不會自己決定移動別的東西（整合說明第 5 節地雷 10）

用法（AutoCAD 要先開著；框請先 EXPLODE 成 4 條線）：
  python relpos.py --mode offset          在 AutoCAD 框選框和圓 → 加約束 → 自動試改一次尺寸驗證後復原
  python relpos.py --mode ratio
  python relpos.py --resize box1 150 80   把 box1 這組的寬改 150、高改 80（也可以在操作視窗的「尺寸」清單改 box1W、box1H）
  python relpos.py --selftest             不需要 AutoCAD：檢查找框、規劃與預期位置的計算
完整的自動測試：python relpos_test.py（在新的空白圖檔執行）

⚠ 「兩點之間的尺寸」（DCHORIZONTAL/DCVERTICAL 選兩個點）這種指令寫法尚未在 AutoCAD 實測過，請先跑 relpos_test.py。
"""
import os
import sys
import json
import math
import argparse

import dims as D

MODES = {"offset": "與最近的邊保持固定距離", "ratio": "依框的寬、高按比例"}


# ===================== 兩點之間的尺寸（dims.py 只有單一圖元的尺寸；為了不改原本的檔案，放在這裡）=====================
# 類型 → (中文, AutoCAD 指令)。量的是兩個圖元上各一個點，例如「框的角點 → 圓心」的水平距離
POINT_DIM_KINDS = {
    "horizontal": ("兩點水平距離", "_.DCHORIZONTAL"),
    "vertical":   ("兩點垂直距離", "_.DCVERTICAL"),
    "aligned":    ("兩點直線距離", "_.DCALIGNED"),
}


def measure_points(ga, pa, gb, pb, kind):
    """從圖形量出兩點之間的距離（pa、pb：start / end / center / whole(點)）"""
    from autocad_interface import keypoint
    p, q = keypoint(ga, pa), keypoint(gb, pb)
    if kind == "horizontal":
        return abs(q[0] - p[0])
    if kind == "vertical":
        return abs(q[1] - p[1])
    return math.dist(p, q)


def point_dim_command(ga, pa, gb, pb, kind, name, expr, loc, strategy="osnap"):
    """建立「兩點之間」尺寸約束的 AutoLISP。
    指令的提示順序：第一個約束點 → 第二個約束點 → 尺寸線位置 → 「名字=數值」（建立方式同 dims.dim_command）。
    點的指定方式沿用 autocad_interface._sel：osnap = 先下 _end / _cen 物件鎖點再點在圖元上
    （圓心不在圓周上，必須用這種方式）；exact = 直接給點的座標。⚠ 尚未在 AutoCAD 實測，請先跑 relpos_test.py"""
    from autocad_interface import _sel, _lisp_pt
    cmd = POINT_DIM_KINDS[kind][1]
    a = _sel(ga.get("handle", ""), ga, pa, strategy)
    b = _sel(gb.get("handle", ""), gb, pb, strategy)
    return f'(command "{cmd}" {a} {b} {_lisp_pt(loc)} "{name}={expr}")'


# ===================== 純幾何與規劃（不需要 AutoCAD） =====================
def _size_of(prims):
    xs, ys = [], []
    for g in prims:
        if g["type"] == "line":
            xs += [g["start"][0], g["end"][0]]; ys += [g["start"][1], g["end"][1]]
        elif g["type"] in ("circle", "arc"):
            c, r = g["center"], g["radius"]
            xs += [c[0] - r, c[0] + r]; ys += [c[1] - r, c[1] + r]
        elif g["type"] == "point":
            xs.append(g["position"][0]); ys.append(g["position"][1])
    return max(max(xs) - min(xs), max(ys) - min(ys), 1e-9) if xs else 1.0


def _end_at(g, p):
    """線 g 的哪一端在點 p：'start' 或 'end'"""
    return "start" if math.dist(g["start"], p) <= math.dist(g["end"], p) else "end"


def find_rectangle(prims, tol_rel=1e-6):
    """在圖元中找出由 4 條水平/垂直線組成的長方形（角點要接在一起）。
    有好幾個時，選「裡面圓最多」的，再比面積大的。找不到回傳 None。
    回傳 {"lines": {bottom/top/left/right: 圖元編號}, "corners": {bl/br/tl/tr: [(編號, 端), (編號, 端)]},
          "x0", "y0", "x1", "y1"}"""
    tol = tol_rel * _size_of(prims)
    H, V = [], []
    for i, g in enumerate(prims):
        if g["type"] != "line":
            continue
        (sx, sy), (ex, ey) = g["start"], g["end"]
        if abs(sy - ey) <= tol and abs(sx - ex) > tol:
            H.append((i, (sy + ey) / 2, min(sx, ex), max(sx, ex)))
        elif abs(sx - ex) <= tol and abs(sy - ey) > tol:
            V.append((i, (sx + ex) / 2, min(sy, ey), max(sy, ey)))
    best, best_key = None, None
    for a in range(len(H)):
        for b in range(a + 1, len(H)):
            hb, ht = sorted((H[a], H[b]), key=lambda h: h[1])
            if abs(hb[2] - ht[2]) > tol or abs(hb[3] - ht[3]) > tol:
                continue
            x0, x1, y0, y1 = hb[2], hb[3], hb[1], ht[1]
            if y1 - y0 <= tol:
                continue
            left = [v for v in V if abs(v[1] - x0) <= tol and abs(v[2] - y0) <= tol and abs(v[3] - y1) <= tol]
            right = [v for v in V if abs(v[1] - x1) <= tol and abs(v[2] - y0) <= tol and abs(v[3] - y1) <= tol]
            if not left or not right:
                continue
            rect = {"lines": {"bottom": hb[0], "top": ht[0], "left": left[0][0], "right": right[0][0]},
                    "x0": x0, "y0": y0, "x1": x1, "y1": y1}
            key = (len(circles_inside(prims, rect)), (x1 - x0) * (y1 - y0))
            if best_key is None or key > best_key:
                best, best_key = rect, key
    if best is None:
        return None
    L = best["lines"]
    x0, y0, x1, y1 = best["x0"], best["y0"], best["x1"], best["y1"]
    corner_pts = {"bl": (x0, y0), "br": (x1, y0), "tl": (x0, y1), "tr": (x1, y1)}
    edges = {"bl": ("bottom", "left"), "br": ("bottom", "right"), "tl": ("top", "left"), "tr": ("top", "right")}
    best["corners"] = {k: [(L[e], _end_at(prims[L[e]], corner_pts[k])) for e in edges[k]] for k in corner_pts}
    return best


def circles_inside(prims, rect):
    """圓心在框內（不含邊上）的圓的編號"""
    return [i for i, g in enumerate(prims) if g["type"] == "circle"
            and rect["x0"] < g["center"][0] < rect["x1"] and rect["y0"] < g["center"][1] < rect["y1"]]


def choose_prefix(reg):
    """尺寸名字的前綴：box1、box2…，不和圖檔已有的尺寸名字衝突"""
    import re
    used = {d["name"].lower() for d in reg.get("dims", [])} | {r["prefix"].lower() for r in reg.get("relpos", [])}
    k = 1
    # box1 的尺寸叫 box1W、box1H、box1D1、box1X1、box1Y1…；box10W 不算 box1 的
    while any(re.fullmatch(rf"box{k}([whdxy]\d*)?", n) for n in used):
        k += 1
    return f"box{k}"


def plan(prims, rect, circles, mode, prefix, keep_size=True):
    """產生要加的約束（依套用順序）。回傳 (steps, info)
    steps 每一項：{"kind": 種類, ...}，種類：
      coincident（角點重合）、line_h / line_v（單一條線水平/垂直）、fix（固定一點）、
      dim（單一圖元尺寸，沿用 dims.dim_command）、pdim（兩點之間的尺寸，dims.point_dim_command）
    info：之後驗證、記錄、改尺寸需要的資料"""
    if mode not in MODES:
        raise ValueError(f"mode 必須是 {list(MODES)}")
    L, Cn = rect["lines"], rect["corners"]
    x0, y0, x1, y1 = rect["x0"], rect["y0"], rect["x1"], rect["y1"]
    W, H = x1 - x0, y1 - y0
    wname, hname = f"{prefix}W", f"{prefix}H"
    steps = []
    for k, zh in (("bl", "左下"), ("br", "右下"), ("tl", "左上"), ("tr", "右上")):
        (i, pi), (j, pj) = Cn[k]
        steps.append({"kind": "coincident", "a": (i, pi), "b": (j, pj), "zh": f"框的{zh}角接在一起"})
    steps += [{"kind": "line_h", "line": L["bottom"], "zh": "下邊水平"},
              {"kind": "line_h", "line": L["top"], "zh": "上邊水平"},
              {"kind": "line_v", "line": L["left"], "zh": "左邊垂直"},
              {"kind": "line_v", "line": L["right"], "zh": "右邊垂直"},
              {"kind": "fix", "at": Cn["bl"][0], "zh": "固定框的左下角（改尺寸時它不動）"},
              {"kind": "dim", "line": L["bottom"], "dim": "horizontal", "name": wname, "expr": D.fmt(W),
               "zh": f"框寬 {wname}={D.fmt(W)}"},
              {"kind": "dim", "line": L["left"], "dim": "vertical", "name": hname, "expr": D.fmt(H),
               "zh": f"框高 {hname}={D.fmt(H)}"}]
    info = {"prefix": prefix, "mode": mode, "x0": x0, "y0": y0, "W": W, "H": H,
            "width": wname, "height": hname, "lines": dict(L), "circles": []}
    for n, ci in enumerate(circles, 1):
        g = prims[ci]
        cx, cy, r = g["center"][0], g["center"][1], g["radius"]
        if keep_size:
            steps.append({"kind": "dim", "line": ci, "dim": "diameter", "name": f"{prefix}D{n}",
                          "expr": D.fmt(2 * r), "zh": f"圓 {n} 直徑固定 {D.fmt(2 * r)}"})
        if mode == "offset":
            xref = "left" if cx - x0 <= x1 - cx else "right"
            yref = "bottom" if cy - y0 <= y1 - cy else "top"
        else:
            xref, yref = "left", "bottom"
        xc = Cn["bl" if xref == "left" else "br"][0]          # 在下邊上的角點
        yc = Cn["bl" if yref == "bottom" else "tl"][1]         # 在左邊上的角點
        dx = (cx - x0) if xref == "left" else (x1 - cx)
        dy = (cy - y0) if yref == "bottom" else (y1 - cy)
        if mode == "offset":
            ex, ey = D.fmt(dx), D.fmt(dy)
        else:
            ex, ey = f"{wname}*{dx / W:.10g}", f"{hname}*{dy / H:.10g}"
        xname, yname = f"{prefix}X{n}", f"{prefix}Y{n}"
        cxp = x0 if xref == "left" else x1
        cyp = y0 if yref == "bottom" else y1
        steps.append({"kind": "pdim", "dim": "horizontal", "a": xc, "b": (ci, "center"), "name": xname, "expr": ex,
                      "loc": ((cxp + cx) / 2, cy - 1.8 * r), "zh": f"圓 {n} 到{'左' if xref == 'left' else '右'}邊 {xname}={ex}"})
        steps.append({"kind": "pdim", "dim": "vertical", "a": yc, "b": (ci, "center"), "name": yname, "expr": ey,
                      "loc": (cx - 1.8 * r, (cyp + cy) / 2), "zh": f"圓 {n} 到{'下' if yref == 'bottom' else '上'}邊 {yname}={ey}"})
        info["circles"].append({"index": ci, "n": n, "cx": cx, "cy": cy, "r": r, "xref": xref, "yref": yref,
                                "xname": xname, "yname": yname})
    return steps, info


def expected(info, W2, H2):
    """框的寬、高改成 W2、H2 之後，每個圓應該在哪裡：[(圓心 x, 圓心 y, 半徑)]（左下角固定）"""
    x0, y0, W, H = info["x0"], info["y0"], info["W"], info["H"]
    out = []
    for c in info["circles"]:
        if info["mode"] == "ratio":
            x = x0 + (c["cx"] - x0) / W * W2
            y = y0 + (c["cy"] - y0) / H * H2
        else:
            x = c["cx"] if c["xref"] == "left" else (x0 + W2) - (x0 + W - c["cx"])
            y = c["cy"] if c["yref"] == "bottom" else (y0 + H2) - (y0 + H - c["cy"])
        out.append((x, y, c["r"]))
    return out


def check(prims, info, W2, H2, tol):
    """比對目前圖形和預期：回傳 (是否全部符合, 說明清單)"""
    from autocad_interface import _unit
    msgs, ok = [], True
    L = info["lines"]
    b, l = prims[L["bottom"]], prims[L["left"]]
    w_now = abs(b["end"][0] - b["start"][0]); h_now = abs(l["end"][1] - l["start"][1])
    corner = (min(b["start"][0], b["end"][0]), min(b["start"][1], b["end"][1]))
    good = abs(w_now - W2) <= tol and abs(h_now - H2) <= tol and math.dist(corner, (info["x0"], info["y0"])) <= tol
    msgs.append(f"框：寬 {w_now:.6g}（預期 {W2:.6g}）、高 {h_now:.6g}（預期 {H2:.6g}）、左下角 ({corner[0]:.6g}, {corner[1]:.6g})")
    for side in ("bottom", "top", "left", "right"):
        u = _unit(prims[L[side]])
        bad = abs(u[1]) if side in ("bottom", "top") else abs(u[0])
        good &= bad <= 1e-6
    ok &= good
    for c, (ex, ey, er) in zip(info["circles"], expected(info, W2, H2)):
        g = prims[c["index"]]
        d = math.dist(g["center"], (ex, ey))
        fine = d <= tol and abs(g["radius"] - er) <= tol
        ok &= fine
        msgs.append(f"圓 {c['n']}：圓心 ({g['center'][0]:.6g}, {g['center'][1]:.6g})，預期 ({ex:.6g}, {ey:.6g})；"
                    f"半徑 {g['radius']:.6g}（預期 {er:.6g}）{'' if fine else ' ← 不符'}")
    return ok, msgs


# ===================== AutoCAD =====================
STRATEGIES_PDIM = ("osnap", "exact")


def apply_plan(acad, prims, steps, log=print):
    """依序套用 steps。任何一步失敗就停下來。回傳 (是否全部成功, 已完成的步數)"""
    if not acad.ensure_undo(log):
        return False, 0
    acad.clear_labels()
    size = _size_of(prims)
    view = lambda: acad.zoom_to([acad.reread(g) for g in prims], margin=0.3)
    for k, s in enumerate(steps, 1):
        log(f"[{k}/{len(steps)}] {s['zh']}")
        if s["kind"] == "coincident":
            (i, pi), (j, pj) = s["a"], s["b"]
            c = {"pair": [i, j], "type": "coincident", "first": {"position": pi}, "second": {"position": pj},
                 "text_zh": s["zh"]}
            ok, res = acad.apply([c], prims, log=log)
            msg = res[0][1]
        elif s["kind"] in ("line_h", "line_v"):
            c = {"index": s["line"], "type": "horizontal_line" if s["kind"] == "line_h" else "vertical_line",
                 "text_zh": s["zh"]}
            ok, msg = acad.apply_single(c, prims, log=log)
        elif s["kind"] == "fix":
            view()
            i, pos = s["at"]
            ok = acad.send(D.fix_command(acad.reread(prims[i]), pos))
            msg = "指令已結束" if ok else "逾時被取消"
        elif s["kind"] == "dim":
            view()
            ok = acad.send(D.dim_command(acad.reread(prims[s["line"]]), s["dim"], s["name"], s["expr"], size))
            msg = "指令已結束" if ok else "逾時被取消"
        elif s["kind"] == "pdim":
            ok, msg = False, ""
            for strategy in STRATEGIES_PDIM:
                view()
                (i, pi), (j, pj) = s["a"], s["b"]
                cmd = point_dim_command(acad.reread(prims[i]), pi, acad.reread(prims[j]), pj,
                                          s["dim"], s["name"], s["expr"], s["loc"], strategy)
                log(f"  送出：{cmd}")
                if acad.send(cmd):
                    ok, msg = True, f"指令已結束（方式：{strategy}）"
                    break
                log(f"  方式 {strategy} 逾時被取消，換下一種")
            msg = msg or "所有點選方式都逾時"
        else:
            raise ValueError(s["kind"])
        for g in prims:                       # 約束可能移動了圖元，全部重讀
            g.update(acad.reread(g))
        log(f"  → {'成功' if ok else '失敗'}：{msg}")
        if not ok:
            return False, k - 1
    return True, len(steps)


def resize(acad, info, W2, H2, prims=None):
    """改框的寬、高。回傳兩個指令是否都已結束"""
    ok1 = acad.send(D.edit_command(info["width"], D.fmt(W2)))
    ok2 = acad.send(D.edit_command(info["height"], D.fmt(H2)))
    if prims:
        for g in prims:
            g.update(acad.reread(g))
    return ok1 and ok2


def verify(acad, prims, info, factor=0.8, log=print):
    """試改一次：寬、高乘上 factor，檢查圓有沒有移到預期位置，再改回原尺寸。回傳 (是否通過, 說明)"""
    tol = 1e-6 * _size_of(prims)
    W, H = info["W"], info["H"]
    resize(acad, info, W * factor, H * factor, prims)
    ok, msgs = check(prims, info, W * factor, H * factor, tol)
    for m in msgs:
        log("  " + m)
    resize(acad, info, W, H, prims)
    back, _ = check(prims, info, W, H, tol)
    if not back:
        log("  注意：改回原尺寸後位置不完全相同")
    return ok and back, msgs


def save(acad, prims, info, steps):
    """把尺寸記到 <圖檔名>.ai_dims.json：寬、高、直徑放進「dims」（操作視窗的尺寸清單可以直接改），
    兩點之間的尺寸與規則放進「relpos」"""
    full = acad.r(lambda: acad.doc.FullName)
    name = acad.r(lambda: acad.doc.Name)
    path = D.registry_path(full, name)
    reg = D.load_registry(path)
    for s in steps:
        if s["kind"] == "dim":
            reg["dims"].append({"name": s["name"], "kind": s["dim"], "handle": prims[s["line"]]["handle"],
                                "expr": s["expr"]})
    reg.setdefault("relpos", []).append({
        **{k: info[k] for k in ("prefix", "mode", "x0", "y0", "W", "H", "width", "height")},
        "lines": {k: prims[i]["handle"] for k, i in info["lines"].items()},
        "circles": [{**c, "handle": prims[c["index"]]["handle"]} for c in info["circles"]],
        "point_dims": [{"name": s["name"], "kind": s["dim"], "expr": s["expr"]} for s in steps if s["kind"] == "pdim"]})
    D.save_registry(path, reg)
    return path


def run_apply(mode, keep_size, do_verify):
    from autocad_interface import Acad
    acad = Acad()
    prims, skipped = acad.select()
    for s in skipped:
        print("略過：" + s)
    rect = find_rectangle(prims)
    if rect is None:
        sys.exit("找不到長方形框：框必須是 4 條水平/垂直的線（聚合線請先 EXPLODE），而且角要接在一起")
    circles = circles_inside(prims, rect)
    if not circles:
        sys.exit("框裡面沒有圓")
    reg = D.load_registry(D.registry_path(acad.r(lambda: acad.doc.FullName), acad.r(lambda: acad.doc.Name)))
    prefix = choose_prefix(reg)
    steps, info = plan(prims, rect, circles, mode, prefix, keep_size)
    print(f"\n找到框（寬 {D.fmt(info['W'])}、高 {D.fmt(info['H'])}）和 {len(circles)} 個圓。規則：{MODES[mode]}")
    print(f"將加入 {len(steps)} 個約束，名字前綴 {prefix}：")
    for k, s in enumerate(steps, 1):
        print(f"  {k:2d}. {s['zh']}")
    print("注意：這些圖元上原本若已經有約束，可能和新約束衝突（AutoCAD 會跳出「過度約束」的對話框）。")
    if input("要套用嗎？輸入 y 繼續：").strip().lower() != "y":
        return
    ok, n = apply_plan(acad, prims, steps)
    if not ok:
        print(f"\n第 {n + 1} 步失敗，已停止。已完成的約束保留在圖上；可用 AutoCAD 的 UNDO 還原。")
        return
    path = save(acad, prims, info, steps)
    print(f"\n全部 {n} 個約束已加入，記錄在 {path}")
    if do_verify:
        print("\n驗證：寬、高暫時改成 80%，檢查圓的位置，再改回原尺寸")
        good, _ = verify(acad, prims, info)
        print("驗證" + ("通過" if good else "未通過：請把上面的訊息給組員或 Claude 看"))
    print(f"\n之後要改框的大小：python relpos.py --resize {prefix} 新寬 新高"
          f"（或在操作視窗的「尺寸」清單改 {info['width']}、{info['height']}）")


def run_resize(prefix, W2, H2):
    from autocad_interface import Acad
    acad = Acad()
    path = D.registry_path(acad.r(lambda: acad.doc.FullName), acad.r(lambda: acad.doc.Name))
    reg = D.load_registry(path)
    rec = next((r for r in reg.get("relpos", []) if r["prefix"].lower() == prefix.lower()), None)
    if rec is None:
        sys.exit(f"這個圖檔沒有 {prefix} 的記錄（{path}）")
    for v in (W2, H2):
        if v <= 0:
            sys.exit("寬、高必須大於 0")
    handles = list(rec["lines"].values()) + [c["handle"] for c in rec["circles"]]
    prims = [acad.read(acad.r(lambda h=h: acad.doc.HandleToObject(h)))[0] for h in handles]
    acad.zoom_to(prims)
    ok = resize(acad, rec, W2, H2)
    print(f"{rec['width']} → {D.fmt(W2)}、{rec['height']} → {D.fmt(H2)}：{'指令已結束' if ok else '可能失敗（逾時）'}")
    for c in rec["circles"]:
        g = acad.read(acad.r(lambda: acad.doc.HandleToObject(c["handle"])))[0]
        print(f"  圓 {c['n']}：圓心 ({g['center'][0]:.6g}, {g['center'][1]:.6g})，半徑 {g['radius']:.6g}")


# ===================== 自我檢查（不需要 AutoCAD） =====================
def selftest():
    def line(s, e):
        return {"type": "line", "start": s, "end": e}

    def circle(c, r):
        return {"type": "circle", "center": c, "radius": r}

    # 故意打亂：線的方向不一致、順序打亂、外面多一條線和一個圓
    prims = [line((200, 120), (200, 0)), circle((40, 30), 10), line((0, 0), (200, 0)), circle((160, 30), 10),
             line((0, 120), (200, 120)), circle((40, 90), 10), line((0, 120), (0, 0)), circle((160, 90), 10),
             line((300, 0), (400, 0)), circle((500, 500), 5)]
    fails = []

    def expect(cond, what):
        print(("  ✓ " if cond else "  ✗ ") + what)
        if not cond:
            fails.append(what)

    rect = find_rectangle(prims)
    expect(rect is not None and rect["lines"] == {"bottom": 2, "top": 4, "left": 6, "right": 0}, "找到框，四條邊正確")
    expect(rect["corners"]["bl"] == [(2, "start"), (6, "end")] and rect["corners"]["tr"] == [(4, "end"), (0, "start")],
           "角點對應到正確的線端")
    expect(circles_inside(prims, rect) == [1, 3, 5, 7], "框內 4 個圓，外面的圓不算")
    expect(find_rectangle([line((0, 0), (10, 0)), line((10, 0), (10, 5))]) is None, "不是長方形時回傳 None")

    for mode in MODES:
        steps, info = plan(prims, rect, circles_inside(prims, rect), mode, "box1")
        kinds = [s["kind"] for s in steps]
        expect(kinds.count("coincident") == 4 and kinds.count("pdim") == 8 and kinds.count("dim") == 2 + 4
               and kinds.count("fix") == 1, f"[{mode}] 約束數量：4 角點 + 4 水平垂直 + 1 固定 + 寬高 + 4 直徑 + 8 距離")
        # 運算式在目前尺寸下要等於目前距離（加上去時圖形不會動）
        env = {"box1W": info["W"], "box1H": info["H"]}
        same = True
        for s in steps:
            if s["kind"] == "pdim":
                (i, pi), (j, pj) = s["a"], s["b"]
                now = measure_points(prims[i], pi, prims[j], pj, s["dim"])
                same &= abs(eval(s["expr"], {}, env) - now) < 1e-9
        expect(same, f"[{mode}] 每個距離尺寸的值 = 目前量到的距離")
        # 改完尺寸後套用前的位置不變
        expect(all(math.dist((x, y), (c["cx"], c["cy"])) < 1e-9
                   for (x, y, _), c in zip(expected(info, info["W"], info["H"]), info["circles"])),
               f"[{mode}] 尺寸不變時預期位置 = 原位置")

    _, info = plan(prims, rect, [1, 3, 5, 7], "offset", "box1")
    e = expected(info, 150, 80)
    expect([(round(x, 9), round(y, 9)) for x, y, _ in e] == [(40, 30), (110, 30), (40, 50), (110, 50)],
           "offset：框 200×120 → 150×80，右邊的圓左移 50、上面的圓下移 40")
    _, info = plan(prims, rect, [1, 3, 5, 7], "ratio", "box1")
    e = expected(info, 150, 80)
    expect([(round(x, 9), round(y, 9)) for x, y, _ in e] == [(30, 20), (120, 20), (30, 60), (120, 60)],
           "ratio：框 200×120 → 150×80，圓心都按比例移動")
    steps, _ = plan(prims, rect, [1], "ratio", "box1")
    p = next(s for s in steps if s["kind"] == "pdim")
    (i, pi), (j, pj) = p["a"], p["b"]
    cmd = point_dim_command(prims[i], pi, prims[j], pj, p["dim"], p["name"], p["expr"], p["loc"])
    expect(cmd.startswith('(command "_.DCHORIZONTAL" "_end" ') and '"_cen"' in cmd and '"box1X1=box1W*0.2")' in cmd,
           "兩點尺寸指令：角點用 _end、圓心用 _cen、名字=運算式")
    expect(choose_prefix({"dims": [{"name": "box1W"}], "relpos": [{"prefix": "box1"}]}) == "box2", "名字前綴不重複")
    print("自我檢查：" + ("全部通過" if not fails else f"{len(fails)} 項失敗"))
    return not fails


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="相對位置約束：長方形框 + 框內的圓")
    ap.add_argument("--mode", choices=list(MODES), default="offset", help="offset：貼著角落；ratio：按比例")
    ap.add_argument("--no-keep-size", action="store_true", help="不固定圓的直徑")
    ap.add_argument("--no-verify", action="store_true", help="套用後不試改尺寸驗證")
    ap.add_argument("--resize", nargs=3, metavar=("前綴", "寬", "高"), help="改框的大小，例如 --resize box1 150 80")
    ap.add_argument("--selftest", action="store_true", help="不需要 AutoCAD 的自我檢查")
    a = ap.parse_args()
    if a.selftest:
        sys.exit(0 if selftest() else 1)
    if a.resize:
        run_resize(a.resize[0], float(a.resize[1]), float(a.resize[2]))
    else:
        run_apply(a.mode, not a.no_keep_size, not a.no_verify)
