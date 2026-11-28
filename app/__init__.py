"""Flask 应用工厂与 HTTP 路由。"""

from __future__ import annotations

import os

from flask import Flask, jsonify, render_template, request

from .store import BookStore, StoreError, sample_levels

def create_app() -> Flask:
    app = Flask(__name__)
    app.json.ensure_ascii = False  # 中文错误信息直接输出 UTF-8
    store = BookStore(sample_levels())
    app.extensions["book_store"] = store  # 测试可直接取用

    def error_response(err: StoreError):
        return jsonify({"error": {"code": err.code, "message": str(err)}}), 400

    @app.errorhandler(StoreError)
    def handle_store_error(err: StoreError):
        # stale/used/changed/insufficient 均为业务可预期拒绝，统一 400 + code 区分
        return error_response(err)

    @app.get("/")
    def index():
        return render_template("index.html")

    @app.get("/api/book")
    def get_book():
        return jsonify(store.get_book())

    @app.put("/api/book")
    def replace_book():
        payload = request.get_json(silent=True)
        return jsonify(store.replace_book(payload))

    @app.post("/api/book/reset")
    def reset_book():
        return jsonify(store.replace_book([lv.to_dict() for lv in sample_levels()]))

    @app.patch("/api/book/levels/<int:level_id>")
    def update_level(level_id: int):
        payload = request.get_json(silent=True)
        return jsonify(store.update_level(level_id, payload))

    @app.post("/api/trials")
    def create_trial():
        return jsonify(store.create_trial())

    @app.post("/api/trials/<trial_id>/execute")
    def execute_trial(trial_id: str):
        return jsonify(store.execute_trial(trial_id))

    @app.get("/api/trades")
    def list_trades():
        return jsonify({"trades": store.list_trades()})

    @app.errorhandler(404)
    def handle_404(_err):
        return jsonify({"error": {"code": "not_found", "message": "接口不存在"}}), 404

    @app.errorhandler(405)
    def handle_405(_err):
        return jsonify({"error": {"code": "method_not_allowed", "message": "方法不允许"}}), 405

    return app


app = create_app()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    app.run(host="0.0.0.0", port=port)
