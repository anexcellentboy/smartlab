"""最小可用的「假流式引擎」，仅用于端到端验证流式链路。

它模仿一个 OpenAI 兼容的推理服务：
  - 默认逐 token 返回（模拟流式）
  - 加 --nostream 参数则对 stream=true 回 400，用来验证降级路径
"""
from __future__ import annotations

import json
import sys
import time

from flask import Flask, Response, jsonify, request

app = Flask(__name__)
REJECT_STREAM = "--nostream" in sys.argv

ANSWER = ('{"verdicts":[{"checkpoint_id":"cp_1","verdict":"pass","reason":"护目镜已佩戴",'
          '"advice":""}],"danger":false,"danger_level":"low","danger_msg":"",'
          '"call_teacher":false,"summary":"操作规范"}')


@app.post("/v1/chat/completions")
def chat():
    payload = request.get_json(silent=True) or {}
    if payload.get("stream") and REJECT_STREAM:
        return jsonify({"error": {"message": "stream not supported"}}), 400

    if not payload.get("stream"):
        return jsonify({"choices": [{"message": {"content": ANSWER}}]})

    def gen():
        # 每 4 个字符一段，模拟真实模型的逐 token 输出
        for i in range(0, len(ANSWER), 4):
            chunk = {"choices": [{"delta": {"content": ANSWER[i:i + 4]}}]}
            yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"
            time.sleep(0.01)
        yield "data: [DONE]\n\n"

    return Response(gen(), mimetype="text/event-stream")


@app.get("/v1/models")
def models():
    return jsonify({"data": [{"id": "vision"}]})


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 8099
    app.run(host="127.0.0.1", port=port, threaded=True)
