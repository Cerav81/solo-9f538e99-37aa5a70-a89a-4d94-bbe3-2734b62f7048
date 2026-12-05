"""Flask 静态磨损均衡演练：HTTP 接口与页面入口。"""

from __future__ import annotations

from typing import Any

from flask import Flask, jsonify, render_template, request

from wearlevel import BLOCK_SIZE, WearLevelEngine

app = Flask(__name__)
engine = WearLevelEngine()


def _json_error(message: str, status: int = 400):
    return jsonify({"ok": False, "error": message}), status


def _as_int(value: Any, field: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ValueError(f"字段 {field} 必须是整数。")


@app.get("/")
def index():
    return render_template("index.html", block_size=BLOCK_SIZE)


@app.get("/api/state")
def api_state():
    return jsonify(engine.snapshot())


@app.get("/api/read")
def api_read():
    try:
        lpn = _as_int(request.args.get("lpn"), "lpn")
    except ValueError as exc:
        return _json_error(str(exc))
    page = engine.read(lpn)
    if not page:
        return jsonify({"found": False, "lpn": lpn}), 404
    return jsonify(page)


@app.post("/api/write")
def api_write():
    payload = request.get_json(silent=True) or {}
    try:
        lpn = _as_int(payload.get("lpn"), "lpn")
    except ValueError as exc:
        return _json_error(str(exc))
    if lpn < 0:
        return _json_error("逻辑页号不能为负数。")
    content = str(payload.get("content", ""))
    cold = bool(payload.get("cold", False))
    result = engine.write(lpn, content, cold)
    if not result.get("ok"):
        return _json_error(result["error"])
    return jsonify(result)


@app.post("/api/migrate")
def api_migrate():
    payload = request.get_json(silent=True) or {}
    raw_threshold = payload.get("threshold")
    if isinstance(raw_threshold, bool) or not isinstance(raw_threshold, int):
        return jsonify(
            {
                "ok": False,
                "status": "invalid_settings",
                "error": "字段 threshold 必须是整数。",
            }
        ), 400
    # 设置随搬移一起提交：threshold 与 fault（可选）都按调用者提供的快照执行。
    result = engine.migrate(raw_threshold, payload.get("fault"))
    if not result.get("ok"):
        status = 400 if result.get("status") == "invalid_settings" else 409
        return jsonify(result), status
    return jsonify(result), 200


@app.post("/api/fault")
def api_fault():
    payload = request.get_json(silent=True) or {}
    enabled = bool(payload.get("enabled", False))
    try:
        at_page = _as_int(payload.get("at_page", 2), "at_page")
    except ValueError as exc:
        return _json_error(str(exc))
    result = engine.set_fault(enabled, at_page)
    if not result.get("ok"):
        return _json_error(result["error"])
    return jsonify(result)


@app.post("/api/reset")
def api_reset():
    engine.reset()
    return jsonify({"ok": True})


@app.get("/healthz")
def healthz():
    return jsonify({"ok": True})


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8000, debug=False)
