"""慢引擎桩：模拟 CPU 无独显时的单帧耗时（默认 500ms），用于并发压测。

它只做一件事：睡一会儿，然后回一个合法 JSON。这样压测测到的全部是
**服务端**的调度与数据库能力，而不是推理框架的性能。
"""
from __future__ import annotations

import json
import os
import sys
import time

from flask import Flask, Response, jsonify, request

app = Flask(__name__)
DELAY = float(os.getenv("STUB_DELAY", "0.5"))

ANSWER = ('{"verdicts":[{"checkpoint_id":"cp_1","verdict":"pass","reason":"ok",'
          '"advice":""}],"danger":false,"danger_level":"low","danger_msg":"",'
          '"call_teacher":false,"summary":"正常"}')


@app.post("/v1/chat/completions")
def chat():
    payload = request.get_json(silent=True) or {}
    if not payload.get("stream"):
        time.sleep(DELAY)
        return jsonify({"choices": [{"message": {"content": ANSWER}}]})

    def gen():
        # 分 8 段吐，每段之间 sleep，模拟真实逐 token
        step = max(1, len(ANSWER) // 8)
        for i in range(0, len(ANSWER), step):
            chunk = {"choices": [{"delta": {"content": ANSWER[i:i + step]}}]}
            yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"
            time.sleep(DELAY / 8)
        yield "data: [DONE]\n\n"

    return Response(gen(), mimetype="text/event-stream")


@app.get("/v1/models")
def models():
    return jsonify({"data": [{"id": "vision"}]})


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 8097
    print(f"slow stub on {port}, delay={DELAY}s")
    app.run(host="127.0.0.1", port=port, threaded=True)
