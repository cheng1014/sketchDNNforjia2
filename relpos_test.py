"""
相對位置約束測試（老師的例子：長方形裡 4 個圈，框變小時圈跟著移動）

測什麼：兩種規則（offset 貼著角落、ratio 按比例）各畫一組「200×120 的框 + 4 個半徑 10 的圓」，
  1. 用 relpos.py 加約束（框完全約束、圓固定直徑、角點 → 圓心的水平/垂直距離）
  2. 把框改成 150×80，檢查每個圓是否移到預期位置、大小不變、框仍是長方形且左下角不動
  3. 再改成 260×160（變大）檢查一次
  4. 改回 200×120，確認回到原位
判斷成功與否完全看「重新量到的幾何」，不依賴 AutoCAD 的回報（同 dim_test.py）。

用法（AutoCAD 開一個新的空白圖檔：輸入 QNEW）：
  python relpos_test.py            測完會問要不要刪掉測試圖形
  python relpos_test.py --keep     保留測試圖形（可以自己在 AutoCAD 改 rtoffW、rtratW 等參數看效果）
  python relpos_test.py --only offset   只測一種規則
結果存到 runs_constraint/relpos_test_report.json（請把這個檔案給組員或 Claude）
"""
import os
import json
import time
import argparse

import constraint_config as C
import relpos as R
from autocad_interface import Acad

PREFIX = {"offset": "rtoff", "ratio": "rtrat"}
RECT = (200.0, 120.0)
CIRCLES = [(40, 30), (160, 30), (40, 90), (160, 90)]
RADIUS = 10.0


def main(keep, only):
    acad = Acad()
    print(f"已連上 AutoCAD，目前圖檔：{acad.r(lambda: acad.doc.Name)}")
    n_ent = acad.r(lambda: acad.doc.ModelSpace.Count)
    if n_ent > 0:
        print(f"注意：目前圖檔裡已經有 {n_ent} 個物件。請在新的空白圖檔測試（AutoCAD 輸入 QNEW）。")
        if input("仍要繼續嗎？輸入 y 繼續：").strip().lower() != "y":
            return
    ms = acad.r(lambda: acad.doc.ModelSpace)
    report = {"時間": time.strftime("%Y-%m-%d %H:%M:%S"), "AutoCAD": str(acad.r(lambda: acad.app.Version)),
              "步驟": []}
    created, logs = [], []

    def step(name, ok, detail):
        report["步驟"].append({"步驟": name, "成功": bool(ok), "說明": detail})
        print(f"{'✓' if ok else '✗'} {name}：{detail}")
        return ok

    def log(msg):
        logs.append(msg)
        print("   " + msg)

    acad.ensure_undo(log=log)
    modes = [only] if only else list(R.MODES)
    for k, mode in enumerate(modes):
        print(f"\n[測試 {mode}] {R.MODES[mode]}")
        bx, by = 3000.0 + 600.0 * k, 0.0
        W, H = RECT
        corners = [(bx, by), (bx + W, by), (bx + W, by + H), (bx, by + H)]
        ents = [acad.r(lambda a=a, b=b: ms.AddLine(acad.V(a), acad.V(b)))
                for a, b in zip(corners, corners[1:] + corners[:1])]
        ents += [acad.r(lambda c=c: ms.AddCircle(acad.V((bx + c[0], by + c[1])), RADIUS)) for c in CIRCLES]
        created += ents
        prims = [acad.read(e)[0] for e in ents]

        rect = R.find_rectangle(prims)
        circles = R.circles_inside(prims, rect) if rect else []
        if not step(f"{mode} 1a 找到框和 4 個圓", rect is not None and len(circles) == 4,
                    f"框 {'找到' if rect else '沒找到'}，框內圓 {len(circles)} 個"):
            continue
        steps, info = R.plan(prims, rect, circles, mode, PREFIX[mode])
        ok, n = R.apply_plan(acad, prims, steps, log=log)
        if not step(f"{mode} 1b 加入 {len(steps)} 個約束", ok,
                    f"完成 {n}/{len(steps)} 步" + ("" if ok else f"；第 {n + 1} 步失敗：{steps[n]['zh']}")):
            continue
        tol = 1e-6 * R._size_of(prims)
        good, msgs = R.check(prims, info, W, H, tol)
        step(f"{mode} 1c 加完約束後圖形沒有被移動", good, "；".join(msgs))

        for tag, (W2, H2) in (("2 縮小成 150×80", (150.0, 80.0)), ("3 放大成 260×160", (260.0, 160.0)),
                              ("4 改回 200×120", RECT)):
            fin = R.resize(acad, info, W2, H2, prims)
            good, msgs = R.check(prims, info, W2, H2, tol)
            step(f"{mode} {tag}", fin and good, ("指令已結束；" if fin else "逾時；") + "；".join(msgs))

    n_ok = sum(s["成功"] for s in report["步驟"])
    report["總結"] = f"{n_ok}/{len(report['步驟'])} 成功"
    report["送出的指令與訊息"] = logs
    os.makedirs(C.RUNS_DIR, exist_ok=True)
    path = os.path.join(C.RUNS_DIR, "relpos_test_report.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(f"\n{report['總結']}，報告已存到 {path}")
    if created:
        acad.zoom_to([acad.read(e)[0] for e in created])
    if not keep:
        input("按 Enter 刪除測試圖形（想先看就去 AutoCAD 看，再回來按 Enter）...")
        for e in created:
            try:
                acad.r(lambda: e.Delete())
            except Exception:
                pass


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="相對位置約束測試（長方形裡 4 個圈）")
    ap.add_argument("--keep", action="store_true", help="保留測試圖形")
    ap.add_argument("--only", choices=list(R.MODES), help="只測一種規則")
    a = ap.parse_args()
    main(a.keep, a.only)
